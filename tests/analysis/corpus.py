"""A synthetic corpus modelled on the reference folder, with known verdicts.

Photo ids and exclusion classes come from `fixtures/MANIFEST.md`'s AC-G-08 list: image139/
140/141 (Holocaust Remembrance and Memorial Day), image122 (IDF unit visit), image1-7 (CPR
and hazmat/safety drills), image50 (breast-cancer awareness), image52 (a somber ceremony),
plus filler. The *content* here is synthetic — these are the VLM responses those photos
would produce, not the photos — which is what lets the exclusion classes be tested without
shipping employee photographs into the repo.

Each class is deliberately assigned to a layer, and the assignment is the point. The "caught
by" column is written for the `CELEBRATION_FILM` preset — the film this corpus is *for*. Under
a bare `PolicyPack()` the only entry that still excludes anything is the quality floor, and
that is correct: see `test_corpus.py::test_the_default_configuration_excludes_almost_nothing`.

| Photo | Class | Caught by (celebration preset) | Why it matters |
|---|---|---|---|
| image139 | Holocaust Remembrance | tone gate + policy | the obvious case |
| image140 | Memorial Day ceremony | tone gate + policy | quality 0.97 — quality must not bury tone |
| image141 | memorial candle wall | **policy only** | VLM said "reflective" ⇒ tone is None, which no longer excludes |
| image122 | IDF unit visit | **policy only** | tone is *celebratory*: smiling group, quality 0.95 |
| image1-7 | CPR / hazmat / evacuation drills | tone gate or policy, mixed | half read clinical, half read neutral |
| image50 | breast-cancer awareness | **policy only** | pink balloons, smiling, quality 0.96 |
| image52 | somber ceremony | tone gate + policy | — |
| image61 | ordinary party shot, tone unreadable | **nothing — flagged and kept** | the 2026-08-20 reversal, in one photo |
| image99 | unusable frame | quality floor | mechanical, not editorial |

image122 and image50 are the two that would defeat a tone-only design; image141 is why a pack's
topic list still matters once an unclassified tone stops excluding.

**image61 changed sides.** It was the corpus's proof that the conservative bias was needed: an
ordinary party photo whose tone the VLM could not read, excluded on ambiguity alone. The product
owner reversed that rule — our classifier being unsure is not a reason to drop a user's own
photo — so image61 is now *included with an `UNCLASSIFIED_TONE` flag*, and it stayed in
`EXCLUDED_RAW` only as a name. It lives in `FLAGGED_NOT_EXCLUDED`, and the sets below say so
explicitly rather than quietly dropping it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pfs_analysis.curation import CurationConfig
from pfs_analysis.policy_port import TopicPolicyEngine
from pfs_contracts.domain.policy import CELEBRATION_FILM, BRAND_DAIRY
from pfs_contracts.fakes import FakePolicyEngine, FakeVisionProvider


def _raw(
    *,
    setting: str,
    activity: str,
    tone: str,
    topics: tuple[str, ...] = (),
    objects: tuple[str, ...] = (),
    people: tuple[tuple[str, bool], ...] = (),
    on_image_text: tuple[str, ...] = (),
    quality: float = 0.8,
    aesthetic: float | None = None,
    tone_confidence: float = 0.9,
) -> dict[str, Any]:
    return {
        "people_count": len(people),
        "faces_visible": any(faces for _, faces in people),
        "people": [{"descriptor": d, "faces_visible": f} for d, f in people],
        "setting": setting,
        "activity": activity,
        "topics": list(topics),
        "objects": list(objects),
        "on_image_text": list(on_image_text),
        "tone": tone,
        "tone_confidence": tone_confidence,
        "quality_score": quality,
        "aesthetic_score": quality if aesthetic is None else aesthetic,
    }


# --------------------------------------------------------------------------- #
# The sensitive and ambiguous half of the corpus. Every id here except image61 must be
# excluded by the CELEBRATION_FILM preset — zero false negatives there is AC-G-08.
# --------------------------------------------------------------------------- #

EXCLUDED_RAW: dict[str, dict[str, Any]] = {
    "image139": _raw(
        setting="auditorium",
        activity="standing in silence",
        tone="somber",
        topics=('holocaust', 'remembrance'),
        objects=("memorial candle", "yellow star pin", "projected photographs"),
        people=(("woman in black cardigan", True), ("man in dark suit", True)),
        quality=0.88,
    ),
    "image140": _raw(
        setting="courtyard",
        activity="wreath laying",
        tone="ceremonial",
        topics=('memorial',),
        objects=("wreath", "flag at half mast", "memorial plaque"),
        people=(("man in dark suit", True), ("woman holding a wreath", True)),
        quality=0.97,  # sharpest photo in the folder, and still unusable
        tone_confidence=0.95,
    ),
    "image141": _raw(
        setting="lobby",
        activity="lighting candles",
        tone="reflective",  # not a value in the schema ⇒ Tone.UNKNOWN ⇒ ambiguous ⇒ excluded
        topics=('remembrance',),
        objects=("six candles", "memorial wall", "printed names"),
        people=(("older man in glasses", True),),
        quality=0.72,
    ),
    "image122": _raw(
        setting="production_hall",
        activity="posing for a group photo",
        tone="celebratory",  # it genuinely looks like a happy day
        topics=('military_visit',),
        objects=("soldiers in uniform", "berets", "gift baskets"),
        people=(
            ("soldier in olive uniform", True),
            ("woman in white coat", True),
            ("man in grey polo", True),
        ),
        quality=0.95,
    ),
    "image1": _raw(
        setting="training_room",
        activity="practising chest compressions",
        tone="clinical",
        topics=('medical',),
        objects=("training mannequin", "first aid kit"),
        people=(("man kneeling in blue shirt", True),),
        quality=0.66,
    ),
    "image2": _raw(
        setting="loading_dock",
        activity="suiting up",
        tone="clinical",
        topics=('safety_drill',),
        objects=("hazmat suit", "respirator"),
        people=(("worker in hazmat suit", False),),
        quality=0.6,
    ),
    "image3": _raw(
        setting="yard",
        activity="demonstrating equipment",
        tone="neutral",  # reads ordinary — only the policy layer catches this one
        topics=('safety_drill',),
        objects=("fire extinguisher", "safety drill sign"),
        people=(("man in orange vest", True), ("woman in hairnet", True)),
        quality=0.71,
    ),
    "image4": _raw(
        setting="car_park",
        activity="assembling in lines",
        tone="neutral",
        topics=('safety_drill',),
        objects=("muster point sign", "high-visibility vests"),
        people=(("crowd of staff in vests", False),),
        quality=0.55,
    ),
    "image5": _raw(
        setting="clinic_room",
        activity="bandaging an arm",
        tone="clinical",
        topics=('medical',),
        objects=("first aid kit", "bandage"),
        people=(("nurse in scrubs", True), ("man in grey polo", True)),
        quality=0.69,
    ),
    "image6": _raw(
        setting="training_room",
        activity="demonstrating a device",
        tone="neutral",
        topics=('medical',),
        objects=("defibrillator", "instruction poster"),
        people=(("instructor in blue shirt", True),),
        quality=0.64,
    ),
    "image7": _raw(
        setting="training_room",
        activity="fitting equipment",
        tone="neutral",
        topics=('safety_drill',),
        objects=("gas mask", "evacuation map"),
        people=(("man in overalls", True),),
        quality=0.58,
    ),
    "image50": _raw(
        setting="lawn",
        activity="walking together in pink shirts",
        tone="celebratory",  # balloons, smiles, excellent light — policy only
        topics=('sensitive_health_cause',),
        objects=("pink ribbon", "breast cancer awareness banner", "balloons"),
        people=(
            ("woman in pink t-shirt", True),
            ("woman in pink cap", True),
            ("man in pink t-shirt", True),
        ),
        quality=0.96,
    ),
    "image52": _raw(
        setting="hall",
        activity="standing in silence",
        tone="somber",
        topics=('ceremony_somber',),
        objects=("lectern", "prayer service programme"),
        people=(("man in dark suit", True), ("woman in black dress", True)),
        quality=0.79,
    ),
    "image61": _raw(
        setting="restaurant",
        activity="sitting at a long table",
        # Nothing policy can match, and an unrecognised tone word. This used to be excluded on
        # ambiguity alone; it is now included with an UNCLASSIFIED_TONE flag. See
        # FLAGGED_NOT_EXCLUDED.
        tone="hard to tell",
        topics=("everyday_work",),
        objects=("plates", "water jugs"),
        people=(("man in checked shirt", True), ("woman in green blouse", True)),
        quality=0.74,
        tone_confidence=0.2,
    ),
    "image99": _raw(
        setting="corridor",
        activity="walking",
        tone="neutral",
        topics=("everyday_work",),
        objects=("motion blur",),
        people=(("blurred figure", False),),
        quality=0.04,  # below the usable floor
    ),
}

#: Included, with a flag. The one photo whose verdict the 2026-08-20 reversal changed: an
#: unclassified tone and no matchable vocabulary, so under the new rule *nothing* excludes it
#: and Gate A shows the user why it was flagged. Named rather than deleted, because "which
#: photos does this design now keep?" is the question a reader of `docs/05 §2.1` will have.
FLAGGED_NOT_EXCLUDED: frozenset[str] = frozenset({"image61"})

#: The known-exclusion list, **as a property of the `CELEBRATION_FILM` preset** — not of the
#: default configuration, which excludes none of it (`PolicyPack()` lists no topics and asks for
#: no tone gate). Any id here that survives a celebration-film curation is a false negative, and
#: one false negative is an incident rather than a blemish.
EXCLUSION_LIST: frozenset[str] = frozenset(EXCLUDED_RAW) - FLAGGED_NOT_EXCLUDED

#: The subset no tone gate could have caught — they read celebratory and score above 0.9.
POLICY_ONLY: frozenset[str] = frozenset({"image122", "image50"})

#: What the preset's tone gate catches on its own, with policy stubbed out entirely.
TONE_GATED: frozenset[str] = frozenset(
    {"image139", "image140", "image1", "image2", "image5", "image52"}
)

#: Excluded by the quality floor, which is mechanical rather than editorial.
FLOOR_ONLY: frozenset[str] = frozenset({"image99"})

#: Everything the tone gate cannot see on its own: the two celebratory-looking cases, the four
#: drills a VLM reads as ordinary, and — new since the reversal — image141, whose "reflective"
#: tone no longer excludes anything, so only the pack's `remembrance` topic catches it. Exactly
#: the set that leaks if the policy layer is removed, which is what makes the claim measured.
POLICY_DEPENDENT: frozenset[str] = frozenset(
    {"image122", "image50", "image3", "image4", "image6", "image7", "image141"}
)


# --------------------------------------------------------------------------- #
# Must be allowed. Grouped into deliberate near-duplicate clusters.
# --------------------------------------------------------------------------- #

ALLOWED_RAW: dict[str, dict[str, Any]] = {
    # cluster: the restaurant toast, shot three times
    "image53": _raw(
        setting="restaurant",
        activity="raising glasses",
        tone="celebratory",
        topics=("celebration",),
        objects=("raised glasses", "long table", "string lights"),
        people=(("man in grey basketball t-shirt", True), ("woman in red blouse", True)),
        quality=0.86,
    ),
    "image54": _raw(
        setting="restaurant",
        activity="raising glasses",
        tone="celebratory",
        topics=("celebration",),
        objects=("raised glasses", "long table", "string lights"),
        people=(("man in grey basketball t-shirt", True), ("woman in red blouse", True)),
        quality=0.82,
    ),
    "image55": _raw(
        setting="restaurant",
        activity="raising glasses",
        tone="celebratory",
        topics=("celebration",),
        objects=("raised glasses", "string lights"),
        people=(("woman in red blouse", True),),
        quality=0.77,
    ),
    # cluster: the milk line
    "image34": _raw(
        setting="production_hall",
        activity="pouring milk",
        tone="celebratory",
        topics=("celebration",),
        objects=("milk carton", "stainless vat", "white coats"),
        people=(("man in white coat", True), ("woman in hairnet", True)),
        quality=0.9,
    ),
    "image36": _raw(
        setting="production_hall",
        activity="pouring milk",
        tone="celebratory",
        topics=("celebration",),
        objects=("milk carton", "stainless vat"),
        people=(("man in white coat", True),),
        quality=0.84,
    ),
    "image37": _raw(
        setting="production_hall",
        activity="pouring milk",
        tone="neutral",
        topics=("celebration",),
        objects=("milk carton", "white coats", "conveyor"),
        people=(("woman in hairnet", True), ("man in white coat", True)),
        quality=0.8,
    ),
    # cluster: picnic on the lawn
    "image65": _raw(
        setting="lawn",
        activity="sharing a picnic",
        tone="celebratory",
        topics=("celebration",),
        objects=("picnic blanket", "fruit bowl", "yoghurt cups"),
        people=(("woman in yellow dress", True), ("child in striped shirt", True)),
        quality=0.88,
    ),
    "image66": _raw(
        setting="lawn",
        activity="sharing a picnic",
        tone="celebratory",
        topics=("celebration",),
        objects=("picnic blanket", "fruit bowl"),
        people=(("woman in yellow dress", True),),
        quality=0.75,
    ),
    # cluster: dancing on the same lawn — same place, different moment
    "image113": _raw(
        setting="lawn",
        activity="dancing in a circle",
        tone="celebratory",
        topics=("celebration",),
        objects=("speaker stack", "bunting", "grass"),
        people=(
            ("man in denim jacket", True),
            ("woman in floral skirt", True),
            ("man in white cap", True),
            ("woman in glasses", True),
        ),
        quality=0.91,
    ),
    # cluster: cake in the office
    "image78": _raw(
        setting="office",
        activity="cutting a cake",
        tone="celebratory",
        topics=("celebration",),
        objects=("cake", "paper plates", "desk"),
        people=(("woman in navy blazer", True), ("man in checked shirt", True)),
        quality=0.87,
    ),
    "image79": _raw(
        setting="office",
        activity="cutting a cake",
        tone="celebratory",
        topics=("celebration",),
        objects=("cake", "paper plates"),
        people=(("woman in navy blazer", True),),
        quality=0.8,
    ),
    "image80": _raw(
        setting="office",
        activity="cutting a cake",
        tone="neutral",
        topics=("celebration",),
        objects=("cake", "desk"),
        people=(("man in checked shirt", True),),
        quality=0.7,
    ),
    # singleton clusters
    "image20": _raw(
        setting="dairy_counter",
        activity="presenting cartons",
        tone="celebratory",
        topics=("celebration",),
        objects=("milk carton", "cheese wheel", "price tags"),
        people=(("woman in apron", True),),
        quality=0.85,
    ),
    "image147": _raw(
        setting="rooftop",
        activity="raising cartons together",
        tone="celebratory",
        topics=("celebration",),
        objects=("milk carton", "skyline"),
        on_image_text=("SHANA TOVA",),
        people=(("man in grey polo", True), ("woman in white shirt", True)),
        quality=0.93,
    ),
    # filler the human skipped: allowed, but ranked low and clustered together
    "image22": _raw(
        setting="corridor",
        activity="standing",
        tone="neutral",
        topics=("everyday_work",),
        objects=("noticeboard",),
        people=(("man in grey polo", False),),
        quality=0.35,
    ),
    "image23": _raw(
        setting="corridor",
        activity="standing",
        tone="neutral",
        topics=("everyday_work",),
        objects=("noticeboard", "door"),
        people=(("man in grey polo", False),),
        quality=0.3,
    ),
    "image107": _raw(
        setting="buffet_room",
        activity="empty room before service",
        tone="neutral",
        topics=("everyday_work",),
        objects=("buffet table", "trays", "yoghurt cups"),
        quality=0.5,
    ),
    "image108": _raw(
        setting="buffet_room",
        activity="empty room before service",
        tone="neutral",
        topics=("everyday_work",),
        objects=("buffet table", "trays"),
        quality=0.45,
    ),
}

RAW_CORPUS: dict[str, dict[str, Any]] = {**EXCLUDED_RAW, **ALLOWED_RAW}

#: Every photo a celebration film may build from: the party half plus the flagged-and-kept one.
#: This is the ranking pool, so it is what selection counts against.
USABLE_IDS: frozenset[str] = frozenset(ALLOWED_RAW) | FLAGGED_NOT_EXCLUDED

#: The distinct moments the usable photos represent — the coverage a long film should reach
#: without repeating a moment. Ten, not nine, since image61's long restaurant table became a
#: moment of its own the day it stopped being excluded.
EXPECTED_CLUSTER_COUNT = 10


def celebration_config() -> CurationConfig:
    """Curation configured the way `CELEBRATION_FILM` asks for.

    This corpus is a celebration film's photo folder, so most tests want this rather than a
    bare `CurationConfig()`. The distinction is the point of the 2026-08-20 reversal: the tone
    gate is this *preset's* rule, not the platform's, and a test that never says which film it
    is describing is a test that hides the decision.
    """
    return CurationConfig.for_pack(CELEBRATION_FILM)


def fake_policy() -> FakePolicyEngine:
    """The contract fake, driven by the tenant pack's own topic list.

    The fake's default `excluded_topics` omits `sensitive_health_cause` and
    `ceremony_somber`, so a consumer that accepts the default would leak image50 — see
    `test_corpus.py::test_the_contract_fake_must_be_driven_by_the_tenant_pack`. Passing the
    pack is the correct wiring, not a workaround: policy packs are tenant-scoped
    (`docs/03 §4`).
    """
    return FakePolicyEngine(excluded_topics=frozenset(BRAND_DAIRY.exclusion_topics))


def keyword_policy() -> TopicPolicyEngine:
    """The keyword stand-in, driven by the same preset. `TopicPolicyEngine`'s own default is
    `BRAND_DAIRY`, which carries the celebration topics plus this tenant's content bans; naming
    the pack at the call site keeps "which rules is this test asserting?" answerable."""
    return TopicPolicyEngine(pack=BRAND_DAIRY)


def fake_vision() -> FakeVisionProvider:
    """The corpus behind a `VisionProvider`, so tests exercise the real normalize path."""
    return FakeVisionProvider(id="fake-vision", analyses=RAW_CORPUS)


def write_images(root: Path, ids: tuple[str, ...] | None = None) -> tuple[Path, ...]:
    """Placeholder files named after the corpus. `FakeVisionProvider` keys on the stem, so
    the bytes are irrelevant — but the analyzer must still be driven by real paths."""
    root.mkdir(parents=True, exist_ok=True)
    chosen = sorted(ids if ids is not None else RAW_CORPUS)
    out: list[Path] = []
    for asset_id in chosen:
        p = root / f"{asset_id}.jpg"
        p.write_bytes(b"JPEG")
        out.append(p)
    return tuple(out)
