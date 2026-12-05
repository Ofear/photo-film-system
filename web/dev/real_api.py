"""Serve the real `src/pfs_api/` over HTTP, for the web app to talk to.

There was no way to run S9 as a server before this file: `create_app()` exists, but nothing called
it outside `TestClient`, and a fresh `Container` has an **empty `TokenStore`**, so every request to
a freshly-served app is a 401 with no way to obtain a token — the contract has no login operation.
So a launcher has to provision one, and that is most of what this script is.

It is a **development** launcher and lives under `web/` on purpose: it belongs to the web app's
run story, not to S9. It imports `pfs_api` read-only and changes nothing in it.

    .venv/bin/python web/dev/real_api.py --port 8099
    .venv/bin/python web/dev/real_api.py --port 8099 --demo --subscribe --credits 2000

What `--demo` does, and why it is separate: S9 is a *projection* layer. It stores no curation and no
storyboard of its own — other sections write those read models into its repositories (`docs/08 §3`).
Uploading photos to a real, unwired API therefore leaves `GET /curation` a 404 for ever, because the
default `IngestSink` is `RecordingIngestSink`, a fake that records the filenames and returns. With
`--demo` this script writes one curation and one storyboard directly into the repositories, exactly
as `tests/api/conftest.py::Seeder` does, so the Gate A / Gate B / storyboard-edit screens have
something real to read. Those two records are the only fabricated data; every response the browser
sees is computed by S9 itself.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))

from pfs_api import create_app  # noqa: E402
from pfs_api.clock import SystemClock  # noqa: E402
from pfs_api.container import Container  # noqa: E402
from pfs_api.identity import Role  # noqa: E402
from pfs_api.records import (  # noqa: E402
    AssetRecord,
    ClipPlanRecord,
    CurationRecord,
    DeviceOptionRecord,
    OccluderView,
    ProjectRecord,
    ProjectStatus,
    SegmentRecord,
    StoryboardRecord,
)
from pfs_contracts.domain import PolicyFlag, Severity, Tone  # noqa: E402

#: Same catalogue shape S4 will supply. The banned row is kept because a banned device is still
#: selectable and carries the loudest warning (AC-M2-18) — dropping it would hide the case.
DEVICES = [
    DeviceOptionRecord(
        device_id="cloth_billow",
        family="object_occlusion",
        occluder_kind="cloth",
        identity_safe=True,
        requires=["fabric"],
        warning="needs fabric the two photos actually contain",
        freeze_risk="low",
    ),
    DeviceOptionRecord(
        device_id="walk_through",
        family="continuous_travel",
        occluder_kind="architectural_edge",
        identity_safe=True,
        requires=["two_interior_locations"],
        warning="two OUTDOOR locations cannot be joined by walking through a door",
        freeze_risk="low",
    ),
    DeviceOptionRecord(
        device_id="whip_pan",
        family="camera_motion",
        occluder_kind="motion_blur",
        requires=["motivating_gesture"],
        warning="needs a visible person to motivate the look - an eyeline, never speech",
    ),
    DeviceOptionRecord(
        device_id="confetti_particles",
        family="particle",
        occluder_kind="particle",
        banned=True,
        dissolve_risk="high",
        warning=(
            "THIS PRODUCES THE POWERPOINT DISSOLVE. Particles leave gaps, so both scenes stay "
            "visible through the transition. Selectable, and it is your call."
        ),
    ),
]


def seed_demo(container: Container, tenant_id: str, user_id: str, *, clips: int = 6) -> str:
    """Write one project that has already been through ingest, analysis and planning."""
    now = container.clock.now()
    project = container.projects.put(
        ProjectRecord(
            id=container.ids.next("prj"),
            tenant_id=tenant_id,
            name="Rosh Hashanah 2026 (demo)",
            policy_pack_id="default",
            target_runtime_s=165,
            # `awaiting_gate_a`, not `planning`: Gate A is mandatory (CLAUDE.md rule 8) and
            # `POST /jobs` refuses without an approval record for it, so a demo seeded past that
            # gate would let a person approve Gate B and then hit a 422 with no way back.
            status=ProjectStatus.AWAITING_GATE_A,
            created_at=now,
            created_by=user_id,
        )
    )
    assets: list[AssetRecord] = []
    for i in range(clips + 1):
        excluded = i == clips  # the last photo is the memorial shot Gate A exists to catch
        assets.append(
            container.assets.put(
                AssetRecord(
                    id=f"{project.id}-ast{i}",
                    tenant_id=tenant_id,
                    project_id=project.id,
                    thumbnail_key=f"{tenant_id}/{project.id}/anchors/ast{i}_16x9.png",
                    people_count=3,
                    faces_visible=True,
                    setting="production_hall",
                    tone=Tone.CEREMONIAL if excluded else Tone.CELEBRATORY,
                    quality_score=0.82,
                    policy_flags=(
                        [
                            PolicyFlag(
                                rule_id="P-memorial",
                                severity=Severity.BLOCKING,
                                reason="excluded - appears to be a memorial ceremony",
                                auto_excluded=True,
                            )
                        ]
                        if excluded
                        else []
                    ),
                )
            )
        )
    container.curation.put(
        CurationRecord(
            project_id=project.id,
            tenant_id=tenant_id,
            selected_asset_ids=[a.id for a in assets if not a.policy_flags],
            excluded_asset_ids=[a.id for a in assets if a.policy_flags],
        )
    )
    photos = [a.id for a in assets]
    plans = [
        ClipPlanRecord(
            clip_id=f"clip{i:02d}",
            ordinal=i,
            duration_s=5,
            resolution="2K",
            from_photo=photos[i],
            to_photo=photos[i + 1],
            role="body",
            device_family="object_occlusion" if i % 2 else "continuous_travel",
            device_id="cloth_billow" if i % 2 else "walk_through",
            beat="a white visitor coat sweeps across the lens",
            compiled_prompt="(compiled by S5 at generation time)",
            occluder=OccluderView(
                kind="cloth",
                source_object="white visitor coat",
                entry="from_frame_edge",
                brightness_class="bright",
            ),
        )
        for i in range(clips)
    ]
    half = max(1, clips // 2)
    container.storyboards.put(
        StoryboardRecord(
            project_id=project.id,
            tenant_id=tenant_id,
            clips=plans,
            segments=[
                SegmentRecord(ordinal=0, clip_ids=[c.clip_id for c in plans[:half]]),
                SegmentRecord(ordinal=1, clip_ids=[c.clip_id for c in plans[half:]]),
            ],
            validation=[],
            retry_factor=1.6,
            devices=list(DEVICES),
        )
    )
    return project.id


def build_app(args: argparse.Namespace):
    container = Container(clock=SystemClock(), media_base_url=args.media_base_url)
    tenant, user = container.provision(
        tenant_name=args.tenant,
        email=args.email,
        token=args.token,
        role=Role.OWNER,
    )
    if args.subscribe:
        container.credits.subscribe(user_scope(tenant.id), args.plan, grant_allowance=True)
    if args.credits > 0:
        container.credits.grant(user_scope(tenant.id), args.credits, note="dev launcher top-up")

    demo_project = seed_demo(container, tenant.id, user.id) if args.demo else None

    app = create_app(container)
    if args.cors:
        # Only in this launcher. `src/pfs_api/` has no CORS middleware, and adding one there is
        # not this section's change to make - see docs/ccr/web-real-api-needs-cors-and-a-token.md.
        from fastapi.middleware.cors import CORSMiddleware

        app.add_middleware(
            CORSMiddleware,
            allow_origins=args.cors.split(","),
            allow_methods=["*"],
            allow_headers=["*"],
        )

    print(f"tenant       {tenant.id} ({tenant.name})")
    print(f"user         {user.id} <{user.email}> role={user.role.value}")
    print(f"bearer token {args.token}")
    print(f"subscription {'active: ' + args.plan if args.subscribe else 'none'}")
    print(f"credits      {args.credits} topped up" if args.credits else "credits      0")
    print(f"demo project {demo_project}" if demo_project else "demo project none (--demo to seed)")
    print(f"media urls   {args.media_base_url}")
    print(f"cors         {args.cors or 'off (same-origin only)'}")
    return app


def user_scope(tenant_id: str):
    from pfs_api.identity import TenantScope

    return TenantScope(tenant_id=tenant_id)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8099)
    parser.add_argument("--token", default="dev-token", help="bearer token to issue")
    parser.add_argument("--tenant", default="Dev Tenant")
    parser.add_argument("--email", default="dev@pfs.local")
    parser.add_argument("--plan", default="studio")
    parser.add_argument(
        "--media-base-url",
        default="https://media.pfs.local/v1",
        help=(
            "where signed thumbnail/preview URLs point. The default host does not exist, so "
            "images are broken in a browser; point it at the dev server's placeholder route "
            "(http://127.0.0.1:8788/dev-media/v1) to see the layout with images."
        ),
    )
    parser.add_argument(
        "--subscribe", action="store_true", help="start with an active subscription"
    )
    parser.add_argument("--credits", type=int, default=0, help="credits to top up at boot")
    parser.add_argument("--demo", action="store_true", help="seed a project at Gate A/Gate B")
    parser.add_argument(
        "--cors",
        default="",
        help="comma-separated origins to allow (dev only; the real app has no CORS)",
    )
    args = parser.parse_args()

    try:
        import uvicorn
    except ModuleNotFoundError:
        print(
            "uvicorn is not installed. It is a dev-only runner, not a section dependency:\n"
            "  uv pip install --python .venv/bin/python uvicorn",
            file=sys.stderr,
        )
        return 2

    app = build_app(args)
    print(f"\nlistening on http://{args.host}:{args.port}/api/v1\n")
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
