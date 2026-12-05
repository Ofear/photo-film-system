"""Ingest's own fakes: a Drive transport and a deterministic photo generator.

Fakes are deliverables, not scaffolding (`CLAUDE.md`). Any section that needs assets — the
web app's upload screen, the API's project fixtures — should build them from here rather than
inventing a second definition of "a photo that ingests cleanly".

`FakeDriveTransport` reproduces the failures a real Drive pull hits: paginated listings, a
folder full of non-images, a corrupted download, and a rejected token.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

from PIL import Image, ImageDraw

from .errors import DriveAuthError, DriveTransportError
from .normalize import encode_png
from .sources.drive import DriveAsset, DriveListing, OAuthToken


def synth_photo(
    size: tuple[int, int] = (1200, 900),
    *,
    seed: int = 0,
    faces: tuple[tuple[int, int, int, int], ...] = (),
    text_boxes: tuple[tuple[int, int, int, int], ...] = (),
) -> Image.Image:
    """A deterministic, photo-like image with marks where the faces and text are.

    The structure is deliberately **low-frequency**: a seeded 12x9 block field smoothed up to
    full size, which is how a real photograph's energy is distributed. An earlier version used
    4px stripes and hairlines and it broke every perceptual-hash property — at the hash's
    32x32 working size that pattern aliases, so a resize or a JPEG pass moved 20+ bits. Real
    fixture anchors move 0 bits under the same treatment (measured), and a fake that is harder
    than reality is as bad as one that is easier.
    """
    blocks = Image.new("RGB", (12, 9))
    rng = random.Random(seed)
    blocks.putdata(
        [
            (rng.randrange(30, 230), rng.randrange(30, 230), rng.randrange(30, 230))
            for _ in range(12 * 9)
        ]
    )
    image = blocks.resize(size, Image.Resampling.BICUBIC)
    draw = ImageDraw.Draw(image)
    for x, y, w, h in faces:
        draw.ellipse([x, y, x + w, y + h], fill=(250, 220, 190), outline=(20, 20, 20), width=4)
    for x, y, w, h in text_boxes:
        draw.rectangle([x, y, x + w, y + h], fill=(255, 255, 255))
        for i in range(x + 4, x + w - 4, 12):
            draw.rectangle([i, y + 4, i + 6, y + h - 4], fill=(10, 10, 10))
    return image


@dataclass
class FakeDriveTransport:
    """In-memory Drive. Deterministic: listing order is insertion order."""

    page_size: int = 2
    reject_token: bool = False
    corrupt: set[str] = field(default_factory=set)
    _order: list[str] = field(default_factory=list)
    _meta: dict[str, DriveAsset] = field(default_factory=dict)
    _blobs: dict[str, bytes] = field(default_factory=dict)
    downloads: list[str] = field(default_factory=list)

    def add(
        self,
        name: str,
        data: bytes,
        *,
        mime_type: str = "image/png",
        md5_checksum: str = "",
        size_bytes: int | None = None,
    ) -> DriveAsset:
        file_id = f"drv{len(self._order):04d}"
        meta = DriveAsset(
            file_id=file_id,
            name=name,
            mime_type=mime_type,
            size_bytes=len(data) if size_bytes is None else size_bytes,
            md5_checksum=md5_checksum,
        )
        self._order.append(file_id)
        self._meta[file_id] = meta
        self._blobs[file_id] = data
        return meta

    def add_image(self, name: str, image: Image.Image, **kwargs: object) -> DriveAsset:
        return self.add(name, encode_png(image), **kwargs)  # type: ignore[arg-type]

    def list_files(
        self, folder_id: str, token: OAuthToken, *, page_token: str | None = None
    ) -> DriveListing:
        self._check(token)
        start = int(page_token) if page_token else 0
        ids = self._order[start : start + self.page_size]
        nxt = start + self.page_size
        return DriveListing(
            files=tuple(self._meta[i] for i in ids),
            next_page_token=str(nxt) if nxt < len(self._order) else None,
        )

    def download(self, file_id: str, token: OAuthToken) -> bytes:
        self._check(token)
        if file_id not in self._blobs:
            raise DriveTransportError(f"unknown file {file_id}")
        self.downloads.append(file_id)
        if file_id in self.corrupt:
            return self._blobs[file_id] + b"corrupted-tail"
        return self._blobs[file_id]

    def _check(self, token: OAuthToken) -> None:
        if self.reject_token or not token.access_token:
            raise DriveAuthError("transport rejected the token (401)")
