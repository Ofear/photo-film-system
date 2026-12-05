"""Signed URLs.

The property that matters is that the expiry is *inside* the signed message. A "signed" URL whose
expiry a client can edit is decorative, and that is the easy version of this to write by accident.
"""

from __future__ import annotations

import pytest

from pfs_api.clock import FixedClock
from pfs_api.signing import (
    HmacUrlSigner,
    SignatureError,
    StorageUrlSigner,
    sign_optional,
)


@pytest.fixture
def signer(clock: FixedClock) -> HmacUrlSigner:
    return HmacUrlSigner(secret=b"s3cret", base_url="https://media.pfs.local/v1", clock=clock)


def test_a_fresh_url_verifies_back_to_its_key(signer: HmacUrlSigner) -> None:
    key = "ten_1/prj_1/renders/rnd_1/master.mp4"
    assert signer.verify(signer.sign(key)) == key


def test_a_url_expires(signer: HmacUrlSigner, clock: FixedClock) -> None:
    """Retention windows are real: originals go at 30 days, rejected generations at 14
    (`docs/03 §2`). A URL that outlives its object is a support ticket."""
    url = signer.sign("ten_1/qc/clip00/1/contact.jpg", ttl_seconds=60)
    clock.advance(61)
    with pytest.raises(SignatureError, match="expired"):
        signer.verify(url)


def test_extending_the_expiry_breaks_the_signature(signer: HmacUrlSigner) -> None:
    """The expiry is signed, so a client cannot grant itself more time."""
    url = signer.sign("ten_1/gen/clip00/1.mp4", ttl_seconds=60)
    tampered = url.replace("expires=", "expires=9") if "expires=" in url else url
    with pytest.raises(SignatureError):
        signer.verify(tampered)


def test_changing_the_key_breaks_the_signature(signer: HmacUrlSigner) -> None:
    """Storage is prefixed per tenant, so key substitution is the cross-tenant attack here."""
    url = signer.sign("ten_1/gen/clip00/1.mp4")
    with pytest.raises(SignatureError):
        signer.verify(url.replace("ten_1", "ten_2"))


def test_a_url_signed_with_another_secret_does_not_verify(clock: FixedClock) -> None:
    other = HmacUrlSigner(secret=b"different", base_url="https://media.pfs.local/v1", clock=clock)
    mine = HmacUrlSigner(secret=b"s3cret", base_url="https://media.pfs.local/v1", clock=clock)
    with pytest.raises(SignatureError):
        mine.verify(other.sign("ten_1/gen/clip00/1.mp4"))


def test_a_malformed_url_is_rejected_rather_than_crashing(signer: HmacUrlSigner) -> None:
    with pytest.raises(SignatureError, match="malformed"):
        signer.verify("https://media.pfs.local/v1/ten_1/gen/clip00/1.mp4")


def test_a_zero_ttl_is_refused(signer: HmacUrlSigner) -> None:
    with pytest.raises(ValueError, match="positive"):
        signer.sign("ten_1/x.png", ttl_seconds=0)


def test_keys_with_spaces_and_unicode_survive_a_round_trip(signer: HmacUrlSigner) -> None:
    """Real keys come from real filenames. The reference corpus is Hebrew-named."""
    key = "ten_1/prj_1/originals/ראש השנה 2026.jpg"
    assert signer.verify(signer.sign(key)) == key


def test_sign_optional_omits_an_absent_key(signer: HmacUrlSigner) -> None:
    """A clip that has not generated yet has no preview. That must be an absent field, never a URL
    that 404s."""
    assert sign_optional(signer, "") is None
    assert sign_optional(signer, "ten_1/x.png") is not None


def test_storage_signer_delegates_to_the_backend() -> None:
    """The production path is a backend that signs for itself; `FakeStorage` already does."""
    from pfs_contracts.fakes import FakeStorage

    storage = FakeStorage()
    storage.put("ten_1/renders/master.mp4", b"bytes")
    url = StorageUrlSigner(storage=storage).sign("ten_1/renders/master.mp4", ttl_seconds=30)
    assert url == "fake://signed/ten_1/renders/master.mp4?ttl=30"
