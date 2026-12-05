"""PFS section S5: prompt compilers, model adapters and the capability-aware router.

See `docs/08 §3`. This package owns **all prompt prose** — every template in `docs/02 §4` and
the playbook's Part II. The planner (S4) emits structure (`occluder.kind = CLOTH`); the
sentence that reaches the model is written here. If a sentence destined for a model appears in
any other package, the boundary has leaked (`docs/08 §7 item 2`).

Three rules from the reference project are enforced in code rather than left to reviewers:

* **Never** emit "settles exactly into the composition of the final reference image". That one
  sentence caused every freeze. `prose.self_check` rejects it, and the landing template
  replaces it with a duration under 5s, a named action per visible person, and an explicit
  no-hold clause.
* **Never** render speech. `pfs_contracts.validation.banned_verbs` runs on our own output —
  with `allow_negations=True`, since the clause that forbids speech contains a speech stem —
  and a camera move is motivated by an **eyeline** instead.
* **A scene change is hidden by solid opaque matter in motion**, and the change is scheduled
  inside the occlusion window: "The change happens entirely while {occluder} fills the lens."
  Light, colour and atmosphere all read as blending.
"""

from .compilers import (
    H3KeyframeCompiler,
    H3ReferenceCompiler,
    H3ScriptCompiler,
    alignment_header,
)
from .errors import ProviderContractError
from .minimax import MiniMaxH3Adapter, RecordedTransport, StallAction, StallDetector
from .prose import ProseViolation, find_blend_phrase, find_freeze_phrase, self_check
from .router import (
    Degradation,
    DegradationKind,
    DegradationRefused,
    NoEligibleModel,
    RoutingDecision,
    RoutingPolicy,
    route,
)
from .secrets import Secret

__all__ = [
    "Degradation",
    "DegradationKind",
    "DegradationRefused",
    "H3KeyframeCompiler",
    "H3ReferenceCompiler",
    "H3ScriptCompiler",
    "MiniMaxH3Adapter",
    "NoEligibleModel",
    "ProseViolation",
    "ProviderContractError",
    "RecordedTransport",
    "RoutingDecision",
    "RoutingPolicy",
    "Secret",
    "StallAction",
    "StallDetector",
    "alignment_header",
    "find_blend_phrase",
    "find_freeze_phrase",
    "route",
    "self_check",
]
