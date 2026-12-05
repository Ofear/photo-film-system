"""Storage keys. The layout is fixed by `docs/03-DATA-MODEL.md §2` — retention policy is
attached to these prefixes, so an invented key silently opts out of lifecycle rules.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class KeySpace:
    """Key builder for one project. `{tenant}/{project}/...` per `docs/03 §2`."""

    tenant: str
    project: str

    @property
    def prefix(self) -> str:
        return f"{self.tenant}/{self.project}"

    def original(self, sha256: str, ext: str) -> str:
        """Content-addressed, so the same photo uploaded to two projects stores once."""
        return f"{self.prefix}/originals/{sha256}.{ext.lstrip('.').lower()}"

    def normalized(self, asset_id: str) -> str:
        return f"{self.prefix}/normalized/{asset_id}.png"

    def anchor(self, asset_id: str, ratio: str) -> str:
        return f"{self.prefix}/anchors/{asset_id}_{ratio}.png"
