"""The MiniMax H3 adapter. Implements `pfs_contracts.protocols.VideoModel`.

Endpoints and payload shape are taken from the scripts that actually generated the reference
film (`prompt-scripts/h3gen.py`, `batch_walk.py`), not from documentation:

    POST https://api.minimax.io/v2/video_generation
    GET  https://api.minimax.io/v2/query/video_generation/{task_id}

    {"model": "MiniMax-H3",
     "content": [{"type": "text", "text": prompt},
                 {"type": "image_url", "image_url": {"url": data_uri}, "role": "first_frame"},
                 {"type": "image_url", "image_url": {"url": data_uri}, "role": "last_frame"}],
     "resolution": "2K", "duration": 6, "ratio": "adaptive"}

There is **no API key in this section** and no live call is made anywhere in it. Everything
is developed against `RecordedTransport`, and the adapter passes the same
`VideoModelConformance` suite as `FakeVideoModel` (AC-C-07).
"""

from __future__ import annotations

import base64
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pfs_contracts.domain.capabilities import MINIMAX_H3, Capabilities
from pfs_contracts.domain.enums import CancelOutcome, GenMode, TaskStatus
from pfs_contracts.domain.errors import (
    BalanceExhausted,
    InvalidPayload,
    ProviderApiError,
    ProviderError,
)
from pfs_contracts.domain.spec import ClipContext, ClipSpec
from pfs_contracts.domain.values import (
    CancelResult,
    ModelPayload,
    Money,
    TaskRef,
    TaskState,
)

from ..compilers import H3KeyframeCompiler, H3ReferenceCompiler
from ..errors import ProviderContractError
from ..secrets import Secret
from .download import DownloadPolicy, download_resumable
from .stall import StallDetector, StallPolicy, StallVerdict
from .transport import DEFAULT_TIMEOUT_S, HttpTransport, TransportError

BASE_URL = "https://api.minimax.io/v2"
MODEL_NAME = "MiniMax-H3"

#: `insufficient_balance_error`. Hit three times in the reference project; nothing is charged.
INSUFFICIENT_BALANCE_CODE = 1008

#: `base_resp.status_code` values that mean OUR request was malformed, not that the provider is
#: unwell. Mapped to `InvalidPayload`, which is in `NON_RETRYABLE`.
INVALID_PARAM_CODES: frozenset[int] = frozenset({1004, 2013, 2049})

_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".mp4": "video/mp4"}

_STATUS = {
    "queued": TaskStatus.QUEUED,
    "running": TaskStatus.RUNNING,
    "processing": TaskStatus.RUNNING,
    "succeeded": TaskStatus.SUCCEEDED,
    "success": TaskStatus.SUCCEEDED,
    "failed": TaskStatus.FAILED,
    "fail": TaskStatus.FAILED,
    "cancelled": TaskStatus.CANCELLED,
    "canceled": TaskStatus.CANCELLED,
}


def data_uri(path: Path) -> str:
    mime = _MIME.get(path.suffix.lower(), "application/octet-stream")
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode()


@dataclass
class MiniMaxH3Adapter:
    """`VideoModel` for MiniMax H3.

    Two behaviours worth stating because they are easy to get wrong:

    * **Local rejection before submit.** `caps.validate_request` runs first, so an
      unsupported resolution or a 16-second duration costs nothing. Under attempt-based
      billing (`docs/06 §5`) a round trip that the API rejects is free, but one it *accepts*
      and then fails on may not be.
    * **`submit()` compiles if nothing was staged.** The protocol hands `submit` a `ClipSpec`
      only, but `ClipContext` — and specifically `prev_clip_ending` — is what stops the
      compiler describing the opening from the source photo. So the generation worker
      pre-compiles with the real context and calls `stage()`; compiling from a default
      context inside `submit` is the fallback for the first clip of a film, where there is no
      previous ending to honour.
    """

    #: `repr=False` AND a `Secret` wrapper, belt and braces: the field is excluded from the
    #: generated `__repr__`, and even a caller that reaches for it directly gets the redacted
    #: form unless they call `.reveal()`. A plain `str` is accepted and wrapped on the way in,
    #: so callers do not have to know about `Secret` to be safe.
    api_key: Secret | str = field(repr=False)
    transport: HttpTransport
    id: str = "minimax-h3"
    caps: Capabilities = field(default_factory=lambda: MINIMAX_H3)
    base_url: str = BASE_URL
    keyframe_compiler: H3KeyframeCompiler = field(default_factory=H3KeyframeCompiler)
    reference_compiler: H3ReferenceCompiler = field(default_factory=H3ReferenceCompiler)
    stall_policy: StallPolicy = field(default_factory=StallPolicy)
    download_policy: DownloadPolicy = field(default_factory=DownloadPolicy)
    timeout_s: float = DEFAULT_TIMEOUT_S
    #: Injected so `TaskRef.submitted_at` and stall timing are deterministic in tests.
    now: Callable[[], float] = field(default=lambda: 0.0)
    clock_iso: Callable[[], str] = field(default=lambda: "2026-01-01T00:00:00Z")

    #: UNVERIFIED. `docs/06 §5.2` quotes the vendor as supporting "cancel a queued task", but
    #: the exact path was never exercised in the reference project. Injectable so a live
    #: correction needs no code change, and never called for a non-cancellable state anyway.
    cancel_path: str = "/video_generation/{task_id}/cancel"

    _staged: dict[str, ModelPayload] = field(default_factory=dict)
    _status: dict[str, TaskStatus] = field(default_factory=dict)
    _output_url: dict[str, str] = field(default_factory=dict)
    _verdicts: dict[str, StallVerdict] = field(default_factory=dict)
    _detector: StallDetector | None = None
    payloads: dict[str, ModelPayload] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Normalise on the way in, so a caller passing a plain string still gets a key that
        # cannot be printed by accident.
        if not isinstance(self.api_key, Secret):
            self.api_key = Secret(self.api_key)
        self._detector = StallDetector(caps=self.caps, policy=self.stall_policy)

    # -- compilation ------------------------------------------------------ #

    def compile(self, spec: ClipSpec, ctx: ClipContext) -> ModelPayload:
        """Compile a prompt and a complete request body for `spec`."""
        compiler: H3KeyframeCompiler | H3ReferenceCompiler
        if spec.mode is GenMode.KEYFRAME:
            compiler = self.keyframe_compiler
        else:
            compiler = H3ReferenceCompiler(
                resolution=self.reference_compiler.resolution,
                ratio=self.reference_compiler.ratio,
                reference_image_count=len(spec.reference_images),
                has_reference_video=spec.reference_video is not None,
                continues_previous_video=spec.reference_video is not None,
            )
        return self._finalise(spec, compiler.compile(spec.transition, ctx))

    def _finalise(self, spec: ClipSpec, payload: ModelPayload) -> ModelPayload:
        """Give a compiled payload its WIRE FORM: the request body and the attachment paths.

        The split is the point. A compiler owns the PROSE and knows nothing about how MiniMax
        wants a reference image delivered; the adapter owns the wire format and must never touch
        a word of the prompt. So whichever compiler wrote the prose — this adapter's own, or an
        outside one whose payload was `stage()`d — the body is built here, once.

        This is why a staged payload cannot be posted as it arrived, and it cost a real run:
        `H3ScriptCompiler`'s body is text only, because a compiler is handed asset *ids* and has
        no way to turn one into a file. Six scenes went out with no reference image attached and
        came back HTTP 400. Nothing was charged, and the escalation was correct — but the film
        did not happen.
        """
        return payload.model_copy(
            update={
                "body": self._request_body(spec, payload),
                "resolution": spec.resolution,
                "duration_s": spec.duration_s,
                "attachments": self._attachments(spec),
            }
        )

    def stage(self, clip_id: str, payload: ModelPayload) -> None:
        """Register a payload compiled with the real `ClipContext`, to be used by `submit`.

        Stored as given. `submit` calls `_finalise` on it, so the caller supplies the words and
        this adapter still builds the request.
        """
        self._staged[clip_id] = payload

    # -- VideoModel ------------------------------------------------------- #

    def submit(self, spec: ClipSpec) -> TaskRef:
        self._reject_locally(spec)
        staged = self._staged.get(spec.clip_id)
        # A staged payload carries the PROSE that stage ⑧ wrote and had gated. Its body is
        # rebuilt here regardless, because only this adapter can attach the files: a compiler is
        # handed asset ids, not paths.
        payload = (
            self._finalise(spec, staged)
            if staged is not None
            else self.compile(spec, self._default_context())
        )
        self.payloads[spec.clip_id] = payload

        try:
            response = self.transport.post_json(
                f"{self.base_url}/video_generation",
                payload.body,
                self._headers(json_body=True),
                timeout_s=self.timeout_s,
            )
        except TransportError as exc:
            raise self._classify(exc) from exc

        self._raise_for_api_error(response)
        task_id = (
            response.get("task_id")
            or response.get("task", {}).get("task_id")
            or response.get("id")
        )
        if not task_id:
            # The dangerous variant: the request was ACCEPTED and then answered in a shape we
            # cannot read, so a generation may already be running and billable. Resubmitting
            # is how the user pays twice for one clip.
            raise ProviderContractError(
                f"submit returned no task_id: {response}", may_have_been_charged=True
            )

        self._status[str(task_id)] = TaskStatus.QUEUED
        return TaskRef(
            provider_id=self.id,
            external_task_id=str(task_id),
            submitted_at=self.clock_iso(),
        )

    def poll(self, ref: TaskRef) -> TaskState:
        try:
            response = self.transport.get_json(
                f"{self.base_url}/query/video_generation/{ref.external_task_id}",
                self._headers(),
                timeout_s=self.timeout_s,
            )
        except TransportError as exc:
            # A failed poll never charges anything and never needs `may_have_been_charged`:
            # the task's real state is whatever the next poll says. Never conclude failure
            # from a poll that did not answer — clip 12's task was still `running` at a
            # 33-minute ceiling and completed.
            raise self._classify(exc) from exc
        self._raise_for_api_error(response)
        task = response.get("task") or response
        raw_status = str(task.get("status", "")).lower()
        try:
            status = _STATUS[raw_status]
        except KeyError as exc:
            raise ProviderContractError(
                f"unknown task status {raw_status!r} for {ref.external_task_id}"
            ) from exc

        updated_at = task.get("updated_at") or task.get("update_time")
        if not updated_at:
            # Stall detection depends entirely on this field; guessing a value would make a
            # 47-minute stall indistinguishable from progress.
            raise ProviderContractError(
                f"task {ref.external_task_id} carries no updated_at; stall detection is "
                "impossible without it"
            )

        output_url = (task.get("content") or {}).get("url")
        state = TaskState(
            status=status,
            updated_at_external=str(updated_at),
            progress=task.get("progress"),
            error=task.get("error") or task.get("status_msg"),
            output_url=output_url,
        )
        self._status[ref.external_task_id] = status
        if output_url:
            self._output_url[ref.external_task_id] = output_url
        if not state.is_terminal:
            assert self._detector is not None
            self._verdicts[ref.external_task_id] = self._detector.observe(ref, state, self.now())
        return state

    def fetch(self, ref: TaskRef, dest: Path) -> Path:
        """Chunked, resumable download. Never resubmits: the video already exists."""
        url = self._output_url.get(ref.external_task_id)
        if url is None:
            state = self.poll(ref)
            url = state.output_url
        if not url:
            raise ProviderContractError(
                f"task {ref.external_task_id} has no output url; poll until it succeeds "
                "before fetching"
            )
        result = download_resumable(
            self.transport,
            url,
            dest,
            headers=self._headers(),
            policy=self.download_policy,
        )
        return result.path

    def cancel(self, ref: TaskRef) -> CancelResult:
        """Advisory, per the protocol. Reads `caps.cancellable_states` and never lies.

        The stall handler chooses between a clean cancel-and-resubmit and absorbing a
        duplicate charge based on this answer, so reporting a `running` task as cancelled
        would cost real money.
        """
        status = self._status.get(ref.external_task_id)
        if status is None:
            return CancelResult(
                outcome=CancelOutcome.ALREADY_TERMINAL, detail="unknown task"
            )
        if status in {TaskStatus.SUCCEEDED, TaskStatus.FAILED, TaskStatus.CANCELLED}:
            return CancelResult(
                outcome=CancelOutcome.ALREADY_TERMINAL, detail=f"status {status.value!r}"
            )
        if status.value not in self.caps.cancellable_states:
            return CancelResult(
                outcome=CancelOutcome.NOT_CANCELLABLE,
                detail=(
                    f"status {status.value!r} not in "
                    f"{sorted(self.caps.cancellable_states)} — a running H3 task cannot be "
                    "cancelled, so a stall here means absorbing a duplicate"
                ),
            )
        path = self.cancel_path.format(task_id=ref.external_task_id)
        try:
            response = self.transport.post_json(
                f"{self.base_url}{path}",
                {},
                self._headers(json_body=True),
                timeout_s=self.timeout_s,
            )
        except TransportError as exc:
            return CancelResult(
                outcome=CancelOutcome.NOT_CANCELLABLE, detail=f"cancel rejected: {exc}"
            )
        self._raise_for_api_error(response)
        self._status[ref.external_task_id] = TaskStatus.CANCELLED
        return CancelResult(outcome=CancelOutcome.CANCELLED)

    def estimate_cost(self, spec: ClipSpec) -> Money:
        return self.caps.cost(spec.resolution, spec.duration_s)

    # -- stall ------------------------------------------------------------ #

    def stall_verdict(self, ref: TaskRef) -> StallVerdict | None:
        """The most recent stall verdict for a task, or None if it has not been polled."""
        return self._verdicts.get(ref.external_task_id)

    # -- internals -------------------------------------------------------- #

    def _reject_locally(self, spec: ClipSpec) -> None:
        problems = self.caps.validate_request(spec.resolution, spec.duration_s, spec.mode)

        if spec.last_frame is not None and not self.caps.last_frame:
            problems.append("last_frame is unsupported by this model, so it cannot chain")
        if spec.reference_images and len(spec.reference_images) > self.caps.ref_image_max:
            problems.append(
                f"{len(spec.reference_images)} reference images exceeds the limit of "
                f"{self.caps.ref_image_max}"
            )
        if (
            not spec.transition.constraints.no_text
            and self.caps.text_needs_max_res
            and spec.resolution != self.caps.resolutions[-1]
        ):
            # Hebrew garbles at 768P and renders correctly at 2K. A text clip at draft
            # resolution is a guaranteed reject, and rejecting it here costs nothing.
            problems.append(
                f"clip renders on-image text at {spec.resolution!r}; this model needs "
                f"{self.caps.resolutions[-1]!r} for legible text"
            )
        problems.extend(self._anchor_ratio_problems(spec))
        if problems:
            raise ValueError(f"{self.id} rejects request: {'; '.join(problems)}")

    def _anchor_ratio_problems(self, spec: ClipSpec) -> list[str]:
        """Both keyframe anchors must already share one aspect ratio.

        `Capabilities.ratio_from_anchors` has said "anchors must share one aspect ratio" since S1
        wrote it, and until now **nothing checked it**. Keyframe mode sends `ratio: "adaptive"`
        and the output inherits the anchors' shape, so when the two disagree the vendor picks one
        and silently reframes the other. There are no black bars to give it away: the picture
        comes back faithful and the SHAPE comes back wrong, which is the hardest kind of wrong to
        see in a contact sheet.

        Measured cost of not having this check: a 4:5 film went out with anchors ingest had
        cropped to 16:9 and came back 2560x1440 across two paid takes. The frames looked right.

        A 1% tolerance, because a real anchor pair is rounded to multiples of 32 by whoever
        rendered it -- 1152x1440 is 0.8000 and 1440x1792 is 0.8036, the same 4:5 by intent. This
        catches 16:9-against-4:5 (a 122% difference), not rounding.

        Unreadable dimensions are NOT a problem: a caller may legitimately pass something PIL
        cannot open, and refusing a paid call over our own inability to measure would be worse
        than the flaw. Silence here means "not checked", never "checked and fine".
        """
        if spec.mode is not GenMode.KEYFRAME or not self.caps.ratio_from_anchors:
            return []
        if spec.first_frame is None or spec.last_frame is None:
            return []
        try:
            from PIL import Image

            with Image.open(spec.first_frame) as first:
                first_ratio = first.width / first.height
            with Image.open(spec.last_frame) as last:
                last_ratio = last.width / last.height
        except Exception:
            return []
        if not first_ratio or abs(first_ratio - last_ratio) / first_ratio <= 0.01:
            return []
        return [
            f"the two keyframe anchors disagree on aspect ratio ({first_ratio:.4f} for "
            f"{spec.first_frame.name} against {last_ratio:.4f} for {spec.last_frame.name}); "
            "keyframe mode inherits the ratio from the anchors, so the model would reframe one "
            "of them without saying so"
        ]

    def _request_body(self, spec: ClipSpec, payload: ModelPayload) -> dict[str, Any]:
        """The exact provider request body, with attachments as paths.

        The adapter swaps paths for base64 data URIs at submit time — see `payload.py` for why
        the ledger copy keeps paths (a 2K anchor is ~5 MB of base64 per attachment).
        """
        content: list[dict[str, Any]] = [{"type": "text", "text": payload.prompt}]
        if spec.mode is GenMode.KEYFRAME:
            if spec.first_frame is not None:
                content.append(self._image(spec.first_frame, "first_frame"))
            if spec.last_frame is not None:
                content.append(self._image(spec.last_frame, "last_frame"))
        else:
            if spec.reference_video is not None:
                content.append(
                    {
                        "type": "video_url",
                        "video_url": {"url": data_uri(spec.reference_video)},
                        "role": "reference_video",
                    }
                )
            for image in spec.reference_images:
                content.append(self._image(image, "reference_image"))
        return {
            "model": MODEL_NAME,
            "content": content,
            "resolution": spec.resolution,
            "duration": spec.duration_s,
            # Keyframe mode locks to "adaptive": the output inherits the anchors' ratio, which
            # is also why both anchors must already share one.
            "ratio": "adaptive" if spec.mode is GenMode.KEYFRAME else self.reference_compiler.ratio,
        }

    @staticmethod
    def _image(path: Path, role: str) -> dict[str, Any]:
        return {"type": "image_url", "image_url": {"url": data_uri(path)}, "role": role}

    @staticmethod
    def _attachments(spec: ClipSpec) -> tuple[Path, ...]:
        candidates = [spec.first_frame, spec.last_frame, spec.reference_video]
        return tuple([p for p in candidates if p is not None] + list(spec.reference_images))

    def _headers(self, *, json_body: bool = False) -> dict[str, str]:
        """The only place the key is unwrapped. `reveal()` is deliberately conspicuous."""
        assert isinstance(self.api_key, Secret)  # normalised in __post_init__
        headers = {"Authorization": f"Bearer {self.api_key.reveal()}"}
        if json_body:
            headers["Content-Type"] = "application/json"
        return headers

    @staticmethod
    def _default_context() -> ClipContext:
        from pfs_contracts.domain.policy import PolicyPack

        return ClipContext(position_in_film=(1, 1), policy=PolicyPack())

    @staticmethod
    def _is_insufficient_balance(exc: TransportError) -> bool:
        return exc.status == 402 or str(INSUFFICIENT_BALANCE_CODE) in exc.body

    def _classify(self, exc: TransportError) -> ProviderError:
        """Map a transport failure onto the contract taxonomy.

        Every branch here is a BILLING decision (`docs/06 §5.2`), not a tidiness one, because
        S6 branches on `.kind`:

          * 402/1008 → `BalanceExhausted`. Nothing is charged, and the whole job must PAUSE:
            with chaining, a mid-chain stop strands every later clip, since each one's first
            frame is the previous clip's real last frame. Misfiling this as an API error
            retries the chain one clip at a time instead of pausing it.
          * a rejected body → `InvalidPayload`, in `NON_RETRYABLE`. Our compiler's bug, and an
            identical request fails identically — a retry loop hides the defect behind an
            apparent outage.
          * everything else → `ProviderApiError`. Nothing was generated, so retrying is free.
        """
        if self._is_insufficient_balance(exc):
            return BalanceExhausted(
                f"insufficient_balance_error ({INSUFFICIENT_BALANCE_CODE}); nothing was "
                f"charged. Pause the job and top up rather than failing the chain: {exc}"
            )
        if self._is_invalid_payload(exc):
            return InvalidPayload(
                f"the provider rejected our request body as malformed; this is a compiler bug "
                f"and resubmitting it unchanged will fail identically: {exc}"
            )
        return ProviderApiError(str(exc))

    @staticmethod
    def _is_invalid_payload(exc: TransportError) -> bool:
        """A malformed request, distinguished from a transient failure.

        MiniMax signals it two ways, and both had to be handled: HTTP 400, and HTTP 200 with a
        non-zero `base_resp.status_code` in the 2xxx range (2013 = "invalid params").
        """
        if exc.status == 400:
            return True
        return any(str(code) in exc.body for code in INVALID_PARAM_CODES)

    @staticmethod
    def _raise_for_api_error(response: dict[str, Any]) -> None:
        """MiniMax returns HTTP 200 with a non-zero `base_resp.status_code` for some errors,
        so a status check alone is not enough."""
        base = response.get("base_resp") or {}
        code = base.get("status_code")
        if code in (None, 0):
            return
        message = base.get("status_msg", "")
        if code == INSUFFICIENT_BALANCE_CODE:
            raise BalanceExhausted(
                f"insufficient_balance_error ({code}); nothing was charged: {message}"
            )
        if code in INVALID_PARAM_CODES:
            raise InvalidPayload(f"provider rejected our request body ({code}): {message}")
        raise ProviderApiError(f"provider error {code}: {message}")


__all__ = ["BASE_URL", "INSUFFICIENT_BALANCE_CODE", "MODEL_NAME", "MiniMaxH3Adapter", "data_uri"]
