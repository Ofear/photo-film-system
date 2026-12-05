# CCR — reference mode and anchors cannot both exist, and three more things the second production round measured

**Filed by:** the 2026-08-26 truck-transition round — 3 paid generations against the live
MiniMax H3 API, plus one transition built with no generation at all
**Against:** `src/pfs_models/` (the H3 adapter and the compiler), `src/pfs_planning/`,
`docs/04-QC-ENGINE.md` §2, `docs/10-ACCEPTANCE-CRITERIA.md`
**Status:** **OPEN**
**Kind:** missing capability and one hard vendor constraint the design does not encode

Companion to `qc-misses-five-faults-a-real-owner-rejected.md`. That one is about what the QC
engine cannot see. This one is about what the *planner and the adapter* do not know.

---

## 1. The two input modes are mutually exclusive, and the design has never said so

MiniMax's own API reference:

> "if any `reference_image` / `reference_video` / `reference_audio` role appears in content,
> then `first_frame` / `last_frame` must not appear (and vice versa); the two cannot be mixed."

Confirmed a second way from an independent write-up of the V2 reference: *"A reference request
cannot also set first_frame or last_frame."*

This is not a style choice. **A reference video costs the clip both of its anchors**, and the
whole chaining design rests on anchors. Measured on the same shot, same prompt intent:

| | join into the previous clip | join out to the next clip |
|---|---|---|
| keyframe mode, both anchors real | **2.14** | 10.63 |
| reference mode, no anchors | **8.39** | **19.62** |

The reference-mode take was the better *picture* by a distance (§2). It is still unusable,
because a chained clip that does not start on its predecessor's real last frame is not chained.

**Ask:**

* `MiniMaxH3Adapter` must **refuse** a payload carrying both families, with its own error rather
  than a vendor 400. A silent vendor rejection on a paid path is the wrong failure.
* `pfs_planning` must never offer a reference video for a clip that has a predecessor. Reference
  mode is available only to a **segment head**, which is the only clip with no incoming anchor.
* `docs/02-INTERFACES.md` should carry the exclusivity next to the compile signature, because it
  is the kind of constraint that gets rediscovered expensively.

---

## 2. The model does not fail at "objects". It fails at objects that have a correct version

This round's whole failure was one truck. Three takes, three different broken trucks:

* the leading edge was a **white box-truck rear** — rear door hinges, orange corner markers —
  while the paint behind it ran in the **un-mirrored** order. Body and paint disagreed, so it
  read as reversing.
* a second take drew the whole livery a **second time** from 0.67s. One truck became two.
* prose direction (*"enters from the left"*) was ignored in every take.

Then two things worked, both first time:

* **the same truck, with a reference video and a reference image.** The paint swept the frame
  once — blue, red, cream, green, each zone stepping right one frame at a time. No repeat, no
  reversal, no re-frame, no frozen tail.
* **an occluder with no correct version at all** — the back of a man in a dark jacket crossing
  the lens. Solid at ratio **0.00**, one direction, zero lone spikes, first take.

The distinction is the finding. A Dairyco truck has an exact livery, an exact cab, an exact length
and an exact side the cab is on. Every one of those can be wrong, and words cannot pin them. A
dark jacket has **no correct version**, so there is nothing to get wrong.

**Ask:** an occluder device in `pfs_planning` needs a field saying whether it is
*brand-exact*. A brand-exact device must not be planned from words alone — it needs a visual
reference, and per §1 that means it can only be used on a segment head, or its covering frame
must first be produced and then used as an anchor. A device with no correct version
(cloth, a shoulder, a wall, powder) is always safe to plan from words.

---

## 3. Metric 14's median is skewed by the occluder it is supposed to ignore

The stall test compares each frame against **the clip's own median** motion. An occluder that
crosses the lens is the fastest thing in the shot, so it drags that median up, and every calm
frame before and after it then reads as a stall.

Measured on one transition: whole-clip median **13.33**, median of the frames with no occluder
present **1.41**. A factor of **9.4**. The opening ran at 0.90× the plate's own median — normal —
and was still flagged, because against the whole-clip median it was 0.10×.

**Ask:** metric 14 computes its median from frames where the occluder is **not** present, not
from the whole clip. This is the third conditional guard, alongside the two already filed:
metric 13 needs a detailed middle, metric 14 needs a detailed frame, and now metric 14 also
needs an occluder-free median.

---

## 4. Landing is structurally worse than chaining, and the design treats them as one thing

`first_frame` is honoured. `last_frame` is a suggestion. Measured across this round and the last:

| what the clip had to match | measured |
|---|---|
| its predecessor's real last frame, as `first_frame` | 0.41, 2.14 |
| a successor clip that **already exists**, as `last_frame` | 10.63, 11.13, 19.62 |

The 10.63 case is worth reading closely: the occluder had fully cleared the lens by 3.92s, and
the people, the place and the framing were all correct. The model had simply ended **slightly
zoomed in** compared to the frame it was told to land on.

So a clip whose successor is already fixed cannot be anchored on both sides. The chain is
one-directional and the design does not say so anywhere.

**Ask:** `pfs_planning` should mark a clip whose successor already exists as **landing-bound**,
and a landing-bound seam should either regenerate the successor from the new clip's real last
frame (turning a landing back into a chain), or be flagged for assembly to carry a short
4–8 frame cross-fade. Assembly cannot invent that decision at cut time; planning has to state it.

---

## 5. Not every transition has to be generated

One transition in this round was built with **no API call at all**: two real 2K frames, one
cut-out with an alpha channel, a horizontal box blur for a true 180° shutter, and a constant
travel speed. Its numbers were the best in the film — join in **0.41**, join out **0.50**, zero
sign changes in travel direction, zero frozen tail, cost **$0**.

The owner rejected it on picture quality, and was right: the cut-out was 1171×730 and had to be
scaled 4.6×. That is a limit of the *source art*, not of the method.

This is not an ask, it is a note for whoever plans devices later. When a transition is a rigid
object crossing the lens and a high-resolution cut-out exists, compositing beats generation on
every measurable axis and costs nothing. The system currently has no path that can express that,
and `docs/01` assumes every clip is generated.

---

## Who is affected

| Section | Effect |
|---|---|
| **S5 models** | §1 the adapter must refuse mixed-family payloads; §2 brand-exact devices need a reference, not words |
| **S4 planning** | §1 reference mode only on a segment head; §2 the brand-exact flag; §4 the landing-bound flag |
| **S7 qc** | §3 metric 14's median must exclude the occluder |
| **S8 assembly** | §4 a landing-bound seam needs a stated cross-fade, decided by planning not by assembly |
| **S1 contracts** | new fields for §2 and §4. Additive |
