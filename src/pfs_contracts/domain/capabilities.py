"""Capability descriptors.

Video models differ in exactly the ways that break a pipeline. A planner that hardcodes
any of this is welded to one vendor, so the planner reads capabilities and adapts — and
where it cannot adapt, it degrades loudly rather than silently.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from .enums import GenMode
from .values import Money


class Capabilities(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    # --- keyframe support ---
    first_frame: bool
    last_frame: bool
    middle_frame: bool = False

    # --- reference support ---
    ref_video: bool = False
    ref_image_max: int = 0
    modes_exclusive: bool = True  # True => ref_* cannot mix with first/last_frame

    # --- output ---
    resolutions: tuple[str, ...]
    duration_range: tuple[int, int]
    duration_integer_only: bool = True
    fps: int = 24
    generates_audio: bool = False
    ratio_from_anchors: bool = True  # True => anchors must share one aspect ratio

    # --- input constraints ---
    min_image_px: int = 256
    max_payload_mb: int = 100
    accepts_data_uri: bool = True

    # --- text rendering ---
    text_latin_caps_only: bool = False
    text_needs_max_res: bool = False

    # --- task control: the stall handler's behaviour depends on these ---
    cancellable_states: frozenset[str] = frozenset()
    charges_failed_tasks: bool | None = None  # None = undocumented; assume True, absorb the risk
    exposes_per_task_cost: bool = False

    # --- commercial ---
    price_per_second: dict[str, float] = Field(default_factory=dict)
    billed_through: str = "direct"  # "direct" | "azure" | "gcp" | "aws"

    # ------------------------------------------------------------------ #

    def supports(self, mode: GenMode) -> bool:
        if mode is GenMode.KEYFRAME:
            return self.first_frame or self.last_frame
        return self.ref_video or self.ref_image_max > 0

    @property
    def supports_chaining(self) -> bool:
        """Chaining needs BOTH anchors: the previous clip's real last frame as first_frame,
        and the target photo as last_frame.

        Without `last_frame` a provider cannot chain at all, and joins cost ~11.65 instead
        of ~3. This property gates the entire quality thesis, so it is checked explicitly
        rather than inferred at the call site.
        """
        return self.first_frame and self.last_frame

    def cost(self, resolution: str, duration_s: int) -> Money:
        try:
            per_s = self.price_per_second[resolution]
        except KeyError as exc:
            raise ValueError(f"no price for resolution {resolution!r}") from exc
        return Money.from_usd(per_s * duration_s)

    def credit_multiplier(self, resolution: str) -> float:
        """Credits per generated second, normalised to the cheapest resolution.

        Billing meters *attempts*, so the user's price must track generated seconds. Deriving
        the multiplier from vendor price means routing a clip to a cheaper or credit-funded
        provider changes our cost without changing the user's price.
        """
        if not self.price_per_second:
            raise ValueError("price_per_second is empty")
        base = min(self.price_per_second.values())
        return self.price_per_second[resolution] / base

    def validate_request(
        self,
        resolution: str,
        duration_s: int,
        mode: GenMode,
        *,
        reference_images: int = 0,
    ) -> list[str]:
        """Return human-readable reasons this request is impossible for this model.

        Adapters call this before submitting so an unsupported request costs nothing.

        `reference_images` is keyword-only with a default, so every existing call keeps its
        meaning. It is checked because the ceiling is real and the failure is expensive: H3
        takes at most `ref_image_max` of them, and one image over the line is a vendor 400 on
        a path where the caller is about to be billed.
        """
        problems: list[str] = []
        if reference_images > self.ref_image_max:
            problems.append(
                f"{reference_images} reference images exceeds the maximum of {self.ref_image_max}"
            )
        if resolution not in self.resolutions:
            problems.append(
                f"resolution {resolution!r} unsupported; available: {list(self.resolutions)}"
            )
        lo, hi = self.duration_range
        if not lo <= duration_s <= hi:
            problems.append(f"duration {duration_s}s outside supported range {lo}-{hi}s")
        if self.duration_integer_only and duration_s != int(duration_s):
            problems.append("duration must be an integer number of seconds")
        if not self.supports(mode):
            problems.append(f"mode {mode.value!r} unsupported by this model")
        return problems


#: MiniMax H3 — every value verified against the live API during the reference project.
MINIMAX_H3 = Capabilities(
    first_frame=True,
    last_frame=True,
    middle_frame=False,  # rejected for image_url: no intermediate keyframe available
    ref_video=True,
    ref_image_max=9,
    modes_exclusive=True,  # "reference mode cannot be mixed with first_frame/...; choose one"
    resolutions=("768P", "2K"),  # 1080P is rejected explicitly
    duration_range=(4, 15),
    duration_integer_only=True,
    fps=24,
    generates_audio=True,  # 32 kHz stereo, and it invents its own ambience every time
    ratio_from_anchors=True,  # keyframe mode locks to "adaptive"
    min_image_px=256,
    text_latin_caps_only=True,  # CAPITALS render; lowercase scrambles
    text_needs_max_res=True,  # Hebrew garbles at 768P, renders correctly at 2K
    cancellable_states=frozenset({"queued"}),  # a RUNNING task CANNOT be cancelled
    charges_failed_tasks=None,  # documented for the points path only; unconfirmed for PAYG
    exposes_per_task_cost=False,
    price_per_second={"768P": 0.08, "2K": 0.13},
    billed_through="direct",
)
