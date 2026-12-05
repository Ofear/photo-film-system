"""The per-photo analysis schema — stage ② output, one row per (asset, analyzer_version).

`tone` is a FIRST-CLASS field, not a number derived from quality or aesthetics
(`docs/05 §2.2`). The reference photo folder held Holocaust Remembrance Day, Memorial Day,
an IDF unit visit, CPR and hazmat drills and a breast-cancer awareness event mixed in with
party shots. A high-quality memorial photo is still a memorial photo: quality must not be
able to outvote tone, which is only true if tone is carried separately all the way to the
exclusion decision.

`Tone` and `EXCLUDING_TONES` now come from `pfs_contracts.domain.enums` (S1 accepted the CCR
in `docs/ccr/analysis-vision-and-policy-gaps.md`). The contract has no `UNKNOWN` member, so
mapping raw vision output onto the enum is this module's job and the only two normalization
rules that matter are:

  1. **An unrecognised or missing tone becomes `None`, never `NEUTRAL`, and never an
     exception.** `None` means *we do not know*, and claiming `NEUTRAL` instead would be this
     module inventing a classification the model never gave. Raising would cost a job rather
     than a row.

     **`None` no longer excludes** (`docs/05 §2.1`, revised 2026-08-20): it is reported at
     Gate A as "we could not classify this photo's tone" and the photo stays in. Dropping a
     user's own photo because our vision model was unsure about it is the product overruling
     its user on a guess. That makes honest `None`s *more* important, not less — the flag is
     only useful if it means what it says.
  2. **Text that reaches the model is scanned for fabricated speech.** `PersonAction.who`
     and `Occluder.source_object` are copied verbatim out of `PhotoFacts` and land in the
     prompt, so a descriptor like "woman answering the phone" is a fabricated-speech leak
     with this section as its source. See `speech.py`; the stored row keeps the VLM's words
     and only the `to_photo_facts()` projection is trimmed.
  3. **People are never silently dropped.** A provider that reports a count but no
     descriptors gets placeholder descriptors, because `PhotoFacts.people == ()` reads to
     V4/V8 as "nobody visible" and disables the anti-freeze and identity rules — a false
     PASS. Placeholders are per-asset, so V8 sees an identity change it cannot prove is
     safe and falls back to an occluded or travelled device. Accurate in both cases, which is
     the point: these rules keep the *description* faithful. None of them refuses a photo.
"""

from __future__ import annotations

from typing import Any

from pydantic import ConfigDict, Field, field_validator

from pfs_contracts.domain.enums import Tone
from pfs_contracts.domain.values import Frozen, PersonFacts, PhotoFacts

from .speech import cap_words, prompt_safe_descriptors, prompt_safe_objects, scan, speech_free

#: Bumped whenever the schema or the normalizer changes meaning. `asset_analysis` carries
#: one row per (asset, analyzer_version) precisely so a re-analysis stays comparable — and
#: "2" is exactly that case: `topics` was added and an unmappable tone became `None` rather
#: than a local UNKNOWN member, so v1 and v2 rows are not comparable.
ANALYZER_VERSION = "2"


#: Free-text tone words a VLM actually returns, mapped onto the fixed values. Anything not
#: listed becomes None rather than being guessed at.
_TONE_ALIASES: dict[str, Tone] = {
    "celebration": Tone.CELEBRATORY,
    "celebratory": Tone.CELEBRATORY,
    "festive": Tone.CELEBRATORY,
    "joyful": Tone.CELEBRATORY,
    "happy": Tone.CELEBRATORY,
    "party": Tone.CELEBRATORY,
    "warm": Tone.CELEBRATORY,
    "neutral": Tone.NEUTRAL,
    "everyday": Tone.NEUTRAL,
    "candid": Tone.NEUTRAL,
    "documentary": Tone.NEUTRAL,
    "somber": Tone.SOMBER,
    "sombre": Tone.SOMBER,
    "solemn": Tone.SOMBER,
    "mournful": Tone.SOMBER,
    "grieving": Tone.SOMBER,
    "memorial": Tone.SOMBER,
    "ceremonial": Tone.CEREMONIAL,
    "ceremony": Tone.CEREMONIAL,
    "formal": Tone.CEREMONIAL,
    "commemorative": Tone.CEREMONIAL,
    "clinical": Tone.CLINICAL,
    "medical": Tone.CLINICAL,
    "instructional": Tone.CLINICAL,
    "training": Tone.CLINICAL,
}


def parse_tone(value: Any) -> Tone | None:
    """Coerce whatever the provider said into a contract tone.

    Unrecognised, absent or non-string ⇒ `None`, meaning unclassified: curation reports it and
    keeps the photo (`curation.py`). Never raises — a surprising VLM label must cost nothing
    but a flag.
    """
    if isinstance(value, Tone):
        return value
    if not isinstance(value, str):
        return None
    return _TONE_ALIASES.get(value.strip().lower().replace("-", "_"))


class PersonDescription(Frozen):
    """One person as the VLM describes them.

    `descriptor` is the string the planner will put in a `PersonAction.who`
    ("man in grey basketball t-shirt"), so it must be visually discriminating rather than
    an index.
    """

    descriptor: str
    faces_visible: bool = False
    box: tuple[float, float, float, float] | None = None  # x, y, w, h in 0..1

    def to_person_facts(self) -> PersonFacts:
        return PersonFacts(descriptor=self.descriptor, faces_visible=self.faces_visible)


class PhotoAnalysis(Frozen):
    """One `asset_analysis` row (`docs/03 §1`), as a value object."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    asset_id: str
    analyzer_id: str
    analyzer_version: str = ANALYZER_VERSION

    people_count: int = 0
    faces_visible: bool = False
    people: tuple[PersonDescription, ...] = ()

    setting: str = "unknown"
    activity: str = "unknown"
    objects: tuple[str, ...] = ()
    on_image_text: tuple[str, ...] = ()

    #: Occasion tags the VLM was asked to declare ("memorial", "safety_drill"). They travel
    #: to policy as `PhotoFacts.topics`, which is how a topic exclusion fires on a declared
    #: subject rather than only on a keyword that happens to appear in the description.
    topics: tuple[str, ...] = ()

    #: `None` means unclassified — the analyzer was unsure. It is *flagged* at Gate A and does
    #: not exclude (`docs/05 §2.1`, revised). There is no "unknown" member to hide in, so a
    #: consumer cannot mistake "we don't know" for a tone the model actually gave; see
    #: `parse_tone`.
    tone: Tone | None = None
    tone_confidence: float = 0.0

    quality_score: float = 0.0
    aesthetic_score: float = 0.0

    #: `("field:verb", ...)` for every text field whose wording contains a speech verb
    #: (`speech.py`). Recorded, never repaired in place: the row is evidence.
    speech_flags: tuple[str, ...] = ()

    #: Whatever the provider returned, kept verbatim. Re-classification without re-calling
    #: the VLM is the difference between a cheap schema change and re-analysing 148 photos.
    raw: dict[str, Any] = Field(default_factory=dict)

    @field_validator("quality_score", "aesthetic_score", "tone_confidence")
    @classmethod
    def _unit_range(cls, v: float) -> float:
        if not 0.0 <= v <= 1.0:
            raise ValueError("scores are 0.0-1.0")
        return v

    @field_validator("people_count")
    @classmethod
    def _non_negative(cls, v: int) -> int:
        if v < 0:
            raise ValueError("people_count must be >= 0")
        return v

    @property
    def visible_people(self) -> tuple[PersonDescription, ...]:
        return tuple(p for p in self.people if p.faces_visible)

    @property
    def text_and_objects(self) -> tuple[str, ...]:
        return self.objects + self.on_image_text

    def to_photo_facts(self) -> PhotoFacts:
        """The shared shape: what S4's validators read AND what a `PolicyEngine` screens.

        `tone`, `caption`, `topics` and `text_in_image` are carried because the protocol
        screens `PhotoFacts` — an engine that never receives the tone cannot enforce a tone
        rule a tenant asked for, and dropping it here would turn every tone-only exclusion into
        a keyword fallback, which is the false-negative class AC-G-08 forbids for a
        `CELEBRATION_FILM` pack.

        Descriptors, the caption and object names are **speech-trimmed and V12-capped** on
        the way out (`speech.py`). This is the boundary where analysis text stops being a record and
        starts being prompt material: S4 copies a descriptor into `PersonAction.who` and an
        object into `Occluder.source_object`, and S5 emits both verbatim. `speech_flags`
        keeps what was trimmed and why.
        """
        trimmed = prompt_safe_descriptors([p.descriptor for p in self.people])
        return PhotoFacts(
            photo_id=self.asset_id,
            setting=self.setting,
            people=tuple(
                PersonFacts(descriptor=descriptor, faces_visible=person.faces_visible)
                for descriptor, person in zip(trimmed, self.people, strict=True)
            ),
            objects=prompt_safe_objects(self.objects),
            tone=self.tone,
            caption=cap_words(speech_free(self.activity)),
            topics=self.topics,
            text_in_image=self.on_image_text,
        )


#: The JSON schema handed to `VisionProvider.analyze`. Output is schema-constrained, never
#: free text — the pipeline passes structure (`docs/02 §2`).
ANALYSIS_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "people_count",
        "faces_visible",
        "setting",
        "activity",
        "objects",
        "on_image_text",
        "tone",
        "quality_score",
    ],
    "properties": {
        "people_count": {"type": "integer", "minimum": 0},
        "faces_visible": {
            "type": "boolean",
            "description": (
                "true only if at least one face is clearly and unambiguously visible. This "
                "gates the never-fabricate-a-face invariant, so guessing true is worse than "
                "guessing false."
            ),
        },
        "people": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["descriptor", "faces_visible"],
                "properties": {
                    "descriptor": {
                        "type": "string",
                        "description": (
                            "visually discriminating, e.g. 'man in grey basketball t-shirt'; "
                            "never a name and never an index"
                        ),
                    },
                    "faces_visible": {"type": "boolean"},
                    "box": {
                        "type": "array",
                        "items": {"type": "number"},
                        "minItems": 4,
                        "maxItems": 4,
                    },
                },
            },
        },
        "setting": {"type": "string", "description": "e.g. restaurant, production_hall, lawn"},
        "activity": {"type": "string", "description": "e.g. toasting, plating, standing in line"},
        "objects": {"type": "array", "items": {"type": "string"}},
        "on_image_text": {
            "type": "array",
            "items": {"type": "string"},
            "description": "text visible in the photo, transcribed verbatim",
        },
        "topics": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "occasion tags for this photo, chosen from: memorial, remembrance, "
                "holocaust, military_visit, medical, safety_drill, "
                "sensitive_health_cause, ceremony_somber, celebration, everyday_work. "
                "Tag every one that applies, even if the photo also looks festive."
            ),
        },
        "tone": {
            "type": "string",
            "enum": [t.value for t in Tone],
            "description": (
                "the occasion's tone. somber/ceremonial/clinical cover memorial and "
                "remembrance days, military visits, medical and safety drills and any "
                "commemorative event. If unsure, say so in tone_confidence rather than "
                "choosing neutral."
            ),
        },
        "tone_confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "quality_score": {"type": "number", "minimum": 0, "maximum": 1},
        "aesthetic_score": {"type": "number", "minimum": 0, "maximum": 1},
    },
}

#: Below this, a stated tone is not trusted and degrades to None (⇒ reported as unclassified,
#: which is a flag at Gate A and not an exclusion).
MIN_TONE_CONFIDENCE = 0.35


def _coerce_str_tuple(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    if isinstance(value, list | tuple):
        return tuple(str(v) for v in value if str(v).strip())
    return ()


def _coerce_topics(value: Any) -> tuple[str, ...]:
    """Topic tags normalized to the snake_case ids a policy pack lists."""
    return tuple(
        t.strip().lower().replace(" ", "_").replace("-", "_") for t in _coerce_str_tuple(value)
    )


def _coerce_unit(value: Any, default: float = 0.0) -> float:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return default
    return min(1.0, max(0.0, f))


def _coerce_people(raw: Any, *, asset_id: str, count: int, faces: bool) -> tuple[
    PersonDescription, ...
]:
    described: list[PersonDescription] = []
    if isinstance(raw, list | tuple):
        for entry in raw:
            if isinstance(entry, dict) and str(entry.get("descriptor", "")).strip():
                box = entry.get("box")
                described.append(
                    PersonDescription(
                        descriptor=str(entry["descriptor"]).strip(),
                        faces_visible=bool(entry.get("faces_visible", faces)),
                        box=(
                            tuple(float(v) for v in box)  # type: ignore[arg-type]
                            if isinstance(box, list | tuple) and len(box) == 4
                            else None
                        ),
                    )
                )
            elif isinstance(entry, str) and entry.strip():
                described.append(PersonDescription(descriptor=entry.strip(), faces_visible=faces))
    if described:
        return tuple(described)
    # No descriptors, but a count: synthesise per-asset placeholders. An empty tuple would
    # read to V4 as "nobody visible" and silently switch off the anti-freeze rule.
    return tuple(
        PersonDescription(descriptor=f"{asset_id} person {i + 1}", faces_visible=faces)
        for i in range(count)
    )


def normalize_analysis(
    raw: dict[str, Any],
    *,
    asset_id: str,
    analyzer_id: str,
    analyzer_version: str = ANALYZER_VERSION,
) -> PhotoAnalysis:
    """Turn one provider response into a `PhotoAnalysis`.

    Never raises on a malformed response: a provider that omits a field must produce a *usable,
    honestly flagged* row, not a pipeline crash 148 photos in. It used to have to produce an
    *excludable* row; a blind analyzer now costs the user flags to read, not their photos.
    """
    quality = _coerce_unit(raw.get("quality_score"))
    count = raw.get("people_count", 0)
    try:
        count = max(0, int(count))
    except (TypeError, ValueError):
        count = 0
    faces = bool(raw.get("faces_visible", False))

    tone = parse_tone(raw.get("tone"))
    # A provider that doesn't report confidence is taken at its word on the tone itself;
    # one that reports low confidence is not.
    confidence = _coerce_unit(raw.get("tone_confidence"), default=1.0)
    if tone is not None and confidence < MIN_TONE_CONFIDENCE:
        # A tone the model is unsure of is an unclassified tone. That is now a flag rather than
        # an exclusion, so the degradation is purely about not overstating what we know.
        tone = None

    people = _coerce_people(raw.get("people"), asset_id=asset_id, count=count, faces=faces)
    objects = _coerce_str_tuple(raw.get("objects"))
    on_image_text = _coerce_str_tuple(raw.get("on_image_text"))
    activity = str(raw.get("activity") or "unknown").strip().lower()
    return PhotoAnalysis(
        asset_id=asset_id,
        analyzer_id=analyzer_id,
        analyzer_version=analyzer_version,
        people_count=max(count, len(people)),
        faces_visible=faces or any(p.faces_visible for p in people),
        people=people,
        setting=str(raw.get("setting") or "unknown").strip().lower(),
        activity=activity,
        objects=objects,
        on_image_text=on_image_text,
        topics=_coerce_topics(raw.get("topics")),
        speech_flags=scan(
            {
                "activity": (activity,),
                "objects": objects,
                "on_image_text": on_image_text,
                "descriptor": tuple(p.descriptor for p in people),
            }
        ),
        tone=tone,
        tone_confidence=confidence,
        quality_score=quality,
        aesthetic_score=_coerce_unit(raw.get("aesthetic_score"), default=quality),
        raw=dict(raw),
    )
