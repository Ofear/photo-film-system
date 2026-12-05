"""FastAPI dependencies.

`security: [bearerAuth]` is declared globally in `openapi.yaml`, so authentication is a dependency
on every router rather than a decision per route — a route that forgets it would be an
unauthenticated hole, and there is no way to forget something you cannot opt out of.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Header, Request

from .container import Container
from .identity import Principal, bearer_token


def container(request: Request) -> Container:
    return request.app.state.container  # type: ignore[no-any-return]


def principal(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> Principal:
    """Resolve the bearer token to a principal, or raise 401.

    The principal carries its own `TenantScope`, which every repository call requires, so a route
    cannot widen its own access even by accident.
    """
    return container(request).tokens.principal(bearer_token(authorization))


Ctx = Annotated[Container, Depends(container)]
Caller = Annotated[Principal, Depends(principal)]
