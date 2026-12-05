# CCR — `Encoder.concat` cannot express the shared-frame trim, so the protocol cannot produce a stall-free film

**Filed by:** S8 (Assembly & Delivery)
**Against:** `src/pfs_contracts/protocols/__init__.py`, `Encoder`
**Status:** **RESOLVED** — S1 accepted, as a separate `FilmAssembler` protocol rather than a fifth
`Encoder` method. Implemented in `pfs_assembly`; see the Resolution section.
**Kind:** additive contract change

---

## The gap

```python
class Encoder(Protocol):
    def concat(self, clips: list[Path], audio: Path | None, dest: Path) -> Path: ...
```

A film is not a list of whole clips. `docs/01 §8` requires **one frame trimmed off the start of
every chained clip**, because clip N+1 was generated *from* clip N's real last frame and that frame
therefore exists in both files. `docs/10` grades the result as **AC-M1-08**, *"the criterion that
matters most"*: no 1-frame stalls, no per-clip fixes.

`concat`'s signature has nowhere to say which frames of each clip to use. So a caller holding only
the protocol cannot ask for the trim, and therefore cannot get a film that satisfies AC-M1-08.
There is also no way to express the end card (a still held for N frames), the music bed's start
offset — the reference film's song starts at frame 730, not at zero — or per-item ambience gain.

## Why S8 did not widen `concat` locally

Two options were available and both are worse than filing this:

1. **Make `concat` trim silently.** Rejected. A protocol method that quietly edits its input is
   worse than a limited one: a caller asking for "these clips, joined" would get a film one frame
   per join shorter than the clips it handed over, and the only place that becomes visible is a
   frame-count mismatch nobody is looking for. `tests/assembly/test_assemble.py::
   test_concat_is_literal_and_does_not_secretly_trim` pins the honest behaviour.
2. **Add a keyword argument to the protocol.** That is editing `pfs_contracts`, which S8 may not do.

## What S8 does instead

`concat` implements its contract exactly — whole clips, in order, re-encoded — and the real entry
point is S8's own:

```python
FFmpegEncoder.assemble(timeline: Timeline, dest: Path, ...) -> AssemblyResult
```

`Timeline` (in `pfs_assembly/timeline.py`) is a gapless sequence of `Item(source, src_in, length,
role, is_still, shared_frame_trim)` at one frame rate, plus an optional `MusicBed`. It is pure
arithmetic — no I/O — which is what makes the cut points comparable with the hand-assembled
`Dairyco-2026.kdenlive` without encoding anything.

Cost of the workaround: the orchestrator's assembly step must depend on `pfs_assembly` rather than
on the protocol alone, which is precisely the coupling `docs/08 §1` exists to prevent. That is the
whole reason this is filed rather than absorbed.

## Minimal change proposed

Additive, and it keeps every existing caller working:

```python
@dataclass(frozen=True)
class ClipCut:
    """One clip's contribution to a film, in frames."""
    source: Path
    src_in: int = 0
    length: int | None = None      # None = to the end of the source
    is_still: bool = False

class Encoder(Protocol):
    def concat(self, clips: list[Path], audio: Path | None, dest: Path) -> Path: ...
    def assemble(self, cuts: list[ClipCut], audio: Path | None, dest: Path, *, fps: int) -> Path:
        ...
```

Frames, not seconds. At 24 fps a frame is 41.67 ms and container durations are stored to 10 ms, so
a seconds-based cut list is a quarter-frame away from wrong before it starts — and one frame is
exactly the error AC-M1-08 is about.

## Who is affected

| Section | Effect |
|---|---|
| S6 orchestrator | the assembly step gains a real signature to build; today it can only call `concat` and get a film with a stall at every join |
| S9 api | none — it serves the master and the renditions, not the cut list |
| S12 telemetry | `assemble` is worth a span attribute for item count; `concat` is not enough to describe what happened |
| S7 qc | none |

Not urgent for Wave 2: S8 ships the richer path today and nothing is blocked. It matters at Wave 3
integration, where the orchestrator swaps its fake for the real encoder and finds the protocol
cannot carry the request it needs to make.

---

## Resolution

S1 accepted the gap and **rejected the shape S8 proposed**, correctly. Adding `assemble` to
`Encoder` would have broken `isinstance` for every existing implementation even with a default
body, because `Encoder` is `runtime_checkable` — recorded as **AC-C-08**. The answer is a separate
protocol, the third time this build has needed that answer (after `FrameInspector` and
`BytesVisionProvider`):

```python
@runtime_checkable
class FilmAssembler(Protocol):
    def assemble_cuts(
        self, cuts: list[ClipCut], audio: Path | None, dest: Path, *, fps: int
    ) -> Path: ...
```

`ClipCut` landed as `pfs_contracts.domain.values.ClipCut` (`source`, `src_in`, `length`,
`is_still`), frames-not-seconds, with the quarter-frame argument in its docstring.

**The method name is the part worth remembering.** S1 named it `assemble_cuts`, not `assemble`,
and checked what would have happened otherwise: `FFmpegEncoder.assemble(timeline, dest)` and
`FakeEncoder.assemble(timeline, dest)` would both have satisfied `isinstance(…, FilmAssembler)`
on a completely different signature — a silent false positive at exactly the Wave 3 swap this CCR
was filed to protect. A structural protocol matches on names, so the name *is* the compatibility
check.

Implemented in S8:

- `FFmpegEncoder.assemble_cuts` and `FakeEncoder.assemble_cuts`, both thin adapters over the
  shared `timeline.timeline_from_cuts` conversion, so there is one implementation of the cut
  arithmetic rather than two that can drift. `assemble(Timeline, …)` stays the native entry point —
  it is the only one that can express `role`, per-item join repair, or a music bed's offset.
- `timeline_from_cuts` resolves `length=None` by **decoding and counting** (`ffmpeg.count_frames`)
  rather than from the container header, which is right most of the time and therefore dangerous
  for the one number AC-M1-08 is about. A still with no `length` is an error, not a one-frame end
  card. The fake injects its own resolver so it stays offline.
- `conformance.check_protocol` now checks `FilmAssembler` too, and `check_behaviour` asserts a cut
  list's `src_in`/`length` actually reach the encoder — the specific failure of a thin adapter, and
  invisible without counting the rendered frames.
- Tests: `isinstance` for both implementations; `test_the_protocols_method_name_is_not_assemble`
  pins the naming decision against `FilmAssembler.__protocol_attrs__` so renaming it back fails;
  `test_the_adapter_renders_exactly_the_frames_the_cut_list_asked_for` verifies through a real
  encode that a 12 + 11 cut list renders 23 frames with the trimmed clip starting at source frame 1.

### One loose end for S1

`ClipCut` is **not re-exported from `pfs_contracts.domain`** — only from
`pfs_contracts.domain.values`. Every other value object S8 consumes (`Rendition`, `ClipRole`) is
available from the package root, so `from pfs_contracts.domain import ClipCut` raises `ImportError`.
S8 imports from `.values` and is unblocked; worth adding to `domain/__init__.py` before S6 and S9
reach for it.
