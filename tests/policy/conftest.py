"""Shared builders for the policy tests."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime

import pytest

from pfs_contracts.domain.enums import (
    BrightnessClass,
    ClipRole,
    DeviceFamily,
    EntryMode,
    OccluderKind,
)
from pfs_contracts.domain.spec import Occluder, PersonAction, TransitionSpec
from pfs_contracts.domain.values import PersonFacts, PhotoFacts
from pfs_policy import PhotoObservation, PolicyPackSpec, TenantPolicyEngine, load_pack

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


@pytest.fixture
def pack() -> PolicyPackSpec:
    return load_pack("dairyco-brand")


@pytest.fixture
def civic_pack() -> PolicyPackSpec:
    return load_pack("civic-remembrance")


@pytest.fixture
def engine(pack: PolicyPackSpec) -> TenantPolicyEngine:
    return TenantPolicyEngine(pack, environ={})


def make_spec(**overrides: object) -> TransitionSpec:
    """A policy-clean spec, matching the shape of an accepted reference clip."""
    base: dict[str, object] = {
        "from_photo": "image34",
        "to_photo": "image37",
        "role": ClipRole.BODY,
        "duration_s": 5,
        "device_family": DeviceFamily.OBJECT_OCCLUSION,
        "occluder": Occluder(
            kind=OccluderKind.CLOTH,
            source_object="white visitor coat",
            entry=EntryMode.FROM_FRAME_EDGE,
            brightness_class=BrightnessClass.BRIGHT,
        ),
        "people_actions": [
            PersonAction(who="man in grey basketball t-shirt", action="laughing and raising his cup")
        ],
        "soundscape": "room tone, cups clinking",
    }
    base.update(overrides)
    return TransitionSpec(**base)  # type: ignore[arg-type]


def photos_with_faces() -> Mapping[str, PhotoFacts]:
    visible = (PersonFacts(descriptor="man in grey basketball t-shirt", faces_visible=True),)
    return {
        "image34": PhotoFacts(photo_id="image34", setting="production_hall", people=visible),
        "image37": PhotoFacts(photo_id="image37", setting="production_hall", people=visible),
    }


def photos_without_faces() -> Mapping[str, PhotoFacts]:
    hidden = (PersonFacts(descriptor="figure seen from behind", faces_visible=False),)
    return {
        "image34": PhotoFacts(photo_id="image34", setting="production_hall", people=hidden),
        "image37": PhotoFacts(photo_id="image37", setting="production_hall", people=hidden),
    }


def observation(**overrides: object) -> PhotoObservation:
    """A party photo the reference project actually used."""
    base: dict[str, object] = {
        "photo_id": "image78",
        "caption": "colleagues around a table raising cups, laughing",
        "tone": "celebratory",
        "objects": ("table", "cups", "yogurt cups"),
        "setting": "restaurant",
        "faces_visible": True,
    }
    base.update(overrides)
    return PhotoObservation(**base)  # type: ignore[arg-type]
