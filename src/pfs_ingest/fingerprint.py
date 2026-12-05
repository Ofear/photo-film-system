"""Identity: exact (sha256) and perceptual (DCT hash).

Both are needed. sha256 catches the same file uploaded twice — the storage layout is
content-addressed on it (`docs/03 §2`). It catches nothing else: the reference drop
contained the *same photo* re-exported at a different size and quality, which is
byte-different and visually identical. That is what the perceptual hash is for.

The hash is the standard 64-bit DCT construction: greyscale, 32x32, 2-D DCT-II, keep the
low-frequency 8x8 block, threshold against its median with the DC term excluded. Excluding
DC is what makes it survive a brightness shift; using the median rather than the mean is
what keeps a large flat region from flipping every bit at once.
"""

from __future__ import annotations

import hashlib
from functools import lru_cache

import numpy as np
from PIL import Image

#: Side of the greyscale image the DCT is taken over.
_DCT_SIZE = 32
#: Side of the retained low-frequency block. 8x8 = 64 bits.
_HASH_SIDE = 8


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@lru_cache(maxsize=4)
def _dct_matrix(n: int) -> np.ndarray:
    """Orthonormal DCT-II basis, so the transform is a single matrix product.

    Cached: it is the same matrix for every photo in a drop, and scipy is not a dependency.
    """
    k = np.arange(n).reshape(1, n)
    i = np.arange(n).reshape(n, 1)
    m = np.cos(np.pi * (2 * i + 1) * k / (2 * n))
    m *= np.sqrt(2.0 / n)
    m[:, 0] *= np.sqrt(0.5)
    return m.T  # rows are basis functions


def phash(image: Image.Image) -> int:
    """64-bit perceptual hash as an int."""
    small = image.convert("L").resize((_DCT_SIZE, _DCT_SIZE), Image.Resampling.LANCZOS)
    pixels = np.asarray(small, dtype=np.float64)
    basis = _dct_matrix(_DCT_SIZE)
    coeffs = basis @ pixels @ basis.T
    block = coeffs[:_HASH_SIDE, :_HASH_SIDE]
    # Exclude DC from the threshold: it carries overall brightness, not structure.
    without_dc = np.delete(block.flatten(), 0)
    median = float(np.median(without_dc))
    bits = (block.flatten() > median).astype(np.uint8)
    value = 0
    for bit in bits:
        value = (value << 1) | int(bit)
    return value


def phash_hex(image: Image.Image) -> str:
    """The same hash as a stable 16-character hex string, which is what the `asset` row
    stores."""
    return f"{phash(image):016x}"


def hamming(a: int | str, b: int | str) -> int:
    """Bit distance between two hashes, accepting either representation."""
    return bin(_as_int(a) ^ _as_int(b)).count("1")


def _as_int(value: int | str) -> int:
    return value if isinstance(value, int) else int(value, 16)
