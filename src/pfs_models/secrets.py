"""A credential that cannot be printed by accident.

`MiniMaxH3Adapter.api_key` was a plain `str` on a dataclass, so it appeared in the generated
`__repr__`. Every traceback frame, log line, debugger view, `print(adapter)` and error report
that rendered the adapter object printed the live key in cleartext — and this adapter is held
by the generation worker, which is precisely the code most likely to raise and be logged.
Found by S1 in review.

`field(repr=False)` alone would fix the dataclass `__repr__` and nothing else. The wrapper is
the stronger form: the value is unreachable except through an explicitly named `reveal()`, so
`f"{key}"`, `str(key)`, `repr(key)`, `json.dumps` and `%s` all produce the redacted form.
Retrieving the real thing has to be a deliberate act that reads as one at the call site.
"""

from __future__ import annotations

from typing import Any

REDACTED = "***redacted***"


class Secret:
    """An opaque credential. Renders redacted everywhere; `reveal()` is the only way out."""

    __slots__ = ("_value", "label")

    def __init__(self, value: str | Secret, *, label: str = "api_key") -> None:
        self._value = value.reveal() if isinstance(value, Secret) else value
        self.label = label

    def reveal(self) -> str:
        """Return the real credential. The only call that may appear next to a network call."""
        return self._value

    @property
    def is_present(self) -> bool:
        return bool(self._value)

    # -- everything that could print it ----------------------------------- #

    def __repr__(self) -> str:
        return f"Secret({self.label}={REDACTED})"

    __str__ = __repr__

    def __format__(self, spec: str) -> str:
        return repr(self)

    def __eq__(self, other: Any) -> bool:
        if isinstance(other, Secret):
            return self._value == other._value
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self._value)

    def __bool__(self) -> bool:
        return bool(self._value)


def redact_url(url: str) -> str:
    """Drop a URL's query string before it reaches a log line or an exception message.

    Found in the same sweep as the `api_key` repr: the provider's output URL is a signed CDN
    link, so its query string carries a bearer-equivalent token. Every download error message
    interpolated the full URL, which put that token in any log that captured the failure — and
    a download failure is exactly the error most likely to be captured and pasted around.
    """
    head, _, _ = url.partition("?")
    return head + ("?" + REDACTED if _ else "")


__all__ = ["REDACTED", "Secret", "redact_url"]
