# PFS — Interfaces & Model Abstraction

This is the most important doc in the set. Modularity ("any LLM, any video model") lives here, and so
does the ability for **independent agent teams to build in parallel** (`09`). These interfaces are the
contract; once frozen, sections can be built against fakes without coordination.

---

## 1. Why capability descriptors, not just adapters

Video models differ in exactly the ways that break a pipeline. MiniMax H3, verified against the live API:

- Resolutions are **768P or 2K only** — 1080P is rejected outright.
- Duration is an **integer 4–15s**.
- `reference_image` **cannot** be combined with `first_frame`/`last_frame` — the API says *"choose one"*.
- `middle_frame` is **not** supported for images.
- `reference_video` + `reference_image` **do** combine.
- In keyframe mode the output ratio is **inherited from the anchors**, so both anchors must match.
- Latin on-screen text needs **CAPITALS**; Hebrew needs **2K**.

A planner that hardcodes any of this is welded to one vendor. So the planner reads capabilities and
adapts — and where it can't, it degrades loudly rather than silently.

```python
@dataclass(frozen=True)
class Capabilities:
    # keyframe support
    first_frame: bool
    last_frame: bool
    middle_frame: bool
    # reference support
    ref_video: bool
    ref_image_max: int
    modes_exclusive: bool          # True ⇒ ref_* cannot mix with first/last_frame
    # output
    resolutions: list[str]
    duration_range: tuple[int, int]
    duration_integer_only: bool
    fps: int
    generates_audio: bool
    ratio_from_anchors: bool       # True ⇒ anchors must share one aspect ratio
    # input constraints
    min_image_px: int
    max_payload_mb: int
    accepts_data_uri: bool
    # text rendering
    text_latin_caps_only: bool
    text_needs_max_res: bool
    # task control — the stall handler's behaviour depends on these (01 §4)
    cancellable_states: frozenset[str]     # MiniMax: {"queued"} — a RUNNING task cannot be cancelled
    charges_failed_tasks: bool | None      # None = undocumented; assume True and absorb the risk
    exposes_per_task_cost: bool            # if True, bill from the provider's own accounting
    # commercial
    price_per_second: dict[str, float]     # {"768P": 0.08, "2K": 0.13}
    billed_through: str                    # "direct" | "azure" | "gcp" | "aws"  → see 06 §4
```

### Planner adaptation rules

| Capability | If absent | Planner behaviour |
|---|---|---|
| `last_frame` | keyframe chaining impossible | fall back to reference mode; **warn** that joins cost ~11.65 instead of ~3 |
| `ref_video` | style lock impossible | disable "reuse accepted take as style"; warn on look drift |
| `ratio_from_anchors` | — | skip the forced-ratio anchor pass |
| `duration_integer_only` | — | re-quantize the beat grid to allowed values |
| `generates_audio` | no audio | assembly must synthesize/borrow ambience |
| `text_needs_max_res` | — | force max resolution for any clip whose spec contains on-image text |

---

## 2. Provider protocols

```python
class VideoModel(Protocol):
    id: str
    caps: Capabilities
    def submit(self, spec: ClipSpec) -> TaskRef: ...
    def poll(self, ref: TaskRef) -> TaskState: ...        # status + updated_at (stall detection)
    def fetch(self, ref: TaskRef, dest: Path) -> Path: ...  # chunked, timeout, resumable
    def cancel(self, ref: TaskRef) -> CancelResult: ...   # may legitimately be a no-op — see caps
    def estimate_cost(self, spec: ClipSpec) -> Money: ...
```

`cancel()` may legitimately be a no-op — the stall handler decides what to do from
`caps.cancellable_states`, never by assuming (`01 §4`).

```python
class LLMProvider(Protocol):
    def complete(self, req: StructuredRequest) -> StructuredResponse: ...   # JSON-schema constrained

class VisionProvider(Protocol):
    def analyze(self, image: Path, schema: type[T]) -> T: ...

class AudioAnalyzer(Protocol):
    def analyze(self, track: Path) -> BeatGrid: ...        # bpm, downbeats, sections, energy peaks

class Encoder(Protocol):
    def concat(self, clips: list[Clip], audio: AudioMix) -> Path: ...
    def ladder(self, master: Path) -> list[Rendition]: ...

class Storage(Protocol): ...     # put/get/signed_url/delete, prefix-scoped per tenant
class Queue(Protocol): ...       # enqueue/dequeue/ack/delay
```

Every protocol ships with:
1. a **real** implementation,
2. a **fake** (deterministic, offline, instant) for tests and for other teams to build against,
3. a **contract test suite** that both must pass.

The fakes are not a nicety — they're what lets nine sections work simultaneously in Wave 1 (`08 §3`)
without a shared staging environment, and without every team needing a live API key.

### The three specs, and which layer owns each

Easy to conflate, so stated explicitly — `TransitionSpec` is the *creative intent*, `ClipSpec` is the
*resolved generation request*, `ClipContext` is *everything the compiler needs besides the spec*:

```python
@dataclass
class ClipSpec:
    """What a VideoModel is asked to generate. Model-agnostic; produced by the generation
    worker once the anchors physically exist, then handed to a PromptCompiler."""
    clip_id: ClipId
    transition: TransitionSpec           # creative intent (§3)
    first_frame: Path | None             # the RESOLVED anchor — prev clip's real last frame when chained
    last_frame: Path | None              # the target photo's anchor
    reference_video: Path | None         # style lock (W2), when caps.ref_video
    reference_images: list[Path]         # identity lock, when caps.ref_image_max > 0
    resolution: str                      # must be in caps.resolutions
    duration_s: int                      # must satisfy caps.duration_range + integer rule
    mode: GenMode                        # KEYFRAME | REFERENCE — mutually exclusive (§1)

@dataclass
class ClipContext:
    """Ambient facts a compiler needs that aren't creative intent."""
    position_in_film: tuple[int, int]    # (index, total)
    prev_clip_ending: str | None         # to describe the opening from the real frame, not the photo (V11)
    policy: PolicyPack                   # injects brand/content constraints into prose
    locale: str                          # text rendering rules (Hebrew ⇒ max res; Latin ⇒ CAPS)
```

**Ownership boundary this makes explicit:** the planner (S4) emits `TransitionSpec` and never sees a file
path; the generation worker (S6) builds `ClipSpec` because only it knows whether the chain frame exists
yet; the compiler (S5) turns both into prose. If S4 ever touches a `Path`, or S5 ever chooses a device, the
boundary has leaked.

---

## 3. TransitionSpec — the prompt is *not* a string in the pipeline

The pipeline passes **structure**; prose is generated at the last moment, per model. This is what makes
the hard-won prompt knowledge portable rather than trapped in one vendor's dialect.

```python
@dataclass
class Occluder:
    kind: OccluderKind              # CLOTH | LIQUID | SOLID_OBJECT | ARCHITECTURAL_EDGE |
                                    # MOTION_BLUR | VAPOUR | PARTICLE(banned) | LIGHT(banned)
    source_object: str              # MUST be plausible in the source photos ("white visitor coat")
    entry: EntryMode                # FROM_FRAME_EDGE | CAMERA_TRAVELS_INTO | NATIVE_TO_SCENE
    brightness_class: BrightnessClass       # BRIGHT | NEUTRAL | DARK — DARK ⇒ dead-hold risk
    coverage: CoverageMode = CoverageMode.FULL_FRAME   # FULL_FRAME | PARTIAL(hard cut only)

@dataclass
class PersonAction:
    who: str                        # "man in grey basketball t-shirt", or "everyone" if covers_group
    action: str                     # non-verbal only — validated against a banned-verb list
    continues_to_end: bool = True
    covers_group: bool = False      # one clause for the unnamed remainder (see V4)

@dataclass
class ActionPhase:
    """A distinct beat of motion. Duration is budgeted per phase, which is how the
    anti-freeze rule becomes checkable rather than aspirational."""
    description: str
    approx_seconds: float

@dataclass
class TransitionSpec:
    from_photo: PhotoId
    to_photo: PhotoId
    role: ClipRole                  # BODY | OPENER | END_CARD | HARD_CUT — drives QC context (04 §3)
    duration_s: int
    device_family: DeviceFamily     # for variety enforcement
    occluder: Occluder | None       # None only when role == HARD_CUT
    camera: list[CameraMove]        # vocabulary + amplitude + speed
    people_actions: list[PersonAction]      # named + group coverage — the anti-freeze requirement (V4)
    phases: list[ActionPhase]       # ≥3 required to justify duration_s > 5 (see V5)
    props_entering: list[Prop]      # MUST enter frame; never asserted as already present
    soundscape: str
    constraints: ConstraintSet
    effect_budget_s: float = 1.0    # people are the subject
    overrides: dict[str, str] = field(default_factory=dict)   # rule_id → user justification
```

### Validation rules enforced *before* any spend

These encode the reference project's failures as machine-checked invariants. **Rule IDs are stable** —
`04`'s repair ladder and `08`'s acceptance criteria reference them, so never renumber; only append.

| ID | Rule | Phase | Prevents | Evidence |
|---|---|---|---|---|
| **V1** | `occluder.kind not in {PARTICLE, LIGHT}` when `role != HARD_CUT` | static | dissolve | confetti (clip 12), light bloom (clip 16) |
| **V2** | `occluder is not None` when `from_photo.setting != to_photo.setting` (from `AssetAnalysis.setting`) | static | dissolve | clip 13 |
| **V3** | `occluder.coverage == FULL_FRAME` when `role != HARD_CUT` | static | dissolve | clips 12, 13, 16, 22 |
| **V4** | `min(visible, 3)` individually named `PersonAction`s, **plus** one `covers_group` action when more than 3 people are visible. Counted over **distinct** descriptors across both photos | static | freeze | clips 13, 14 |
| **V5** | `duration_s ≤ 5` unless `len(phases) ≥ 3` and `Σ approx_seconds ≥ duration_s` | static | freeze (idle time) | 14 (41% frozen) vs 14b (0%) |
| **V6** | no `PersonAction.action` matches the banned-verb list | static | fake speech | clips 14b, 14c |
| **V7** | `device_family` not used in the previous **3** clips, and no family exceeds **35%** of the film | static | repetition | *"you used the same in wall transition already"* |
| **V8** | identity change between photos ⇒ `device_family in {CONTINUOUS_TRAVEL, OBJECT_OCCLUSION}`, never an in-view morph | static | erased faces (0.8s headless) | clip 11 |
| **V9** | `effect_budget_s ≤ 1.0` | static | effect over people | clip 14b |
| **V10** | every `Prop` absent from the **resolved first frame** has `entry == FROM_FRAME_EDGE` | **deferred** | missing prop | clip 19, failed twice |
| **V11** | opening description matches the resolved first frame, not the source photo | **deferred** | invented details | 19b's phantom plaque |
| **V12** | planner-emitted strings stay short: ≤5 words for an action, ≤8 for a descriptor or `occluder.source_object`. Caps measured against real output (longest real action 3 words, longest descriptor 5) | static | prose leaking out of planning | `08 §7` item 2 |

**V6's banned-verb list:** `speaks, says, calls out, shouts, answers, mid-sentence, talking, mouths,
whispers`. Allowed instead: `laughing, clinking, reaching, turning to look, nodding, raising, setting
down, eating, shifting weight, patting a shoulder`.

**V7 is deliberately a window, not an adjacency check.** The reference user rejected *four variations of
"thing crosses the lens"* presented as four distinct ideas — so an adjacent-only test (cloth → liquid →
cloth) would pass something he'd reject. The 35% cap catches the whole-film case.

**V9 has no override path in the planner.** `overrides` exists for a *user* to accept a flagged spec at
Gate B with a recorded justification; the planner may never self-override. Otherwise these invariants decay
into suggestions.

### ⚠️ Two-phase validation — an ordering constraint, not a detail

V1–V9 are **static**: checkable at Gate B from the plan alone, before any spend. **V10 and V11 cannot be** —
they depend on the *resolved first frame*, which for every clip after the first **does not exist until the
previous clip has been generated** (`01 §2`, chaining).

Consequences, which must not be discovered during implementation:

1. Gate B validates and quotes on **V1–V9 only**. Its approval cannot promise V10/V11 compliance.
2. V10/V11 run in the generation worker **immediately before `submit()`** — still pre-spend, so a violation
   costs nothing, but it can fail *after* the user has approved the plan.
3. A late V10/V11 failure therefore needs a defined behaviour: **auto-repair** (rewrite the prop as a
   frame-edge entry — the fix that worked in clip 20) and proceed, recording the mutation. Escalate only if
   repair fails, since blocking a running film on a mid-chain validation error is far worse UX than a
   small automatic correction.

This is the single most important thing for S1 to get right, because it shapes both the Gate B contract
and the generation worker's responsibilities.

**A whip pan needs motivation but must not fake speech** — motivate with an **eyeline**
(`turns to look off to the right` → `following his look the camera whips…`). Same function, no
fabrication. This tension is real and the compiler must know about it.

---

## 4. Prompt compilers

```python
class PromptCompiler(Protocol):
    model_id: str
    def compile(self, spec: TransitionSpec, ctx: ClipContext) -> ModelPayload: ...
```

`H3KeyframeCompiler` emits the official FL2VA three-field format with its mandatory alignment header:

```
How the reference pictures align with the target video — Picture 1 (from Shot 1) aligns with the
0.00-second mark of the target video; Picture 2 (from Shot 1) aligns with the S.SS-second mark of
the target video.

integrated_multimodal_description: [Shot 1] …
overall_soundscape: …
non_diegetic_music: N/A
```

**All prompt-craft knowledge lives in compilers**, never in the planner. Each compiler owns its dialect:

- **Do not** hand-write the six-section full-reference schema — it produced a plasticky, rejected result.
  Free-form director's prose inside `integrated_multimodal_description` beat every schema tried.
- Boilerplate the H3 compiler always appends (each earned its place):
  - `Nobody speaks and no mouth forms words.`
  - `There is no static hold at any point and the shot never freezes.`
  - `At no point are two different scenes visible at the same time — there is no cross-dissolve, no fade, and no ghosting or double exposure.`
  - `No on-screen text and no subtitles.`
- The occluder sentence template, which is the single highest-value string in the project:
  > *"…{occluder} {covers}: it completely fills the entire frame with no background visible at all,
  > still moving and never holding still for a moment. The change happens entirely while {occluder}
  > fills the lens."*
- Landing template (anti-freeze):
  > *"the framing, faces, clothing and light narrow into the composition of Picture 2 while everyone
  > stays in motion — {per-person continuing actions}"*

**Never** emit `settles exactly into the composition of the final reference image`. That one sentence
caused every freeze in the reference project; the official guide warns against it explicitly.

---

## 5. Device library (data, not code)

The scorecard from the playbook becomes a queryable table. The planner selects by *fit to the two
photos*, then filters on variety and risk.

| Device | Family | Requires in source | Dissolve risk | Dead-hold risk | Freeze risk |
|---|---|---|---|---|---|
| Whip pan / motion blur | CAMERA_MOTION | a motivating eyeline or gesture | none | **none** | **none** |
| Cloth billow | OBJECT_OCCLUSION | plausible fabric | none | none | low |
| Liquid flood + drain | OBJECT_OCCLUSION | plausible liquid source | none | none | low |
| Climb/pass through vapour | ENVIRONMENT | sky, steam, cloud | none | none | medium |
| Solid object past lens | OBJECT_OCCLUSION | a held object | none | none | **high** |
| Architectural edge / doorframe | ARCHITECTURAL | wall, door, partition | none | **high if dark** | low |
| Walk-through (corridor travel) | CONTINUOUS_TRAVEL | two interior locations | none | none | low |
| Scale-warp through an object | REALITY_WARP | a colourful dense object | low | none | medium |
| Zoom-out reveal (porthole) | CAMERA_MOTION | a framable circular element | none | none | medium |
| Locked-element wipe | OBJECT_OCCLUSION | a logo/emblem to lock | none | none | n/a |
| ~~Confetti / particles~~ | PARTICLE | — | **BANNED** | — | — |
| ~~Light bloom~~ | EFFECT | — | **BANNED** | — | — |

**Two devices carry mandatory notes for the QC engine:**
- *Vapour/cloud passes* must be judged on **progressive build-up**, not peak brightness. A cloud interior
  peaks around 201 vs cloth's 213 — and that is correct. A naive brightness threshold would reject the
  clip the reference user called *"perfect"*.
- *Dark architectural edges* trade dissolve risk for dead-hold risk. Measured: 0.67s of full black.
  Prefer bright or blurred occluders where the composition allows.

**Variety enforcement operates on `family`, not on device.** The reference user rejected four variations
of "thing crosses the lens" offered as four different ideas.

---

## 6. Model routing

```python
def route(spec: ClipSpec, models: list[VideoModel], policy: RoutingPolicy) -> VideoModel:
    eligible = [m for m in models if satisfies(m.caps, spec.requirements)]
    if not eligible:
        raise NoEligibleModel(spec.requirements)
    return min(eligible, key=lambda m: policy.score(m, spec))
```

`RoutingPolicy.score` weighs: credit-funded first (see `06 §4`), then measured quality for the required
device family, then price, then latency. Routing is **per clip** — a text-bearing end card can go to the
model with the best text rendering while a whip pan goes to the cheapest capable one.

**Quality-per-device is learned, not assumed** — it comes from the Prompt Ledger (`07 §5`), which records
every prompt, model, and QC outcome. Over time this is the most defensible asset in the system.

---

## 7. Leaf-type inventory (S1 completeness checklist)

Every name used in a signature above. This list exists so none is left to an implementer's imagination —
an undefined enum is how twelve teams end up with twelve incompatible definitions.

**Enums — values are fixed here:**

| Type | Values |
|---|---|
| `OccluderKind` | `CLOTH · LIQUID · SOLID_OBJECT · ARCHITECTURAL_EDGE · MOTION_BLUR · VAPOUR · PARTICLE* · LIGHT*` (*banned for scene changes, retained so V1 can reject them explicitly rather than silently) |
| `DeviceFamily` | `CAMERA_MOTION · OBJECT_OCCLUSION · ARCHITECTURAL · CONTINUOUS_TRAVEL · ENVIRONMENT · REALITY_WARP · ACTION_DRIVEN · TEMPORAL` |
| `EntryMode` | `FROM_FRAME_EDGE · CAMERA_TRAVELS_INTO · NATIVE_TO_SCENE` |
| `CoverageMode` | `FULL_FRAME · PARTIAL` |
| `BrightnessClass` | `BRIGHT · NEUTRAL · DARK` |
| `ClipRole` | `BODY · OPENER · END_CARD · HARD_CUT` |
| `GenMode` | `KEYFRAME · REFERENCE` |
| `QCVerdict` | `PASS · REPAIR · ESCALATE` |
| `Severity` | `BLOCKING · DEGRADING · COSMETIC` |
| `FailureKind` | `API_ERROR · BALANCE · STALLED · DOWNLOAD · POLICY · QC · INVALID_PAYLOAD` |

**Value objects — S1 defines the shape:**

| Type | Must carry |
|---|---|
| `CameraMove` | documented verb (`PUSH_IN`, `PULL_OUT`, `TRUCK_LEFT/RIGHT`, `TILT_UP`, `PEDESTAL_UP`, `ARC`, `TRACKING`, `STATIC`) + amplitude + speed + ordinal |
| `Prop` | description, `entry: EntryMode`, whether it's a brand product (⇒ handling rules from the policy pack) |
| `ConstraintSet` | the boilerplate flags: `no_speech`, `no_dissolve`, `no_freeze`, `no_text`, plus policy-derived bans |
| `TaskRef` | provider id + external task id + submitted_at |
| `TaskState` | `status`, `updated_at_external`, `progress?`, `error?` — `updated_at` is **required**, stall detection depends on it |
| `CancelResult` | `cancelled · not_cancellable · already_terminal` |
| `Money` | minor units + currency; **never** a float |
| `ModelPayload` | the provider request body + the prompt text, retained verbatim for the ledger. **Attachments are stored as filesystem paths, not as the transmitted base64 data URIs** — the literal reading cost ~5 MB per 2K anchor and made the Prompt Ledger unqueryable, which is the Ledger's whole value. The body is exactly reproducible from paths + prompt at submit time |
| `BeatGrid` | bpm, downbeat timestamps, section boundaries, energy peaks |
| `PolicyPack` | as specified in `05 §1` |
| `Rendition` | resolution, bitrate, path, codec |

**Deliberately not in the contract:** anything provider-specific (H3's alignment header, its three-field
format, its `role` strings). Those live inside `H3*Compiler` and the MiniMax adapter. If a provider's
vocabulary leaks into `contracts/`, the abstraction has failed and swapping models stops being cheap.
