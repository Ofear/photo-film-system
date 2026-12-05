"""HTTP errors as domain objects, and the one body shape they all use.

**Every error is `{"violations": [...]}`.** `openapi.yaml` types every error response it declares
as `components.responses.ValidationError`, and this module is what makes that true of the whole
surface rather than of the routes that happened to raise `ContractViolation`. Measured before the
change, on `create_app()`:

    GET /api/v1/projects, no header          401 {"detail": "missing bearer token"}
    GET .../prj_nope/storyboard              404 {"detail": "project 'prj_nope' not found"}
    POST /api/v1/projects, bad field type    422 {"detail": [{"type": "int_parsing", ...}]}
    OPTIONS /api/v1/projects                 405 {"detail": "Method Not Allowed"}

A client written to the contract looks for `violations`, finds nothing, and falls back to
whatever it can synthesise — so a real 401 showed a user *"getCuration failed: HTTP 401"* while
the server had said *"missing bearer token"*, the one sentence that explained it
(`docs/ccr/api-error-bodies-and-a-silently-dropped-join-choice.md` §1). One shape that is true
everywhere beats a second shape every client has to learn.

**The sentences are unchanged.** Only the envelope moved. The wording of the 401, the 404 and
especially the 409 ("Reject Gate B first (which costs nothing) and then edit") was better than
anything a generic handler would write, and it now arrives in `violations[].message` instead of
`detail`. `suggested_repair` is left empty on these four rather than invented: the routes that
have real repair advice already pass it, and a repair nobody measured is filler in a field a
client renders.

**402 is the one exception, and it is a declared one.** `components.responses.PaymentRequired`
is its own schema because the UI must be able to offer the exact top-up
(`reason`/`required_credits`/`available_credits`/`shortfall_credits`). A 402 without a number is
a dead end for the user, so `PaymentRequired` keeps its own payload.

Three handlers, because the errors arrive by three routes: this section's own `ApiError`,
pydantic's `RequestValidationError` (a body the framework rejected before a route ran), and
Starlette's `HTTPException` (a preflight, an unknown path, a method the router does not have).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


@dataclass
class ViolationPayload:
    """Mirrors `components.schemas.Violation`."""

    rule_id: str
    severity: str
    message: str
    suggested_repair: str = ""
    overridden: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "severity": self.severity,
            "message": self.message,
            "suggested_repair": self.suggested_repair,
            "overridden": self.overridden,
        }


def violations_body(violations: list[ViolationPayload]) -> dict[str, Any]:
    """The one error body. Every response in this section except 402 is built here."""
    return {"violations": [v.as_dict() for v in violations]}


#: `rule_id` for an `HTTPException` raised by the framework rather than by this section — a
#: preflight against a router with no OPTIONS, an unknown path, a method the route does not have.
#: Kept aligned with the `ApiError` subclasses so a client sees one vocabulary whether the 404 came
#: from `NotFound("project", ...)` or from a path that does not exist.
_RULE_BY_STATUS: dict[int, str] = {
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    422: "contract",
}


class ApiError(Exception):
    """Base for every error this section returns. `payload` is the response body verbatim.

    `rule_id` is what makes the shared envelope usable rather than merely uniform: a client
    branching on the failure needs a stable token, and the message is prose meant for a person.
    Subclasses name their own; the default is deliberately `internal`, because an `ApiError` that
    reached a client without a class of its own is a bug in this section, not a rule the user
    broke.
    """

    status_code: int = 500
    rule_id: str = "internal"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message

    @property
    def payload(self) -> dict[str, Any]:
        return violations_body(
            [ViolationPayload(rule_id=self.rule_id, severity="blocking", message=self.message)]
        )


class Unauthorized(ApiError):
    status_code = 401
    rule_id = "unauthorized"


class Forbidden(ApiError):
    """Cross-tenant or insufficient-role access. Distinct from 404 only for a *known* tenant."""

    status_code = 403
    rule_id = "forbidden"


class NotFound(ApiError):
    status_code = 404
    rule_id = "not_found"

    def __init__(self, kind: str, ident: str) -> None:
        super().__init__(f"{kind} {ident!r} not found")
        self.kind = kind
        self.ident = ident


class Conflict(ApiError):
    status_code = 409
    rule_id = "conflict"


class ContractViolation(ApiError):
    """422 — `components.responses.ValidationError`.

    Carries a list, because one request can break several rules and a client that has to make three
    round trips to learn three things is a client that gives up. `rule_id` comes per violation from
    the route, so the class attribute is only the fallback for a `ContractViolation` with none.
    """

    status_code = 422
    rule_id = "contract"

    def __init__(self, violations: list[ViolationPayload]) -> None:
        super().__init__("; ".join(v.message for v in violations) or "validation error")
        self.violations = violations

    @property
    def payload(self) -> dict[str, Any]:
        return violations_body(self.violations)

    @classmethod
    def single(
        cls, rule_id: str, message: str, *, severity: str = "blocking", repair: str = ""
    ) -> ContractViolation:
        return cls(
            [
                ViolationPayload(
                    rule_id=rule_id, severity=severity, message=message, suggested_repair=repair
                )
            ]
        )


class PaymentRequired(ApiError):
    """402 — no active subscription, or insufficient *available* balance.

    Raised from the credit service rather than assembled in a route, so no path can forget to
    surface the shortfall.
    """

    status_code = 402

    def __init__(
        self,
        reason: str,
        *,
        required_credits: int,
        available_credits: int,
    ) -> None:
        self.reason = reason
        self.required_credits = required_credits
        self.available_credits = available_credits
        self.shortfall_credits = max(0, required_credits - available_credits)
        ApiError.__init__(
            self,
            f"{reason}: need {required_credits}, have {available_credits}, "
            f"short {self.shortfall_credits}",
        )

    @property
    def payload(self) -> dict[str, Any]:
        return {
            "reason": self.reason,
            "required_credits": self.required_credits,
            "available_credits": self.available_credits,
            "shortfall_credits": self.shortfall_credits,
        }


NO_SUBSCRIPTION = "no_subscription"
INSUFFICIENT_CREDITS = "insufficient_credits"


def _validation_violations(exc: RequestValidationError) -> list[ViolationPayload]:
    """One violation per field pydantic rejected, keeping pydantic's own sentence.

    The location is rendered dotted and in full — `body.target_runtime_s` — because that is the
    only thing in a framework-level 422 that says *which* field, and it is what the client already
    renders. Only `loc` and `msg` are read: an entry's `input` and `ctx` can hold values that are
    not JSON-serialisable (a raw `ValueError`, a `bytes` body), which is a 500 dressed as a 422.
    """
    out: list[ViolationPayload] = []
    for error in exc.errors():
        where = ".".join(str(part) for part in error.get("loc", ()))
        message = str(error.get("msg", "invalid value"))
        out.append(
            ViolationPayload(
                rule_id="contract",
                severity="blocking",
                message=f"{where}: {message}" if where else message,
            )
        )
    return out or [
        ViolationPayload(rule_id="contract", severity="blocking", message="invalid request body")
    ]


def install_handlers(app: FastAPI) -> None:
    """Three handlers, one body shape. Installed by `create_app` for every app in the process."""

    @app.exception_handler(ApiError)
    def _handle(_: Request, exc: ApiError) -> JSONResponse:  # pragma: no cover - via routes
        return JSONResponse(status_code=exc.status_code, content=exc.payload)

    @app.exception_handler(RequestValidationError)
    def _handle_validation(  # pragma: no cover - via routes
        _: Request, exc: RequestValidationError
    ) -> JSONResponse:
        """A body pydantic rejected before any route ran.

        Two routes dodge this deliberately and still do — `JoinChoiceBody.device_id` and
        `ResolveEscalationRequest.decision` validate in the route so they can say *why* the value is
        wrong and what to send instead. This handler is the general case behind them, which is the
        thing that did not exist: every other off-contract field used to return pydantic's shape.
        """
        return JSONResponse(status_code=422, content=violations_body(_validation_violations(exc)))

    @app.exception_handler(StarletteHTTPException)
    def _handle_http(  # pragma: no cover - via routes
        _: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        """Errors the framework raises on its own: an unknown path, a method a router lacks, a
        preflight against a route with no OPTIONS.

        `headers` is carried through rather than dropped. A 405's `Allow` and a 401's
        `WWW-Authenticate` are the parts of those responses a client acts on, and Starlette's own
        handler passes them — a replacement that did not would trade one contract break for another.
        """
        status = exc.status_code
        return JSONResponse(
            status_code=status,
            content=violations_body(
                [
                    ViolationPayload(
                        rule_id=_RULE_BY_STATUS.get(status, f"http_{status}"),
                        severity="blocking",
                        message=exc.detail if isinstance(exc.detail, str) else str(exc.detail),
                    )
                ]
            ),
            headers=getattr(exc, "headers", None),
        )
