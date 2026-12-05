"""Ingest failures. Every one is a real intake failure from the reference project."""

from __future__ import annotations


class IngestError(Exception):
    """Base for every ingest failure."""


class UnreadableImage(IngestError):
    """The bytes are not an image we can decode, or the decoder refused them."""


class ImageTooLarge(IngestError):
    """Payload exceeds the configured cap. Checked before decode: a decode bomb is a
    denial-of-service, not a bad photo."""


class ImageTooSmall(IngestError):
    """Below the model's `min_image_px`. Upscaling from 500px was fine for a moving
    arrival (image83, 5.1x) but there is a floor below which nothing helps."""


class CropImpossible(IngestError):
    """The source cannot yield the requested ratio at all (degenerate dimensions)."""


class AnchorVerificationFailed(IngestError):
    """The FINAL anchor did not survive verification.

    Raised only by the strict entry points; the reporting API returns an
    `AnchorVerification` instead so a whole batch can be surveyed before anything aborts.
    """


class DriveAuthError(IngestError):
    """OAuth token missing, expired, or refused by the transport."""


class DriveTransportError(IngestError):
    """The Drive transport failed for a non-auth reason."""
