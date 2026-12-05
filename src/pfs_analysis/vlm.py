"""VLM adapters behind `VisionProvider`, and the analyzer that drives them.

Three pieces, deliberately separate:

  * `LLMVisionProvider` — a `VisionProvider` implemented on top of a structured-completion
    `LLMProvider`, for vendors that expose vision only through their text endpoint. It is a
    real adapter, not a fake: it encodes the image, sends the schema, and returns whatever
    came back. Normalization happens one layer up so every provider is normalized the same.
  * `CachingVisionProvider` — a decorator. A VLM call is a paid action and a corpus gets
    re-analysed on every re-plan; 148 photos re-described because a user changed the target
    runtime is money spent on an answer we already had.
  * `PhotoAnalyzer` — the section's entry point. Calls a provider, normalizes, returns
    `PhotoAnalysis` in a deterministic order.

`PhotoAnalyzer` never inspects `analysis.tone` to decide anything; that is curation's job
(`curation.py`). The analyzer's contract is "describe the photo faithfully, including the
things a tenant's pack might exclude it for" — and the tone vocabulary in `ANALYSIS_INSTRUCTION`
stays exactly as sharp now that tone reports rather than decides, because a flag nobody can act
on is worth less than no flag at all.
"""

from __future__ import annotations

import base64
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pfs_contracts.protocols import LLMProvider, VisionProvider

from .schema import (
    ANALYSIS_JSON_SCHEMA,
    ANALYZER_VERSION,
    PhotoAnalysis,
    normalize_analysis,
)

_MIME_BY_SUFFIX = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
}

#: The instruction the LLM-backed adapter sends. The tone sentence is the load-bearing
#: part: an "assess the photo" prompt with no exclusion vocabulary comes back "neutral" for
#: a memorial ceremony, because nothing in the photo is technically wrong.
ANALYSIS_INSTRUCTION = (
    "Describe this photograph for a film-curation pipeline. Report only what is visibly "
    "there; never infer names, relationships or events you cannot see.\n"
    "Set faces_visible true only when at least one face is clearly and unambiguously "
    "visible.\n"
    "Classify the occasion's tone. Use somber, ceremonial or clinical for memorial and "
    "remembrance days, military or uniformed-unit visits, medical scenes, first-aid, CPR, "
    "hazmat or evacuation drills, awareness or fundraising events for an illness, and any "
    "commemorative ceremony — even when the people are smiling and the photo is "
    "well-composed. If you are unsure, report a low tone_confidence rather than choosing "
    "neutral.\n"
    "Also tag the occasion in topics, using the ids listed in the schema. Tag it even when "
    "the photo looks festive: an awareness walk and a unit visit both photograph like a "
    "party, and the tag is the only thing that separates them.\n"
    "Transcribe any text visible in the image verbatim into on_image_text."
)


def image_data_uri(image: Path) -> str:
    """`data:` URI for an image. Providers that accept inline images want this exact form."""
    mime = _MIME_BY_SUFFIX.get(image.suffix.lower(), "application/octet-stream")
    return f"data:{mime};base64,{base64.b64encode(image.read_bytes()).decode('ascii')}"


@dataclass
class LLMVisionProvider:
    """`VisionProvider` backed by an `LLMProvider` that accepts an inline image.

    `max_payload_mb` mirrors the capability of the same name: refusing locally costs
    nothing, while discovering the limit at the API costs a round trip and, on some
    vendors, a charge.
    """

    llm: LLMProvider
    id: str = "llm-vision"
    temperature: float = 0.0  # description is not a creative task; keep it reproducible
    max_payload_mb: int = 20

    def analyze(self, image: Path, schema: dict[str, Any]) -> dict[str, Any]:
        size_mb = image.stat().st_size / (1024 * 1024)
        if size_mb > self.max_payload_mb:
            raise ValueError(
                f"{image.name} is {size_mb:.1f}MB, over the {self.max_payload_mb}MB payload "
                "limit; normalize it in ingest before analysis"
            )
        prompt = f"{ANALYSIS_INSTRUCTION}\n\nimage: {image_data_uri(image)}"
        return self.llm.complete(prompt, schema, temperature=self.temperature)


@dataclass
class CachingVisionProvider:
    """Memoizes `analyze` per (image, schema). Generation is not the only paid action."""

    inner: VisionProvider
    id: str = ""
    calls: int = 0
    _cache: dict[tuple[str, int], dict[str, Any]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.id:
            self.id = f"cached:{self.inner.id}"

    def analyze(self, image: Path, schema: dict[str, Any]) -> dict[str, Any]:
        key = (str(image), _schema_key(schema))
        hit = self._cache.get(key)
        if hit is not None:
            return dict(hit)
        self.calls += 1
        result = self.inner.analyze(image, schema)
        self._cache[key] = dict(result)
        return dict(result)


def _schema_key(schema: dict[str, Any]) -> int:
    """Stable-enough identity for a schema dict: its sorted property names."""
    return hash(tuple(sorted(schema.get("properties", {}))))


@dataclass(frozen=True)
class PhotoAnalyzer:
    """Runs a `VisionProvider` over photos and returns normalized analyses."""

    vision: VisionProvider
    analyzer_version: str = ANALYZER_VERSION

    def analyze(self, image: Path, *, asset_id: str | None = None) -> PhotoAnalysis:
        """Analyse one photo.

        `asset_id` is CARRIED, not inferred, when the caller knows it — and the caller that
        knows it is the caller that has it. Falling back to the filename stem is a convenience
        for a caller analysing loose files, and it is only ever right when the file was named
        by whoever owns the id space. It is not: S2 stores an anchor as `{asset_id}_{ratio}.png`
        (`docs/03 §2`), so analysing asset `a_1c50`'s anchor by stem produced an analysis
        identified as `a_1c50_16x9` — and `CurationResult.allowed_ids` inherited that space, so
        joining curation's output back to its assets returned an empty list. Not an error: an
        empty film. Same family as the EXIF orientation bug, identity inferred rather than
        carried. Filed as `docs/ccr/pipeline-integration-findings.md` §1.
        """
        raw = self.vision.analyze(image, ANALYSIS_JSON_SCHEMA)
        return normalize_analysis(
            raw if isinstance(raw, dict) else {},
            asset_id=image.stem if asset_id is None else asset_id,
            analyzer_id=self.vision.id,
            analyzer_version=self.analyzer_version,
        )

    def analyze_corpus(
        self, images: Iterable[Path] | Mapping[str, Path]
    ) -> tuple[PhotoAnalysis, ...]:
        """Deterministic order by asset id, so downstream ties break the same way twice.

        Pass a `{asset_id: image}` mapping to carry the ids; a bare iterable keeps the
        filename-stem fallback, with the caveat on `analyze`.
        """
        if isinstance(images, Mapping):
            analyses = (
                self.analyze(image, asset_id=asset_id) for asset_id, image in images.items()
            )
        else:
            analyses = (self.analyze(p) for p in images)
        return tuple(sorted(analyses, key=lambda a: a.asset_id))
