"""How good is this photo *for this film* — applied only to photos policy already allowed.

Deliberately small and explicit. The weights are a stated editorial position, not a learned
model: people are the subject (`docs/05 §1`, `composition.subject: people`), a visible face
is what makes a colleague recognise themselves in the film, and technical quality is a
tiebreaker rather than the objective.

Scores are rounded, because an unrounded float ordering is reproducible only until someone
changes a weight by 1e-9 and the selected set silently shifts.
"""

from __future__ import annotations

from pfs_contracts.domain.values import Frozen

from .schema import PhotoAnalysis, Tone

#: Weights sum to 1.0.
W_QUALITY = 0.35
W_AESTHETIC = 0.20
W_FACES = 0.20
W_PEOPLE = 0.15
W_TONE = 0.10

#: Beyond this many people the photo is already a group shot; more heads add nothing.
PEOPLE_SATURATION = 4

SCORE_PRECISION = 6


class ScoreBreakdown(Frozen):
    """Why a photo ranked where it did. Shown at Gate A next to the thumbnail."""

    asset_id: str
    total: float
    quality: float
    aesthetic: float
    faces: float
    people: float
    tone: float


def score_breakdown(analysis: PhotoAnalysis) -> ScoreBreakdown:
    quality = W_QUALITY * analysis.quality_score
    aesthetic = W_AESTHETIC * analysis.aesthetic_score
    faces = W_FACES * (1.0 if analysis.faces_visible else 0.0)
    people = W_PEOPLE * (min(analysis.people_count, PEOPLE_SATURATION) / PEOPLE_SATURATION)
    tone = W_TONE * (1.0 if analysis.tone is Tone.CELEBRATORY else 0.0)
    total = round(quality + aesthetic + faces + people + tone, SCORE_PRECISION)
    return ScoreBreakdown(
        asset_id=analysis.asset_id,
        total=total,
        quality=round(quality, SCORE_PRECISION),
        aesthetic=round(aesthetic, SCORE_PRECISION),
        faces=round(faces, SCORE_PRECISION),
        people=round(people, SCORE_PRECISION),
        tone=round(tone, SCORE_PRECISION),
    )


def photo_score(analysis: PhotoAnalysis) -> float:
    return score_breakdown(analysis).total


def rank(analyses: tuple[PhotoAnalysis, ...] | list[PhotoAnalysis]) -> tuple[PhotoAnalysis, ...]:
    """Best first. Ties break on asset id, never on input order — selection must be
    reproducible when the same corpus arrives in a different order."""
    return tuple(sorted(analyses, key=lambda a: (-photo_score(a), a.asset_id)))
