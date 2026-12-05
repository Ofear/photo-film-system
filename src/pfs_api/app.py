"""The FastAPI application.

`openapi.yaml` declares `servers: [{url: /api/v1}]`, so every path is mounted under that prefix and
the paths themselves match the contract character for character.

Routes are defined with `def`, not `async def`, except where a route must read the request body in
two shapes. Sync routes run in a threadpool, which means the parallel-request oversell test
exercises genuine concurrency against the credit service rather than a cooperatively-scheduled
imitation of it.

Cross-origin access is off unless `container.cors_allow_origins` names an origin, so the default
app is unchanged by that addition — see `cors.py` for why default-closed is the right posture and
why `"*"` is refused.
"""

from __future__ import annotations

from fastapi import FastAPI

from .container import Container
from .cors import install_cors
from .errors import install_handlers
from .routers import credits, gates, jobs, projects

API_PREFIX = "/api/v1"


def create_app(container: Container | None = None) -> FastAPI:
    app = FastAPI(
        title="PFS API",
        version="1.0.0",
        description=(
            "Photo-Film System. Generation is a paid action: no job starts without an active "
            "subscription and sufficient available balance, and free access ends exactly at "
            "Gate B."
        ),
    )
    resolved = container or Container()
    app.state.container = resolved
    install_handlers(app)
    # Before the routers, so a preflight is answered by the middleware rather than falling through
    # to a router that has no OPTIONS and returning the 405 this fixes.
    install_cors(app, resolved.cors_allow_origins)
    for router in (projects.router, gates.router, jobs.router, credits.router):
        app.include_router(router, prefix=API_PREFIX)
    return app
