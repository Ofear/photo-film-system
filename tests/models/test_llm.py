"""`MiniMaxLLM`: the first real `LLMProvider` in the repo.

Tested against a stub transport rather than the live endpoint, for the same reason
`MiniMaxH3Adapter` is: this section has no API key in CI, and a seam that only works with one
is a seam that is never tested.

Every behaviour pinned here is a real answer shape the live endpoint returned or can return.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import pytest

from pfs_models.minimax.llm import DEFAULT_MODEL, TEXT_URL, LLMError, MiniMaxLLM
from pfs_models.minimax.transport import TransportError
from pfs_models.secrets import Secret

SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["shot"],
    "properties": {"shot": {"type": "string"}},
}


def envelope(content: str, *, finish: str = "stop", status: int = 0) -> dict[str, Any]:
    """The live response shape, copied from a real 200."""
    return {
        "choices": [{"finish_reason": finish, "message": {"role": "assistant", "content": content}}],
        "model": DEFAULT_MODEL,
        "base_resp": {"status_code": status, "status_msg": "" if not status else "boom"},
    }


@dataclass
class StubTransport:
    response: dict[str, Any] | None = None
    error: Exception | None = None
    posts: list[tuple[str, dict[str, Any], dict[str, str]]] = field(default_factory=list)

    def post_json(
        self, url: str, body: dict[str, Any], headers: dict[str, str], *, timeout_s: float
    ) -> dict[str, Any]:
        self.posts.append((url, body, headers))
        if self.error is not None:
            raise self.error
        assert self.response is not None
        return self.response


def llm(transport: StubTransport, **kw: Any) -> MiniMaxLLM:
    return MiniMaxLLM(transport=transport, api_key=Secret("test-key"), **kw)


def test_a_plain_json_answer_is_returned_as_an_object() -> None:
    t = StubTransport(envelope('{"shot": "a woman at a desk"}'))
    assert llm(t).complete("write a shot", SCHEMA) == {"shot": "a woman at a desk"}
    url, body, headers = t.posts[0]
    assert url == TEXT_URL
    assert headers["Authorization"] == "Bearer test-key"
    assert json.dumps(SCHEMA) in body["messages"][-1]["content"]


def test_a_fenced_answer_is_accepted() -> None:
    """A model told not to use a code fence sometimes uses one anyway. Tolerant on the way in;
    that is not worth failing a paid run over."""
    t = StubTransport(envelope('```json\n{"shot": "a corridor"}\n```'))
    assert llm(t).complete("x", SCHEMA) == {"shot": "a corridor"}


def test_surrounding_chatter_is_trimmed() -> None:
    t = StubTransport(envelope('Sure! Here it is:\n{"shot": "a desk"}\nHope that helps.'))
    assert llm(t).complete("x", SCHEMA) == {"shot": "a desk"}


def test_an_empty_answer_names_the_real_cause() -> None:
    """Measured on the first live call: a 20-token cap was spent entirely on
    `reasoning_content` and `content` came back "". An empty dict would compile to a prompt with
    no shot in it, and `prose.self_check` has no reason to object to that."""
    t = StubTransport(envelope("", finish="length"))
    with pytest.raises(LLMError, match="empty answer"):
        llm(t, max_tokens=20).complete("x", SCHEMA)


def test_an_application_error_inside_a_200_is_caught() -> None:
    """MiniMax reports refusals in `base_resp` with an HTTP 200, so the happy path has to be
    checked second — `choices` is present and useless in that case."""
    t = StubTransport({"choices": [], "base_resp": {"status_code": 1026, "status_msg": "sensitive"}})
    with pytest.raises(LLMError, match="1026"):
        llm(t).complete("x", SCHEMA)


def test_no_choices_is_an_error_not_an_empty_object() -> None:
    t = StubTransport({"choices": [], "base_resp": {"status_code": 0}})
    with pytest.raises(LLMError, match="no choices"):
        llm(t).complete("x", SCHEMA)


def test_a_non_object_answer_is_refused() -> None:
    """Strict about the RESULT even though it is tolerant about the wrapping. The caller reads
    named fields off this."""
    t = StubTransport(envelope('["a", "b"]'))
    with pytest.raises(LLMError, match="not an object"):
        llm(t).complete("x", SCHEMA)


def test_unparseable_text_is_refused() -> None:
    t = StubTransport(envelope("I would rather describe it in words."))
    with pytest.raises(LLMError, match="did not return JSON"):
        llm(t).complete("x", SCHEMA)


def test_a_transport_failure_becomes_an_llm_error() -> None:
    t = StubTransport(error=TransportError("connection reset", status=502))
    with pytest.raises(LLMError, match="call failed"):
        llm(t).complete("x", SCHEMA)


def test_the_key_never_appears_in_a_repr() -> None:
    """Same protection the video adapter's key has. A stray `repr` of the pipeline must not
    print a credential into a log."""
    provider = MiniMaxLLM(transport=StubTransport(), api_key=Secret("sk-super-secret"))
    assert "sk-super-secret" not in repr(provider)
