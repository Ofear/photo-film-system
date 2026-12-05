"""Direct upload intake.

Accepting a file means two decisions before anything is stored: is it small enough to touch,
and is it actually an image? Both are made here so no other stage has to trust a filename.
Non-images are *skipped with a reason*, not raised on — the reference drop contained an mp4
and an mp3 next to the photos, and a folder upload that aborts on the first one is useless.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from ..errors import ImageTooLarge, IngestError
from ..fingerprint import sha256_hex
from ..models import RawAsset
from ..normalize import NormalizeConfig, decode


@dataclass
class UploadSource:
    """Turns (filename, bytes) pairs into `RawAsset`s, recording what it refused."""

    config: NormalizeConfig = field(default_factory=NormalizeConfig)
    skipped: list[tuple[str, str]] = field(default_factory=list)

    def accept(self, filename: str, data: bytes) -> RawAsset:
        """Validate and fingerprint one upload. Raises on anything unusable."""
        if len(data) > self.config.max_payload_bytes:
            raise ImageTooLarge(
                f"{filename}: {len(data)} bytes exceeds cap {self.config.max_payload_bytes}"
            )
        with decode(data, config=self.config):
            pass  # decode only to prove it is an image; normalization re-decodes properly
        return RawAsset(filename=filename, sha256=sha256_hex(data), data=data, source="upload")

    def accept_many(self, items: Iterable[tuple[str, bytes]]) -> Iterator[RawAsset]:
        """Accept a whole folder drop, skipping what it cannot use and recording why."""
        for filename, data in items:
            try:
                yield self.accept(filename, data)
            except IngestError as exc:
                self.skipped.append((filename, str(exc)))
