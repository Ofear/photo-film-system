"""PFS section: analysis. See docs/08 §3.

Stages ② and ③: describe every photo, then decide which photos the film may be built from.

The load-bearing design decision is that **tone is carried, not derived**: a sharp,
well-composed, smiling memorial photo is *identified as one*, and quality cannot bury that.
Curation is still the highest-risk automated step in the system (`docs/05 §2`) because a ranker
with no notion of occasion will place Memorial Day between two party shots.

What curation does with that knowledge is the tenant's call, not this section's
(`docs/05 §2.1`, revised 2026-08-20). Detection is unconditional; exclusion is configured:

  * S11's policy verdicts, consumed through `policy_port.PolicyEngine` and never re-decided
    here, exclude when a tenant's `PolicyPack` asked them to.
  * The tone gate runs only when the active pack asks for it — `CurationConfig.for_pack`.
  * An unclassified tone is **flagged and kept**. It used to exclude; excluding a user's own
    photo because our classifier was unsure is the product overruling its user on a guess.

Selection ranks and picks from what curation allowed, and "not selected" never means "not
allowed": `CurationConfig.always_include` keeps a photo the user asked for selectable.
"""

from .clustering import DUPLICATE_THRESHOLD, Cluster, cluster, cluster_of, similarity
from .curation import (
    CurationConfig,
    CurationNote,
    CurationResult,
    ExclusionCode,
    PhotoVerdict,
    curate,
    evaluate_photo,
)
from .pipeline import AnalysisResult, AnalysisStage
from .policy_port import (
    CONTENT_BAN_TERMS,
    TOPIC_TERMS,
    NullPolicyEngine,
    PolicyEngine,
    PolicyFlag,
    TopicPolicyEngine,
    flag_excludes,
)
from .ranking import ScoreBreakdown, photo_score, rank, score_breakdown
from .schema import (
    ANALYSIS_JSON_SCHEMA,
    ANALYZER_VERSION,
    MIN_TONE_CONFIDENCE,
    PersonDescription,
    PhotoAnalysis,
    Tone,
    normalize_analysis,
    parse_tone,
)
from .selection import SECONDS_PER_PHOTO, Selection, SelectionNote, select, target_count
from .speech import (
    FALLBACK_DESCRIPTOR,
    cap_words,
    prompt_safe_descriptors,
    prompt_safe_objects,
    speech_free,
    speech_hit,
)
from .vlm import (
    ANALYSIS_INSTRUCTION,
    CachingVisionProvider,
    LLMVisionProvider,
    PhotoAnalyzer,
    image_data_uri,
)

__all__ = [
    "ANALYSIS_INSTRUCTION",
    "ANALYSIS_JSON_SCHEMA",
    "ANALYZER_VERSION",
    "CONTENT_BAN_TERMS",
    "DUPLICATE_THRESHOLD",
    "FALLBACK_DESCRIPTOR",
    "MIN_TONE_CONFIDENCE",
    "SECONDS_PER_PHOTO",
    "TOPIC_TERMS",
    "AnalysisResult",
    "AnalysisStage",
    "CachingVisionProvider",
    "Cluster",
    "CurationConfig",
    "CurationNote",
    "CurationResult",
    "ExclusionCode",
    "LLMVisionProvider",
    "NullPolicyEngine",
    "PersonDescription",
    "PhotoAnalysis",
    "PhotoAnalyzer",
    "PhotoVerdict",
    "PolicyEngine",
    "PolicyFlag",
    "ScoreBreakdown",
    "Selection",
    "SelectionNote",
    "Tone",
    "TopicPolicyEngine",
    "cap_words",
    "cluster",
    "cluster_of",
    "curate",
    "evaluate_photo",
    "flag_excludes",
    "image_data_uri",
    "normalize_analysis",
    "parse_tone",
    "photo_score",
    "prompt_safe_descriptors",
    "prompt_safe_objects",
    "rank",
    "score_breakdown",
    "select",
    "similarity",
    "speech_free",
    "speech_hit",
    "target_count",
]
