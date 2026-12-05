"""MiniMax H3: the adapter, its transport seam, and the two operational hardenings it needs."""

from .adapter import BASE_URL, INSUFFICIENT_BALANCE_CODE, MODEL_NAME, MiniMaxH3Adapter, data_uri
from .download import (
    DownloadPolicy,
    DownloadResult,
    download_resumable,
    fetch_via_model,
)
from .llm import DEFAULT_MAX_TOKENS, DEFAULT_MODEL, TEXT_URL, LLMError, MiniMaxLLM
from .stall import StallAction, StallDetector, StallPolicy, StallVerdict
from .transport import (
    HttpTransport,
    RecordedTask,
    RecordedTransport,
    TransportError,
)

__all__ = [
    "BASE_URL",
    "DEFAULT_MAX_TOKENS",
    "DEFAULT_MODEL",
    "INSUFFICIENT_BALANCE_CODE",
    "MODEL_NAME",
    "TEXT_URL",
    "DownloadPolicy",
    "DownloadResult",
    "HttpTransport",
    "LLMError",
    "MiniMaxH3Adapter",
    "MiniMaxLLM",
    "RecordedTask",
    "RecordedTransport",
    "StallAction",
    "StallDetector",
    "StallPolicy",
    "StallVerdict",
    "TransportError",
    "data_uri",
    "download_resumable",
    "fetch_via_model",
]
