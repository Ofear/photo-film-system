"""`MiniMaxLLM` — the first real `LLMProvider` in the repo.

Until this file the protocol had exactly one implementation, `FakeLLMProvider`, which returns
`{"shot": "fake-shot"}`. That was fine while nothing needed a language model. `H3ScriptCompiler`
does: a written scene has to be turned into a shot description, and there is no table of enums
that can do it.

    POST https://api.minimax.io/v1/text/chatcompletion_v2
    {"model": "MiniMax-M2", "messages": [...], "response_format": {"type": "json_schema", ...}}

**Same key as the video endpoint.** Verified against the live API: the `Authorization: Bearer`
token that submits a generation also answers here, so a scripted film needs one credential, not
two.

**Reasoning models can answer with an empty `content`.** Measured on the first live call: a
20-token cap was spent entirely on `reasoning_content` and `content` came back `""`. So
`max_tokens` is generous by default and an empty answer is an error rather than an empty dict —
an empty dict would compile to a prompt with no shot in it, and `prose.self_check` has no reason
to object to that.

Same transport seam as the video adapter, for the same reason: this section is testable without
a key because `HttpTransport` can be recorded.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from ..secrets import Secret
from .transport import DEFAULT_TIMEOUT_S, HttpTransport, TransportError

TEXT_URL = "https://api.minimax.io/v1/text/chatcompletion_v2"
DEFAULT_MODEL = "MiniMax-M2"

#: Reasoning tokens are billed and counted against `max_tokens`, and they are spent BEFORE the
#: answer. A tight cap therefore returns an empty answer rather than a truncated one.
DEFAULT_MAX_TOKENS = 4000

_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)


class LLMError(RuntimeError):
    """The model did not return a usable object. Never a partial answer passed on quietly:
    the caller compiles a paid prompt out of this."""


@dataclass
class MiniMaxLLM:
    """`LLMProvider` over MiniMax's text endpoint.

    `api_key` is a `Secret`, so it cannot be printed by a stray `repr` of the pipeline — the
    same protection the video adapter's key has.
    """

    transport: HttpTransport
    api_key: Secret
    id: str = "minimax-text"
    model: str = DEFAULT_MODEL
    max_tokens: int = DEFAULT_MAX_TOKENS
    timeout_s: float = 120.0
    calls: list[str] = field(default_factory=list)

    def complete(
        self, prompt: str, schema: dict[str, Any], *, temperature: float = 0.2
    ) -> dict[str, Any]:
        self.calls.append(prompt)
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You answer with a single JSON object and nothing else. No prose "
                        "outside the object, no code fence, no explanation."
                    ),
                },
                {"role": "user", "content": f"{prompt}\n\nAnswer with JSON matching this "
                                            f"schema:\n{json.dumps(schema)}"},
            ],
            "max_tokens": self.max_tokens,
            "temperature": temperature,
        }
        try:
            response = self.transport.post_json(
                TEXT_URL,
                body,
                {
                    "Authorization": f"Bearer {self.api_key.reveal()}",
                    "Content-Type": "application/json",
                },
                timeout_s=self.timeout_s or DEFAULT_TIMEOUT_S,
            )
        except TransportError as exc:
            raise LLMError(f"{self.model} call failed: {exc}") from exc

        # MiniMax reports application errors inside a 200. Checked before the happy path,
        # because `choices` is present and useless in that case.
        status = (response.get("base_resp") or {}).get("status_code")
        if status:
            raise LLMError(
                f"{self.model} refused the request: "
                f"{status} {(response.get('base_resp') or {}).get('status_msg', '')}"
            )
        choices = response.get("choices") or []
        if not choices:
            raise LLMError(f"{self.model} returned no choices")
        text = ((choices[0].get("message") or {}).get("content") or "").strip()
        if not text:
            finish = choices[0].get("finish_reason")
            raise LLMError(
                f"{self.model} returned an empty answer (finish_reason={finish!r}). A reasoning "
                f"model spends max_tokens on its own reasoning first, so raise max_tokens "
                f"(currently {self.max_tokens})"
            )
        return _as_object(text, self.model)


def _as_object(text: str, model: str) -> dict[str, Any]:
    """Parse the answer, tolerating a code fence and surrounding chatter.

    Tolerant on the way IN and strict about the RESULT. A model told not to use a fence
    sometimes uses one anyway, and that is not worth failing a paid run over; a model that
    returns a list or a number instead of an object IS worth failing over, because the caller
    reads named fields off it.
    """
    fenced = _FENCE.search(text)
    if fenced:
        text = fenced.group(1).strip()
    else:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            text = text[start : end + 1]
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise LLMError(f"{model} did not return JSON: {text[:200]!r}") from exc
    if not isinstance(parsed, dict):
        raise LLMError(f"{model} returned {type(parsed).__name__}, not an object")
    return parsed


__all__ = ["DEFAULT_MAX_TOKENS", "DEFAULT_MODEL", "TEXT_URL", "LLMError", "MiniMaxLLM"]
