"""`BytesVisionProvider` and `analyze_image` — S1's ruling on S2's CCR §4.

The point of these tests is the thing that made the CCR's own proposal wrong: adding a member
to a `runtime_checkable` Protocol breaks `isinstance` for every existing implementation, even
when the member carries a body. That is asserted here rather than described, because it is the
whole reason this is a separate protocol plus a free function.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import pytest

from pfs_contracts.fakes import FakeVisionProvider
from pfs_contracts.protocols import (
    BytesVisionProvider,
    VisionProvider,
    analyze_image,
)

SCHEMA: dict[str, Any] = {"type": "object"}

PNG_MAGIC = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
JPEG_MAGIC = b"\xff\xd8\xff\xe0" + b"\x00" * 16
WEBP_MAGIC = b"RIFF" + b"\x00\x00\x00\x00" + b"WEBP" + b"\x00" * 8


class PathOnly:
    """Shaped exactly like every provider that shipped in Wave 1."""

    id = "path-only"

    def __init__(self) -> None:
        self.seen: list[Path] = []

    def analyze(self, image: Path, schema: dict[str, Any]) -> dict[str, Any]:
        self.seen.append(image)
        return {"suffix": image.suffix, "size": image.stat().st_size}


class BytesOnly:
    id = "bytes-only"

    def __init__(self) -> None:
        self.seen: list[bytes] = []

    def analyze_bytes(self, data: bytes, schema: dict[str, Any]) -> dict[str, Any]:
        self.seen.append(data)
        return {"size": len(data)}


class Both:
    id = "both"

    def __init__(self) -> None:
        self.paths: list[Path] = []
        self.blobs: list[bytes] = []

    def analyze(self, image: Path, schema: dict[str, Any]) -> dict[str, Any]:
        self.paths.append(image)
        return {"via": "path"}

    def analyze_bytes(self, data: bytes, schema: dict[str, Any]) -> dict[str, Any]:
        self.blobs.append(data)
        return {"via": "bytes"}


def test_adding_a_protocol_member_is_not_additive_even_with_a_body() -> None:
    """The verified fact behind the ruling.

    If this ever passes, `analyze_bytes` could have gone straight onto `VisionProvider` and
    this whole separate-protocol design is unnecessary ceremony. It does not pass.
    """

    @runtime_checkable
    class Widened(Protocol):
        id: str

        def analyze(self, image: Path, schema: dict[str, Any]) -> dict[str, Any]: ...

        def analyze_bytes(self, data: bytes, schema: dict[str, Any]) -> dict[str, Any]:
            return self.analyze(Path("unused"), schema)

    assert isinstance(PathOnly(), VisionProvider)
    assert not isinstance(PathOnly(), Widened)


def test_wave_one_providers_still_satisfy_the_unchanged_protocol() -> None:
    """The regression the ruling exists to prevent, checked on the real fake."""
    assert isinstance(FakeVisionProvider(), VisionProvider)
    assert not isinstance(FakeVisionProvider(), BytesVisionProvider)


def test_bytes_reach_a_bytes_native_provider_without_touching_the_disk() -> None:
    provider = BytesOnly()
    assert analyze_image(provider, JPEG_MAGIC, SCHEMA) == {"size": len(JPEG_MAGIC)}
    assert provider.seen == [JPEG_MAGIC]


def test_bytes_reach_a_path_only_provider_through_a_temp_file() -> None:
    provider = PathOnly()
    result = analyze_image(provider, JPEG_MAGIC, SCHEMA)
    assert result == {"suffix": ".jpg", "size": len(JPEG_MAGIC)}
    # The fallback must not leave the scratch file behind; S2's hand-rolled version wrote one
    # scratch PNG per photo and this replaces it.
    assert provider.seen and not provider.seen[0].exists()


@pytest.mark.parametrize(
    ("data", "suffix"),
    [(PNG_MAGIC, ".png"), (JPEG_MAGIC, ".jpg"), (WEBP_MAGIC, ".webp"), (b"GIF89a", ".gif")],
)
def test_the_temp_file_suffix_is_sniffed_from_magic_bytes(data: bytes, suffix: str) -> None:
    """A caller holding bytes has no filename left to trust, and some VLM endpoints reject a
    declared-but-wrong content type rather than ignoring it."""
    assert analyze_image(PathOnly(), data, SCHEMA)["suffix"] == suffix


def test_a_path_reaches_a_bytes_only_provider_by_being_read(tmp_path: Path) -> None:
    image = tmp_path / "photo.jpg"
    image.write_bytes(JPEG_MAGIC)
    provider = BytesOnly()
    assert analyze_image(provider, image, SCHEMA) == {"size": len(JPEG_MAGIC)}


def test_a_provider_supporting_both_keeps_its_native_path_in_each_direction(
    tmp_path: Path,
) -> None:
    image = tmp_path / "photo.jpg"
    image.write_bytes(JPEG_MAGIC)
    provider = Both()

    assert analyze_image(provider, image, SCHEMA) == {"via": "path"}
    assert analyze_image(provider, JPEG_MAGIC, SCHEMA) == {"via": "bytes"}
    assert provider.paths == [image]
    assert provider.blobs == [JPEG_MAGIC]
