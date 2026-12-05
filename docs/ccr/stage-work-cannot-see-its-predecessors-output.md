# CCR — `StageWork` cannot see its predecessor's output, so DELIVER cannot find the film

**Filed by:** S13 · Pipeline (the composition root)
**Against:** `src/pfs_orchestrator/ports.py::StageWork`
**Status:** OPEN, and **bridged in `pfs_pipeline` rather than blocking**. Low severity, one seam.
**Kind:** port shape.

## The gap

`StageWork.__call__(step_stage: str, item_key: str) -> str` is deliberately narrow, and that
narrowness is what keeps an eleven-stage pipeline out of the orchestrator. It costs exactly one
thing, and only one stage pays it.

Stage ⑪ ASSEMBLE has a bespoke handler; it records the assembled master as the ASSEMBLE step's
`output_ref`. Stage ⑫ DELIVER goes through the port, so it is called as
`stage_work("deliver", "film")` — two strings, neither of which is a path. The master it must build
the encode ladder from is sitting in the step it depends on, and the port cannot read it.

Every other stage is unaffected, because every other stage's input is derivable from its item key:
an asset id names its photo, a clip id names its clip. `"film"` names a film whose master is a
path chosen at run time.

## Ask

One of, in preference order:

1. **Pass the predecessors' refs**: `__call__(stage, item_key, *, inputs: Mapping[str, str] = {})`
   — the `output_ref` of each dependency, keyed by stage. Additive with a default, so no existing
   implementation changes; note that `StageWork` is `runtime_checkable`, so **this is a breaking
   change to the protocol under AC-C-08** even with a default, and needs the broadcast.
2. Or give DELIVER a bespoke handler beside ASSEMBLE's, which already reads the step it depends on.
   Cheaper, and it puts the encode ladder next to the assembly it follows.

## What the pipeline does meanwhile

`pfs_pipeline.ports.MasterRecordingAssembler` wraps the real `FilmAssembler`, delegates
`assemble_cuts` untouched, and writes the returned path to `PipelineContext.master`, which
`stages._deliver` reads. `build_runtime` applies the wrapper, so a runtime built any other way
reaches DELIVER with nothing — and `_deliver`'s error message says exactly that rather than
"nothing to deliver".

The wrapper carries no assembly logic of its own, deliberately: a cut list adjusted on the way
through would be this package editing a film. Pinned by
`tests/pipeline/test_runtime.py::test_delivery_finds_the_master_the_assembler_wrote`.
