"""S13 — the composition root. Wave 3 integration.

Every other package is a section that owns one job and consumes its neighbours as fakes. This one
owns nothing and consumes everything: it is where the real implementations are wired together, and
the only place allowed to know all twelve names.

Two things it deliberately does not do. It contains no logic that belongs to a section, so that
nothing here is a second implementation of a decision a section already makes. And it does not
default `VideoModel` to a real provider — generation is the paid action.

Three adapters here exist for the API's benefit and are named so they can be wired without
reading this docstring: `PipelineReplanner` satisfies `pfs_api.repositories.Replanner`,
`OrchestratorJobLauncher` satisfies `pfs_api.repositories.JobLauncher`, and
`storyboard_from_plan` is the projection both of them share with anything else that has to turn a
plan into the record Gate B renders.
"""

from .compose import (
    Pipeline,
    build_pipeline,
    build_runtime,
    build_scripted_pipeline,
    load_specs,
    materialise_anchors,
    rebind_job,
    translate_plan,
)
from .context import PipelineContext
from .driver import DEFAULT_TIMEOUT_S, MAX_SLEEP_S, DriveReport, drive
from .launch import (
    Driver,
    EscalationUnsupported,
    OrchestratorJobLauncher,
    PipelineRuntimes,
    RuntimeBuilder,
    RuntimeSource,
    UnknownJob,
    run_inline,
)
from .ports import (
    MasterRecordingAssembler,
    PipelineQCJudge,
    SystemClock,
    VisionFrameInspector,
)
from .replan import (
    InMemoryPlanRequests,
    PipelineReplanner,
    PlanRequests,
    UnknownProject,
)
from .stages import DEFERRED, NOT_SELECTED, RealStageWork, StageFn
from .storyboard import device_catalogue, storyboard_from_plan

__all__ = [
    "DEFAULT_TIMEOUT_S",
    "DEFERRED",
    "MAX_SLEEP_S",
    "NOT_SELECTED",
    "DriveReport",
    "Driver",
    "EscalationUnsupported",
    "InMemoryPlanRequests",
    "MasterRecordingAssembler",
    "OrchestratorJobLauncher",
    "Pipeline",
    "PipelineContext",
    "PipelineQCJudge",
    "PipelineReplanner",
    "PipelineRuntimes",
    "PlanRequests",
    "RealStageWork",
    "RuntimeBuilder",
    "RuntimeSource",
    "StageFn",
    "SystemClock",
    "UnknownJob",
    "UnknownProject",
    "VisionFrameInspector",
    "build_pipeline",
    "build_runtime",
    "build_scripted_pipeline",
    "device_catalogue",
    "drive",
    "load_specs",
    "materialise_anchors",
    "rebind_job",
    "run_inline",
    "storyboard_from_plan",
    "translate_plan",
]
