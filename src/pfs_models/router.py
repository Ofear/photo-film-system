"""Capability-aware routing. Its whole job is to **degrade loudly**.

Routing is per clip (`docs/02 §6`): a text-bearing end card can go to the model with the best
text rendering while a whip pan goes to the cheapest capable one.

The rule that shapes this module: **a model without `last_frame` cannot chain.** Chaining
needs both anchors — the previous clip's real extracted last frame as `first_frame`, and the
target photo as `last_frame` — and it is the single biggest measured quality win in the
project:

    join diff        12.5-17.7  →  2.6-3.7
    brightness drift      -6.2  →  under -2.7

So a model lacking `last_frame` is not "slightly worse". It forces reference mode, which does
not pin the first frame and therefore *always* costs a visible join, measured at **11.65**.
That is a product-visible regression, so it is returned as a named, recorded `Degradation`
that the caller must handle — never a silent substitution. `RoutingPolicy(allow_degradation=
False)` refuses instead, which is the right setting for a paid run the user approved on the
strength of chained quality.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from pfs_contracts.domain.enums import DeviceFamily, GenMode
from pfs_contracts.domain.spec import ClipSpec
from pfs_contracts.protocols import VideoModel

#: Measured in the reference project. Kept as constants because the degradation messages must
#: state the real cost — "quality may be lower" is not actionable, "joins cost 11.65 instead
#: of ~3" is.
CHAINED_JOIN_DIFF = 3.2
UNCHAINED_JOIN_DIFF = 11.65


class NoEligibleModel(RuntimeError):
    """No model can serve this clip, even degraded. Carries every rejection reason, because
    "no eligible model" alone is unactionable when six capabilities could be at fault."""

    def __init__(self, spec_id: str, reasons: dict[str, list[str]]) -> None:
        detail = "; ".join(f"{model}: {', '.join(rs)}" for model, rs in reasons.items())
        super().__init__(f"no model can generate clip {spec_id!r} — {detail or 'no models given'}")
        self.reasons = reasons


class DegradationRefused(RuntimeError):
    """The only route available was a degraded one and the policy forbids degrading."""


class DegradationKind(StrEnum):
    NO_CHAINING = "no_chaining"
    NO_STYLE_LOCK = "no_style_lock"
    DURATION_CLAMPED = "duration_clamped"
    RESOLUTION_SUBSTITUTED = "resolution_substituted"
    TEXT_RESOLUTION_FORCED = "text_resolution_forced"
    NO_GENERATED_AUDIO = "no_generated_audio"


@dataclass(frozen=True)
class Degradation:
    """A named, measured quality loss accepted in order to route this clip at all."""

    kind: DegradationKind
    model_id: str
    clip_id: str
    message: str
    measured_before: float | None = None
    measured_after: float | None = None

    def __str__(self) -> str:
        return f"[{self.kind.value}] {self.model_id} / {self.clip_id}: {self.message}"


@dataclass(frozen=True)
class RoutingDecision:
    """The chosen model, the spec as it must now be submitted, and what was given up.

    `spec` may differ from the input: a degraded route rewrites the request (keyframe to
    reference, a clamped duration). Returning the rewritten spec rather than mutating means
    the caller submits exactly what was scored.
    """

    model: VideoModel
    spec: ClipSpec
    degradations: tuple[Degradation, ...] = ()
    score: tuple[float, ...] = ()

    @property
    def degraded(self) -> bool:
        return bool(self.degradations)

    @property
    def can_chain(self) -> bool:
        return self.model.caps.supports_chaining and self.spec.mode is GenMode.KEYFRAME


@dataclass
class RoutingPolicy:
    """Scoring weights and the degradation switch.

    Order follows `docs/02 §6`: credit-funded first (a credit-funded provider costs no cash),
    then measured quality for the required device family, then price, then latency. Quality
    per device family is *learned* from the Prompt Ledger, never assumed — an empty
    `quality_by_family` means "no evidence yet", which scores neutral rather than bad.
    """

    credit_funded: frozenset[str] = frozenset()
    #: (model_id, device_family) -> measured first-attempt pass rate, 0.0-1.0.
    quality_by_family: dict[tuple[str, DeviceFamily], float] = field(default_factory=dict)
    latency_s: dict[str, float] = field(default_factory=dict)
    allow_degradation: bool = True
    #: Set False for a run the user approved on the strength of chained joins.
    allow_unchained: bool = True

    def score(
        self, model: VideoModel, spec: ClipSpec, degradations: Sequence[Degradation]
    ) -> tuple[float, ...]:
        family = spec.transition.device_family
        quality = self.quality_by_family.get((model.id, family), 0.5)
        try:
            price = model.caps.price_per_second.get(spec.resolution) or min(
                model.caps.price_per_second.values()
            )
        except ValueError:
            price = 0.0
        return (
            len(degradations),  # an undegraded route always wins
            0.0 if model.id in self.credit_funded else 1.0,
            -quality,
            price,
            self.latency_s.get(model.id, 0.0),
        )


def route(
    spec: ClipSpec,
    models: Sequence[VideoModel],
    policy: RoutingPolicy | None = None,
    *,
    on_degrade: Callable[[Degradation], None] | None = None,
) -> RoutingDecision:
    """Choose a model for one clip.

    Undegraded routes are always preferred; degradation is only ever a last resort, and when
    it happens `on_degrade` fires for every loss so it reaches the operator and the ledger.
    """
    policy = policy or RoutingPolicy()
    candidates: list[RoutingDecision] = []
    rejections: dict[str, list[str]] = {}

    for model in models:
        adapted, degradations, reasons = _adapt(spec, model, policy)
        if adapted is None:
            rejections[model.id] = reasons
            continue
        candidates.append(
            RoutingDecision(
                model=model,
                spec=adapted,
                degradations=tuple(degradations),
                score=policy.score(model, adapted, degradations),
            )
        )

    if not candidates:
        raise NoEligibleModel(spec.clip_id, rejections)

    best = min(candidates, key=lambda d: d.score)
    if best.degraded and not policy.allow_degradation:
        raise DegradationRefused(
            f"the only route for clip {spec.clip_id!r} is degraded and policy forbids it: "
            + "; ".join(str(d) for d in best.degradations)
        )
    for degradation in best.degradations:
        if on_degrade is not None:
            on_degrade(degradation)
    return best


# --------------------------------------------------------------------------- #


def _adapt(
    spec: ClipSpec, model: VideoModel, policy: RoutingPolicy
) -> tuple[ClipSpec | None, list[Degradation], list[str]]:
    """Rewrite `spec` into something `model` can actually generate.

    Returns `(None, [], reasons)` when no rewrite is possible. Note the asymmetry: an
    unsupported *resolution* is often substitutable, whereas a missing `last_frame` changes
    the product, so it becomes a degradation rather than a quiet fix.
    """
    caps = model.caps
    degradations: list[Degradation] = []
    reasons: list[str] = []
    updates: dict[str, object] = {}

    mode = spec.mode
    resolution = spec.resolution
    duration = spec.duration_s

    # --- chaining ---------------------------------------------------------- #
    if mode is GenMode.KEYFRAME and spec.last_frame is not None and not caps.last_frame:
        if not caps.supports(GenMode.REFERENCE):
            reasons.append("no last_frame and no reference mode, so it cannot serve this clip")
            return None, [], reasons
        if not policy.allow_unchained:
            reasons.append(
                "cannot chain without last_frame and the policy requires chained joins"
            )
            return None, [], reasons
        anchors = [p for p in (spec.first_frame, spec.last_frame) if p is not None]
        if caps.ref_image_max < len(anchors):
            anchors = anchors[: caps.ref_image_max]
        mode = GenMode.REFERENCE
        updates |= {
            "mode": mode,
            "first_frame": None,
            "last_frame": None,
            "reference_images": anchors,
        }
        degradations.append(
            Degradation(
                kind=DegradationKind.NO_CHAINING,
                model_id=model.id,
                clip_id=spec.clip_id,
                message=(
                    f"{model.id} has no last_frame, so this clip cannot be chained and falls "
                    "back to reference mode. Reference mode does not pin the first frame, so "
                    f"the join to the previous clip costs ~{UNCHAINED_JOIN_DIFF} instead of "
                    f"~{CHAINED_JOIN_DIFF}, and brightness drift roughly triples. This is the "
                    "hand-fixing the product exists to remove"
                ),
                measured_before=CHAINED_JOIN_DIFF,
                measured_after=UNCHAINED_JOIN_DIFF,
            )
        )
    elif mode is GenMode.KEYFRAME and not caps.first_frame:
        reasons.append("no first_frame support, so keyframe mode is impossible")
        return None, [], reasons

    if mode is GenMode.REFERENCE and not caps.supports(GenMode.REFERENCE):
        reasons.append("reference mode unsupported")
        return None, [], reasons

    # --- style lock -------------------------------------------------------- #
    if spec.reference_video is not None and not caps.ref_video:
        updates["reference_video"] = None
        degradations.append(
            Degradation(
                kind=DegradationKind.NO_STYLE_LOCK,
                model_id=model.id,
                clip_id=spec.clip_id,
                message=(
                    f"{model.id} has no reference_video, so an accepted take cannot be reused "
                    "as a style reference. Text alone will not reproduce a take: the same "
                    "prompt regenerated lost a deliberate hold and reversed the camera. "
                    "Expect look drift"
                ),
            )
        )

    # --- text ------------------------------------------------------------- #
    if not spec.transition.constraints.no_text and caps.text_needs_max_res:
        best_resolution = caps.resolutions[-1]
        if resolution != best_resolution:
            resolution = best_resolution
            updates["resolution"] = resolution
            degradations.append(
                Degradation(
                    kind=DegradationKind.TEXT_RESOLUTION_FORCED,
                    model_id=model.id,
                    clip_id=spec.clip_id,
                    message=(
                        f"clip renders on-image text, so resolution is forced to "
                        f"{best_resolution!r} — Hebrew garbles below it. This costs more per "
                        "second than the draft resolution"
                    ),
                )
            )

    # --- resolution ------------------------------------------------------- #
    if resolution not in caps.resolutions:
        substitute = _closest_resolution(resolution, caps.resolutions)
        if substitute is None:
            reasons.append(f"resolution {resolution!r} unsupported and no substitute available")
            return None, [], reasons
        degradations.append(
            Degradation(
                kind=DegradationKind.RESOLUTION_SUBSTITUTED,
                model_id=model.id,
                clip_id=spec.clip_id,
                message=(
                    f"resolution {resolution!r} unsupported; substituting {substitute!r} from "
                    f"{list(caps.resolutions)}"
                ),
            )
        )
        resolution = substitute
        updates["resolution"] = resolution

    # --- duration --------------------------------------------------------- #
    low, high = caps.duration_range
    if not low <= duration <= high:
        clamped = min(max(duration, low), high)
        degradations.append(
            Degradation(
                kind=DegradationKind.DURATION_CLAMPED,
                model_id=model.id,
                clip_id=spec.clip_id,
                message=(
                    f"duration {duration}s is outside {low}-{high}s and is clamped to "
                    f"{clamped}s; the beat grid must be re-quantized or the cut will drift"
                ),
                measured_before=float(duration),
                measured_after=float(clamped),
            )
        )
        duration = clamped
        updates["duration_s"] = duration

    if not caps.generates_audio:
        degradations.append(
            Degradation(
                kind=DegradationKind.NO_GENERATED_AUDIO,
                model_id=model.id,
                clip_id=spec.clip_id,
                message=(
                    f"{model.id} generates no audio; assembly must synthesize or borrow "
                    "ambience for this clip"
                ),
            )
        )

    if not updates:
        return spec, degradations, reasons
    try:
        adapted = spec.model_copy(update=updates)
        # Re-validate: mode exclusivity is a hard API constraint, and a rewrite that violates
        # it must fail here rather than at a paid endpoint.
        adapted = ClipSpec.model_validate(adapted.model_dump())
    except ValueError as exc:
        reasons.append(f"adaptation produced an invalid request: {exc}")
        return None, [], reasons
    return adapted, degradations, reasons


def _closest_resolution(wanted: str, available: Sequence[str]) -> str | None:
    """Pick a substitute resolution. Prefers the highest available, since a request for an
    unsupported resolution is almost always a request for *more* than 768P."""
    if not available:
        return None
    if wanted in available:
        return wanted
    return available[-1]


__all__ = [
    "CHAINED_JOIN_DIFF",
    "UNCHAINED_JOIN_DIFF",
    "Degradation",
    "DegradationKind",
    "DegradationRefused",
    "NoEligibleModel",
    "RoutingDecision",
    "RoutingPolicy",
    "route",
]
