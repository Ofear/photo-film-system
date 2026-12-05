"""Upload and Google Drive intake."""

from __future__ import annotations

import hashlib

import pytest

from pfs_ingest import (
    DriveAuthError,
    DriveTransportError,
    GoogleDriveSource,
    ImageTooLarge,
    NormalizeConfig,
    OAuthToken,
    StaticTokenProvider,
    UploadSource,
    normalize,
)
from pfs_ingest.fakes import FakeDriveTransport, synth_photo
from pfs_ingest.normalize import encode_png
from pfs_ingest.sources.drive import DRIVE_READONLY_SCOPE, DriveAsset

from .conftest import SMALL_CONFIG

NOW = 1_000_000.0


def clock() -> float:
    return NOW


def valid_token() -> OAuthToken:
    return OAuthToken(access_token="tok", expires_at_s=NOW + 3600)


def expired_token() -> OAuthToken:
    return OAuthToken(access_token="tok", expires_at_s=NOW - 1)


def drive(transport: FakeDriveTransport, tokens: StaticTokenProvider, **kwargs) -> GoogleDriveSource:
    return GoogleDriveSource(transport=transport, tokens=tokens, clock=clock, **kwargs)


# -- upload --------------------------------------------------------------- #


def test_upload_accepts_an_image_and_fingerprints_it() -> None:
    data = encode_png(synth_photo((192, 144)))
    raw = UploadSource().accept("photo.png", data)
    assert raw.sha256 == hashlib.sha256(data).hexdigest()
    assert raw.source == "upload"


def test_upload_rejects_a_non_image() -> None:
    from pfs_ingest import UnreadableImage

    with pytest.raises(UnreadableImage):
        UploadSource().accept("Sia - Unstoppable.mp3", b"ID3\x04not audio really")


def test_upload_rejects_an_oversized_file() -> None:
    source = UploadSource(config=NormalizeConfig(max_payload_bytes=128))
    with pytest.raises(ImageTooLarge):
        source.accept("huge.png", b"x" * 256)


def test_accept_many_skips_the_unusable_and_records_why() -> None:
    """The reference drop had an mp4 and an mp3 among the photos. A folder upload that aborts
    on the first one is useless."""
    source = UploadSource()
    items = [
        ("image1.png", encode_png(synth_photo((192, 144), seed=1))),
        ("MGM AV LOGO.mp4", b"\x00\x00\x00 ftypisom not an image"),
        ("image2.png", encode_png(synth_photo((192, 144), seed=2))),
    ]
    accepted = list(source.accept_many(items))
    assert [r.filename for r in accepted] == ["image1.png", "image2.png"]
    assert [name for name, _ in source.skipped] == ["MGM AV LOGO.mp4"]


# -- drive: auth ---------------------------------------------------------- #


def test_token_validity_uses_a_leeway() -> None:
    """A token that expires mid-pull is refreshed up front rather than failing at photo 90."""
    assert OAuthToken(access_token="t", expires_at_s=NOW + 3600).is_valid(NOW)
    assert not OAuthToken(access_token="t", expires_at_s=NOW + 30).is_valid(NOW)
    assert not OAuthToken(access_token="", expires_at_s=NOW + 3600).is_valid(NOW)


def test_token_repr_hides_the_credential() -> None:
    assert "secret" not in repr(OAuthToken(access_token="secret", expires_at_s=NOW))


def test_expired_token_is_refreshed_once() -> None:
    tokens = StaticTokenProvider(
        current=expired_token(), refresher=lambda _: valid_token()
    )
    source = drive(FakeDriveTransport(), tokens)
    assert source.access_token().access_token == "tok"
    assert tokens.refreshes == 1


def test_expired_token_without_a_refresher_is_an_error() -> None:
    """A pull that quietly returns nothing looks exactly like an empty folder."""
    source = drive(FakeDriveTransport(), StaticTokenProvider(current=expired_token()))
    with pytest.raises(DriveAuthError):
        source.access_token()


def test_a_refresh_that_returns_another_expired_token_is_an_error() -> None:
    tokens = StaticTokenProvider(current=expired_token(), refresher=lambda t: t)
    with pytest.raises(DriveAuthError):
        drive(FakeDriveTransport(), tokens).access_token()


def test_a_token_missing_the_readonly_scope_is_refused() -> None:
    tokens = StaticTokenProvider(
        current=OAuthToken(access_token="t", expires_at_s=NOW + 3600, scopes=("openid",))
    )
    with pytest.raises(DriveAuthError, match=DRIVE_READONLY_SCOPE):
        drive(FakeDriveTransport(), tokens).access_token()


def test_a_transport_rejection_surfaces_as_an_auth_error() -> None:
    transport = FakeDriveTransport(reject_token=True)
    with pytest.raises(DriveAuthError):
        drive(transport, StaticTokenProvider(current=valid_token())).list_all("folder")


# -- drive: pull ---------------------------------------------------------- #


def test_pull_follows_pagination() -> None:
    transport = FakeDriveTransport(page_size=2)
    for i in range(5):
        transport.add_image(f"image{i}.png", synth_photo((192, 144), seed=i))
    source = drive(transport, StaticTokenProvider(current=valid_token()))
    assert len(source.list_all("folder")) == 5
    assert [r.filename for r in source.pull("folder")] == [f"image{i}.png" for i in range(5)]


def test_pull_stops_rather_than_looping_forever() -> None:
    transport = FakeDriveTransport(page_size=1)
    for i in range(4):
        transport.add_image(f"image{i}.png", synth_photo((300, 300), seed=i))
    source = drive(transport, StaticTokenProvider(current=valid_token()), max_pages=2)
    with pytest.raises(DriveTransportError, match="pages"):
        source.list_all("folder")


def test_pull_skips_non_images_by_mime() -> None:
    transport = FakeDriveTransport(page_size=10)
    transport.add_image("image1.png", synth_photo((192, 144), seed=1))
    transport.add("Sia - Unstoppable.mp3", b"ID3", mime_type="audio/mpeg")
    transport.add("MGM AV LOGO.mp4", b"ftyp", mime_type="video/mp4")
    source = drive(transport, StaticTokenProvider(current=valid_token()))
    pulled = list(source.pull("folder"))
    assert [r.filename for r in pulled] == ["image1.png"]
    assert [name for name, _ in source.skipped] == ["Sia - Unstoppable.mp3", "MGM AV LOGO.mp4"]
    assert transport.downloads == ["drv0000"], "a rejected mime must not be downloaded"


def test_pull_records_the_drive_file_id_as_the_source() -> None:
    transport = FakeDriveTransport(page_size=10)
    meta = transport.add_image("image1.png", synth_photo((192, 144), seed=1))
    (raw,) = drive(transport, StaticTokenProvider(current=valid_token())).pull("folder")
    assert raw.source == f"drive:{meta.file_id}"
    assert normalize(raw, config=SMALL_CONFIG).asset.source == raw.source


def test_a_declared_oversize_file_is_not_downloaded() -> None:
    transport = FakeDriveTransport(page_size=10)
    transport.add_image(
        "huge.png", synth_photo((150, 150)), size_bytes=500 * 1024 * 1024
    )
    source = drive(transport, StaticTokenProvider(current=valid_token()))
    assert list(source.pull("folder")) == []
    assert transport.downloads == []
    assert "exceeds cap" in source.skipped[0][1]


def test_an_oversize_download_is_caught_after_the_fact() -> None:
    """Drive's declared size can be wrong or absent; the bytes are checked too."""
    transport = FakeDriveTransport(page_size=10)
    transport.add_image("photo.png", synth_photo((640, 480)), size_bytes=0)
    source = drive(
        transport,
        StaticTokenProvider(current=valid_token()),
        config=NormalizeConfig(max_payload_bytes=256),
    )
    assert list(source.pull("folder")) == []
    assert "after download" in source.skipped[0][1]


def test_a_corrupted_download_is_caught_by_the_checksum() -> None:
    transport = FakeDriveTransport(page_size=10)
    data = encode_png(synth_photo((192, 144), seed=2))
    meta = transport.add(
        "photo.png", data, md5_checksum=hashlib.md5(data, usedforsecurity=False).hexdigest()
    )
    transport.corrupt.add(meta.file_id)
    source = drive(transport, StaticTokenProvider(current=valid_token()))
    assert list(source.pull("folder")) == []
    assert "md5" in source.skipped[0][1]


def test_a_matching_checksum_passes() -> None:
    transport = FakeDriveTransport(page_size=10)
    data = encode_png(synth_photo((192, 144), seed=3))
    transport.add(
        "photo.png", data, md5_checksum=hashlib.md5(data, usedforsecurity=False).hexdigest()
    )
    source = drive(transport, StaticTokenProvider(current=valid_token()))
    assert len(list(source.pull("folder"))) == 1


def test_fetch_raises_for_an_unknown_file() -> None:
    source = drive(FakeDriveTransport(), StaticTokenProvider(current=valid_token()))
    with pytest.raises(DriveTransportError):
        source.fetch(DriveAsset(file_id="nope", name="x.png", mime_type="image/png"))
