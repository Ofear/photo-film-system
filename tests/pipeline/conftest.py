"""Fixtures shared by every Wave 3 integration test.

Lives here rather than in one test module because four files need the same planned film: the
deterministic chain (`test_integration.py`), the runtime built around it (`test_runtime.py`), a
Gate B edit re-planned through the real planner (`test_replan.py`) and an API launch that drives
the orchestrator (`test_launch.py`). One corpus, one plan, four seams.
"""

from __future__ import annotations

import io

import pytest
from PIL import Image

from pfs_contracts.fakes import FakeStorage
from pfs_pipeline import build_pipeline
from pfs_policy import PolicyPackSpec, TenantPolicyEngine

PHOTO_COUNT = 12

#: Varied facts, because the planner is right to refuse a uniform corpus.
#:
#: `FakeVisionProvider` returns `setting="unknown"` with no objects for every photo, and
#: `planner.py:72` says exactly what that produces: "a corpus with nothing in it: bare rooms in
#: one setting support only a whip pan". The planner then raises `PlanningInfeasible` — correctly,
#: and it took a real integration run to see it. `FakeVisionProvider` also cannot be scripted here:
#: it keys canned analyses by filename STEM, and an anchor's stem is a content hash nobody knows
#: at test-authoring time.
#:
#: These settings are the ones the reference corpus actually held.
#:
#: The object lists are long on purpose, and their length is the fidelity that matters most here.
#: A real VLM asked what is in a photo of a room full of people returns five to ten things; an
#: earlier draft of this fake returned two, and two objects satisfy one or two of
#: `devices.REQUIREMENT_KEYWORDS` — which offers the planner one or two device *families*, and V7's
#: 3-clip window then kills the route on the fourth clip no matter how many photos there are. The
#: planner is not fussy about photo count. It is fussy about how many families a pair can support.
_SCENES: tuple[dict[str, object], ...] = (
    {
        "setting": "production_hall",
        "activity": "walking the line",
        "objects": ["wooden crate", "pallet", "white coat", "steel door", "wall clock", "steam"],
    },
    {
        "setting": "canteen",
        "activity": "pouring a drink",
        "objects": ["glass jug", "kettle", "tray", "apron", "doorway", "flowers"],
    },
    {
        "setting": "restaurant",
        "activity": "sharing a table",
        "objects": ["tray", "glass", "tablecloth", "plate", "pillar", "birthday cake"],
    },
    {
        "setting": "lobby",
        "activity": "arriving together",
        "objects": ["glass door", "banner", "scarf", "clock", "box", "display"],
    },
    {
        "setting": "warehouse",
        "activity": "laughing together",
        "objects": ["shelving", "bouquet", "cardboard box", "jacket", "mist", "drum"],
    },
    {
        "setting": "office",
        "activity": "gathered at a desk",
        "objects": ["wall clock", "mug", "clipboard", "partition", "curtain", "packaging"],
    },
    {
        "setting": "kitchen",
        "activity": "plating up",
        "objects": ["steam", "ladle", "towel", "plate", "milk carton", "doorframe"],
    },
    {
        "setting": "showroom",
        "activity": "unpacking a display",
        "objects": ["display", "milk carton", "dairyco sign", "basket", "column", "fruit"],
    },
)

#: How many photos share one setting *and* one group of people.
#:
#: NOT a tuning knob — it is the one fact about a real corpus this fake has to carry. A company's
#: 141 photos are not 141 distinct rooms holding 141 distinct crowds; they are a few dozen moments,
#: several frames each. `order_photos` is built to exploit exactly that: it groups by setting and
#: then chains by people, so a corpus with one photo per setting hands the planner a route of
#: nothing *but* identity changes.
#:
#: That route is unplannable by counting alone: an identity change narrows selection to
#: `IDENTITY_SAFE_FAMILIES` (`object_occlusion`, `continuous_travel`) plus the hard cut — three
#: families against a `VARIETY_WINDOW` of 3 — so it dies on the fourth clip at any corpus quality,
#: real photos included. Measured, and filed as
#: `docs/ccr/planning-identity-change-routes-are-unplannable.md`.
MOMENT_RUN = 3


class VariedVision:
    """A `VisionProvider` handing each photo a different plausible scene, round-robin by call."""

    id = "varied-vision"

    def __init__(self) -> None:
        self._seen: dict[str, int] = {}

    def analyze(self, image, schema):
        index = self._seen.setdefault(str(image), len(self._seen))
        moment = index // MOMENT_RUN
        scene = _SCENES[moment % len(_SCENES)]
        # `people` rather than `people_count` alone: the descriptor is what V8 and
        # `is_identity_change` compare, and a bare count cannot express "the same three
        # colleagues, one frame later". Reporting no `people` is what made this fixture fail —
        # S3 then assigns per-asset placeholders, correctly, and every pair reads as a change.
        return {
            "people_count": 3,
            "faces_visible": True,
            "people": [
                {"descriptor": f"colleague {moment}-{n}", "faces_visible": True} for n in range(3)
            ],
            "on_image_text": [],
            "tone": "celebratory",
            "quality_score": 0.85,
            **scene,
        }


def _photo(seed: int, size: tuple[int, int] = (1600, 1200)) -> bytes:
    """A distinguishable JPEG. Distinguishable matters: identical images would be collapsed by
    dedupe, and a test whose photos all vanish proves nothing about the rest of the pipeline."""
    image = Image.new("RGB", size, (20 + seed * 25, 90, 200 - seed * 15))
    for x in range(0, size[0], 160):
        for y in range(0, size[1], 120):
            if (x // 160 + y // 120 + seed) % 2:
                image.paste((240, 240 - seed * 20, 30), (x, y, x + 150, y + 110))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=88)
    return buffer.getvalue()


@pytest.fixture
def uploads() -> list[tuple[str, bytes]]:
    return [(f"photo{i:02d}.jpg", _photo(i)) for i in range(PHOTO_COUNT)]


#: The whole deterministic chain, on real pixels through real sections: ingest, anchors, analysis,
#: curation, planning.
#:
#: This fixture was skipped when it was first written, on the reading that the planner was refusing
#: for lack of corpus quality. It was not. `VariedVision` reported no `people`, so S3 assigned
#: per-asset PLACEHOLDER descriptors (`schema.py` §3 — deliberately, so V8 cannot get a false PASS),
#: which made *every* pair an identity change. That narrows selection to three families against a
#: `VARIETY_WINDOW` of 3 and the route dies on the fourth clip by counting alone — at any corpus
#: quality, real photos included. Filed as
#: `docs/ccr/planning-identity-change-routes-are-unplannable.md`.
#:
#: So the fake now reports people, and reports them recurring across neighbouring photos the way a
#: company's own corpus does. That is the missing input restored, not the rule bent: V7 and V8 are
#: untouched, and the CCR stays open because a route of nothing but identity changes is still
#: unplannable and a real film will hit one.
@pytest.fixture
def pipeline(tmp_path, uploads):
    return build_pipeline(
        workspace=tmp_path,
        uploads=uploads,
        vision=VariedVision(),
        policy=TenantPolicyEngine(PolicyPackSpec(pack_id="integration"), environ={}),
        storage=FakeStorage(),
    )


