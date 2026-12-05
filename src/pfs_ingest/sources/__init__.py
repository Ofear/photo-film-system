"""Where photos come from: direct upload and a Google Drive pull.

Both produce the same `RawAsset`, so nothing downstream of intake knows or cares which one
ran. The reference project's intake was a folder drop unzipped out of a `.pptx`; Drive is the
first requested addition and is modelled as a transport protocol precisely so no live OAuth
is needed to build or test the pull.
"""

from .drive import (
    DriveAsset,
    DriveListing,
    DriveTransport,
    GoogleDriveSource,
    OAuthToken,
    StaticTokenProvider,
    TokenProvider,
)
from .upload import UploadSource

__all__ = [
    "DriveAsset",
    "DriveListing",
    "DriveTransport",
    "GoogleDriveSource",
    "OAuthToken",
    "StaticTokenProvider",
    "TokenProvider",
    "UploadSource",
]
