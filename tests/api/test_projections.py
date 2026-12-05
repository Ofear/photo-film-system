"""Record -> wire projections, for the states no happy-path request reaches.

A paused job, an escalation with no contact sheet yet, an editor-project export. These are the
fields a UI reads when something has gone wrong, which is exactly when they must be right.
"""

from __future__ import annotations

from pfs_api.billing.ledger import LedgerKind, LedgerRow
from pfs_api.billing.subscriptions import Subscription
from pfs_api.clock import FixedClock
from pfs_api.projections import (
    project_credits,
    project_escalation,
    project_job,
    project_ledger_row,
    project_rendition,
)
from pfs_api.records import (
    ClipRunStatus,
    ClipStatusRecord,
    EscalationRecord,
    JobRecord,
    JobStatus,
    PausedReason,
    RenditionRecord,
)
from pfs_api.schemas import Spend
from pfs_api.signing import HmacUrlSigner

SPEND = Spend(credits_consumed=9, credits_reserved=45, ceiling_credits=108)


def signer(clock: FixedClock) -> HmacUrlSigner:
    return HmacUrlSigner(secret=b"s", base_url="https://m.test/v1", clock=clock)


def test_a_paused_job_reports_why(clock: FixedClock) -> None:
    """`paused_reason` is the difference between "it broke" and "top up and it continues"."""
    job = JobRecord(
        id="job_1",
        tenant_id="ten_1",
        project_id="prj_1",
        status=JobStatus.PAUSED,
        created_at=clock.now(),
        paused_reason=PausedReason.BALANCE,
    )
    view = project_job(job, SPEND, signer(clock), ttl_s=60)
    assert view.status is JobStatus.PAUSED
    assert view.paused_reason is PausedReason.BALANCE
    assert view.progress.clips_total == 0


def test_queued_and_generating_clips_both_count_as_in_flight(clock: FixedClock) -> None:
    job = JobRecord(
        id="job_1",
        tenant_id="ten_1",
        project_id="prj_1",
        status=JobStatus.GENERATING,
        created_at=clock.now(),
        clips=[
            ClipStatusRecord(clip_id="c0", status=ClipRunStatus.QUEUED),
            ClipStatusRecord(clip_id="c1", status=ClipRunStatus.GENERATING),
            ClipStatusRecord(clip_id="c2", status=ClipRunStatus.QC),
            ClipStatusRecord(clip_id="c3", status=ClipRunStatus.REJECTED),
        ],
    )
    progress = project_job(job, SPEND, signer(clock), ttl_s=60).progress
    assert (progress.clips_total, progress.clips_generating, progress.clips_accepted) == (4, 2, 0)


def test_an_escalation_without_a_contact_sheet_omits_the_url(clock: FixedClock) -> None:
    """The sheet may not exist yet. An absent field beats a URL that 404s."""
    view = project_escalation(
        EscalationRecord(
            clip_id="c0",
            tenant_id="ten_1",
            job_id="job_1",
            explanation="coverage never reached full frame",
        ),
        signer(clock),
        ttl_s=60,
    )
    assert view.contact_sheet_url is None
    assert view.options == []


def test_the_editor_project_export_is_a_rendition_kind(clock: FixedClock) -> None:
    """`kind: editor_project` is how the kdenlive export reaches the user (`docs/08 §3`, S8)."""
    view = project_rendition(
        RenditionRecord(
            tenant_id="ten_1",
            job_id="job_1",
            resolution="n/a",
            bitrate_kbps=0,
            codec="xml",
            storage_key="ten_1/export/rnd_1/project.kdenlive",
            kind="editor_project",
        ),
        signer(clock),
        ttl_s=60,
    )
    assert view.kind == "editor_project"
    assert view.url.startswith("https://m.test/v1/ten_1/export/")


def test_a_ledger_row_projects_its_timestamp_as_iso_z(clock: FixedClock) -> None:
    row = LedgerRow(
        id="led_1",
        tenant_id="ten_1",
        ts=clock.now(),
        delta_credits=-9,
        kind=LedgerKind.CONSUME,
        ref_type="generation",
        ref_id="gen_1",
        balance_after=291,
        note="qc rejected",
        job_id="job_1",
    )
    view = project_ledger_row(row)
    assert view.ts == "2026-01-01T00:00:00Z"
    assert view.kind == "consume"
    # job_id is internal attribution and is deliberately not on the wire schema.
    assert not hasattr(view, "job_id")


def test_credits_without_a_subscription_projects_none() -> None:
    view = project_credits(0, 0, 0, None, active=False)
    assert view.subscription is None


def test_a_subscription_with_no_renewal_date_projects_none(clock: FixedClock) -> None:
    view = project_credits(
        100,
        100,
        0,
        Subscription(tenant_id="ten_1", plan_id="starter"),
        active=True,
    )
    assert view.subscription is not None
    assert view.subscription.renews_at is None
    assert view.subscription.monthly_allowance == 300
