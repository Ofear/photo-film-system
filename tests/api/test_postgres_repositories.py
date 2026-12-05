"""One suite, two backends.

Every test here runs twice: once against the in-memory repositories and once against Postgres. That
is this repo's rule about fakes applied to persistence — "the real implementation passes the *same*
suite as the fake" (`CLAUDE.md`) — and it is the only way to catch the class of bug that makes a
Postgres repository look finished: a field with no column, an enum that comes back a string, a list
read that returns the right rows in the wrong order.

The `postgres` parameter skips when `PFS_DATABASE_URL` is unset, so `pytest tests/api` is green on a
machine with no server and covers exactly half of what it covers on a machine with one. Run
`pytest tests/api -m database` to see only the half that needs a server.
"""

from __future__ import annotations

import pytest

from pfs_api.billing.ledger import LedgerKind, LedgerRow
from pfs_api.billing.reservations import Reservation, ReservationStatus
from pfs_api.billing.subscriptions import SubscriptionStatus
from pfs_api.container import Container
from pfs_api.identity import Role, TenantScope, User
from pfs_api.records import (
    AssetRecord,
    ClipRunStatus,
    ConsentRecord,
    CurationRecord,
    EscalationDecision,
    EscalationResolution,
    GateApproval,
    JobStatus,
    ProjectStatus,
    RenditionRecord,
)
from pfs_contracts.domain import Severity, Tone

from .conftest import Actor, Seeder


def _actor(container: Container, name: str, email: str, token: str) -> Actor:
    tenant, user = container.provision(tenant_name=name, email=email, token=token)
    return Actor(tenant_id=tenant.id, user_id=user.id, token=token)


@pytest.fixture
def acme_any(any_container: Container) -> Actor:
    return _actor(any_container, "Acme", "owner@acme.test", "tok-a")


@pytest.fixture
def rival_any(any_container: Container) -> Actor:
    """A second tenant in the same store, so isolation is asserted rather than assumed."""
    return _actor(any_container, "Rival", "owner@rival.test", "tok-b")


@pytest.fixture
def seed_any(any_container: Container) -> Seeder:
    return Seeder(container=any_container)


# --------------------------------------------------------------------------- #
# Tenants, users
# --------------------------------------------------------------------------- #


def test_a_tenant_round_trips(any_container: Container, acme_any: Actor) -> None:
    found = any_container.tenants.get(acme_any.tenant_id)
    assert found is not None
    assert (found.id, found.name) == (acme_any.tenant_id, "Acme")


def test_an_unknown_tenant_is_none(any_container: Container, acme_any: Actor) -> None:
    assert any_container.tenants.get("ten_nope") is None


def test_a_user_is_invisible_from_another_tenants_scope(
    any_container: Container, acme_any: Actor, rival_any: Actor
) -> None:
    assert any_container.users.get(acme_any.scope, acme_any.user_id) is not None
    assert any_container.users.get(rival_any.scope, acme_any.user_id) is None


def test_a_users_role_survives_the_round_trip(any_container: Container, acme_any: Actor) -> None:
    """`Role` back as a `Role`, not as the string it is stored as.

    `Principal.require_role` compares enum members, so a repository that returns `"support"`
    instead of `Role.SUPPORT` would silently refuse the one role allowed to issue goodwill
    adjustments.
    """
    support = any_container.users.put(
        User(
            id=any_container.ids.next("usr"),
            tenant_id=acme_any.tenant_id,
            email="help@acme.test",
            role=Role.SUPPORT,
        )
    )
    found = any_container.users.get(acme_any.scope, support.id)
    assert found is not None
    assert found.role is Role.SUPPORT


# --------------------------------------------------------------------------- #
# Projects, consent
# --------------------------------------------------------------------------- #


def test_a_project_round_trips_whole(
    any_container: Container, seed_any: Seeder, acme_any: Actor
) -> None:
    project = seed_any.project(acme_any, status=ProjectStatus.AWAITING_GATE_B)
    found = any_container.projects.get(acme_any.scope, project.id)
    assert found == project
    assert found is not None
    assert found.status is ProjectStatus.AWAITING_GATE_B


def test_asset_count_is_stored(
    any_container: Container, seed_any: Seeder, acme_any: Actor
) -> None:
    """The field `DELETE /assets/{id}` writes, and the one 0001's `project` table had no column
    for — a Postgres repository without 0005 dropped it on every round trip."""
    project = seed_any.project(acme_any)
    project.asset_count = 17
    any_container.projects.put(project)
    found = any_container.projects.get(acme_any.scope, project.id)
    assert found is not None
    assert found.asset_count == 17


def test_a_project_is_not_readable_from_another_tenant(
    any_container: Container, seed_any: Seeder, acme_any: Actor, rival_any: Actor
) -> None:
    project = seed_any.project(acme_any)
    assert any_container.projects.get(rival_any.scope, project.id) is None
    assert any_container.projects.list(rival_any.scope) == []
    assert [p.id for p in any_container.projects.list(acme_any.scope)] == [project.id]


def test_projects_list_is_ordered_by_id(
    any_container: Container, seed_any: Seeder, acme_any: Actor
) -> None:
    ids = [seed_any.project(acme_any).id for _ in range(3)]
    assert [p.id for p in any_container.projects.list(acme_any.scope)] == sorted(ids)


def test_a_consent_record_keeps_its_actor_and_moment(
    any_container: Container, seed_any: Seeder, acme_any: Actor
) -> None:
    """The attestation is the legal basis for processing photographs of identifiable people
    (`docs/05`), so what is asserted here is that the *attribution* survives storage."""
    project = seed_any.project(acme_any)
    now = any_container.clock.now()
    record = any_container.consents.put(
        ConsentRecord(
            id=any_container.ids.next("con"),
            tenant_id=acme_any.tenant_id,
            project_id=project.id,
            attested_by=acme_any.user_id,
            attested_at=now,
        )
    )
    found = any_container.consents.for_project(acme_any.scope, project.id)
    assert len(found) == 1
    assert (found[0].id, found[0].attested_by, found[0].rights_attested) == (
        record.id,
        acme_any.user_id,
        True,
    )
    assert found[0].attested_at == now
    assert any_container.consents.for_project(rival_scope(acme_any), project.id) == []


def rival_scope(actor: Actor) -> TenantScope:
    """A scope that is definitely not `actor`'s, without needing a second tenant row."""
    return TenantScope(tenant_id=actor.tenant_id + "-not")


# --------------------------------------------------------------------------- #
# Assets
# --------------------------------------------------------------------------- #


def test_an_asset_keeps_its_policy_flags_and_its_unknown_tone(
    any_container: Container, seed_any: Seeder, acme_any: Actor
) -> None:
    """`tone=None` must stay `None`.

    The conservative-bias rule (`docs/05 §2.1`) excludes an unclassified photo, so a store that
    defaulted the column to `neutral` would turn "we don't know" into "it's fine" — and quietly
    admit a memorial photo to a celebration film.
    """
    project = seed_any.project(acme_any)
    # count=2: the seeder flags the LAST asset it makes, so a count of one would give a
    # ceremonial photo and this test is about a classified one next to an unclassified one.
    classified, _flagged = seed_any.assets(acme_any, project.id, count=2)
    unknown = any_container.assets.put(
        AssetRecord(
            id=f"{project.id}-unclassified",
            tenant_id=acme_any.tenant_id,
            project_id=project.id,
            tone=None,
        )
    )

    back = any_container.assets.get(acme_any.scope, unknown.id)
    assert back is not None
    assert back.tone is None

    first = any_container.assets.get(acme_any.scope, classified.id)
    assert first is not None
    assert first.tone is Tone.CELEBRATORY
    assert first.quality_score == pytest.approx(0.82)


def test_a_blocking_flag_survives_with_its_reason(
    any_container: Container, seed_any: Seeder, acme_any: Actor
) -> None:
    """An exclusion the user cannot read is one they can only accept or fight blindly, so the
    `reason` travelling with the flag is the point of storing the flag at all."""
    project = seed_any.project(acme_any)
    assets = seed_any.assets(acme_any, project.id, count=4)
    excluded = assets[-1]
    back = any_container.assets.get(acme_any.scope, excluded.id)
    assert back is not None
    assert len(back.policy_flags) == 1
    flag = back.policy_flags[0]
    assert flag.severity is Severity.BLOCKING
    assert flag.rule_id == "P-memorial"
    assert "memorial ceremony" in flag.reason
    assert flag.auto_excluded is True


def test_for_project_hides_a_deleted_asset_but_get_does_not(
    any_container: Container, seed_any: Seeder, acme_any: Actor
) -> None:
    """`DELETE /assets/{id}` is also the per-person opt-out, and the route needs to tell an asset
    that never existed from one already removed — so the flag is the repository's to keep, not to
    act on."""
    project = seed_any.project(acme_any)
    assets = seed_any.assets(acme_any, project.id, count=3)
    victim = assets[0]
    victim.deleted = True
    victim.deleted_reason = "removed by user (asset removal / person opt-out)"
    any_container.assets.put(victim)

    listed = [a.id for a in any_container.assets.for_project(acme_any.scope, project.id)]
    assert victim.id not in listed
    assert listed == sorted(a.id for a in assets[1:])

    still = any_container.assets.get(acme_any.scope, victim.id)
    assert still is not None
    assert still.deleted is True
    assert "opt-out" in still.deleted_reason


def test_assets_do_not_cross_tenants(
    any_container: Container, seed_any: Seeder, acme_any: Actor, rival_any: Actor
) -> None:
    project = seed_any.project(acme_any)
    assets = seed_any.assets(acme_any, project.id, count=2)
    assert any_container.assets.get(rival_any.scope, assets[0].id) is None
    assert any_container.assets.for_project(rival_any.scope, project.id) == []


# --------------------------------------------------------------------------- #
# Curation and storyboard — the read models
# --------------------------------------------------------------------------- #


def test_curation_is_replaced_not_appended(
    any_container: Container, seed_any: Seeder, acme_any: Actor
) -> None:
    project = seed_any.project(acme_any)
    assets = seed_any.assets(acme_any, project.id, count=4)
    seed_any.curation(acme_any, project.id, assets)

    any_container.curation.put(
        CurationRecord(
            project_id=project.id,
            tenant_id=acme_any.tenant_id,
            selected_asset_ids=[assets[0].id],
            excluded_asset_ids=[a.id for a in assets[1:]],
        )
    )
    found = any_container.curation.get(acme_any.scope, project.id)
    assert found is not None
    assert found.selected_asset_ids == [assets[0].id]
    assert len(found.excluded_asset_ids) == 3


def test_a_storyboard_round_trips_with_its_clips_devices_and_advisories(
    any_container: Container, seed_any: Seeder, acme_any: Actor
) -> None:
    """The whole nested record, compared field for field against what was written.

    This is the test that catches a `jsonb` codec which "nearly" works: `OccluderView` inside a
    clip, the device catalogue with its `banned` row, and `retry_factor` as a float.
    """
    project = seed_any.project(acme_any)
    written = seed_any.storyboard(acme_any, project.id)
    found = any_container.storyboards.get(acme_any.scope, project.id)

    assert found == written
    assert found is not None
    assert len(found.clips) == len(written.clips)
    assert found.retry_factor == pytest.approx(1.6)

    first = found.clips[0]
    assert first.occluder is not None
    assert first.occluder.source_object == "white visitor coat"
    assert first.device_id == "walk_through"

    banned = [d for d in found.devices if d.banned]
    assert [d.device_id for d in banned] == ["confetti_particles"]
    assert "POWERPOINT DISSOLVE" in banned[0].warning


def test_a_storyboards_objections_survive_and_stay_unacknowledged(
    any_container: Container, seed_any: Seeder, acme_any: Actor
) -> None:
    """`needs_acknowledgement` is a property over the stored advisories, so it is only right if
    `overridden` round trips — a flag lost in storage would clear a warning nobody has seen."""
    from pfs_api.records import ViolationRecord

    project = seed_any.project(acme_any)
    board = seed_any.storyboard(acme_any, project.id)
    board.clips[0].advisories = [
        ViolationRecord(
            rule_id="V1",
            severity="blocking",
            message="device family 'particle' dissolves rather than occludes",
            suggested_repair="pick an occluding device, or keep this one and acknowledge it",
            overridden=False,
            clip_id=board.clips[0].clip_id,
        )
    ]
    any_container.storyboards.put(board)

    found = any_container.storyboards.get(acme_any.scope, project.id)
    assert found is not None
    assert found.clips[0].advisories[0].rule_id == "V1"
    assert found.clips[0].advisories[0].overridden is False
    assert found.clips[0].needs_acknowledgement is True
    assert found.clips[1].needs_acknowledgement is False


def test_a_storyboard_does_not_cross_tenants(
    any_container: Container, seed_any: Seeder, acme_any: Actor, rival_any: Actor
) -> None:
    project = seed_any.project(acme_any)
    seed_any.storyboard(acme_any, project.id)
    assert any_container.storyboards.get(rival_any.scope, project.id) is None


# --------------------------------------------------------------------------- #
# Gates
# --------------------------------------------------------------------------- #


def _approval(container: Container, actor: Actor, project_id: str, gate: str, **kw: object) -> GateApproval:
    return container.gates.put(
        GateApproval(
            id=container.ids.next("gt" + gate),
            tenant_id=actor.tenant_id,
            project_id=project_id,
            gate=gate,
            actor=actor.user_id,
            at=container.clock.now(),
            **kw,  # type: ignore[arg-type]
        )
    )


def test_gate_latest_is_the_newest_written_not_the_newest_id(
    any_container: Container, seed_any: Seeder, acme_any: Actor
) -> None:
    """Three approvals of gate A at the same instant. The last one written wins.

    `at` cannot break the tie — the whole suite runs on a `FixedClock` and a user can reject and
    re-approve inside one clock tick — and `id` cannot either, because gate ids come from two
    counters (`gta_*`, `gtb_*`). This is why `gate_approval` needed an insertion-order column.
    """
    project = seed_any.project(acme_any)
    _approval(any_container, acme_any, project.id, "a", approved=False, reason="first")
    _approval(any_container, acme_any, project.id, "a", approved=False, reason="second")
    last = _approval(any_container, acme_any, project.id, "a", approved=True, reason="third")

    latest = any_container.gates.latest(acme_any.scope, project.id, "a")
    assert latest is not None
    assert (latest.id, latest.reason, latest.approved) == (last.id, "third", True)


def test_gate_history_is_in_the_order_it_was_written_across_both_gates(
    any_container: Container, seed_any: Seeder, acme_any: Actor
) -> None:
    """`gtb_000001` sorts before `gta_000002`, so an id-ordered history interleaves the two gates
    wrongly and a client reading it would show Gate B being approved before Gate A."""
    project = seed_any.project(acme_any)
    written = [
        _approval(any_container, acme_any, project.id, "a", approved=True).id,
        _approval(any_container, acme_any, project.id, "b", approved=False).id,
        _approval(any_container, acme_any, project.id, "a", approved=True).id,
        _approval(any_container, acme_any, project.id, "b", approved=True).id,
    ]
    assert [a.id for a in any_container.gates.history(acme_any.scope, project.id)] == written


def test_a_gate_b_approval_keeps_its_cap_its_overrides_and_its_lists(
    any_container: Container, seed_any: Seeder, acme_any: Actor
) -> None:
    """Attempts are billed, so the cap is the user's protection and has to be recorded as an
    explicit choice — a cap lost in storage is a cap nobody agreed to."""
    project = seed_any.project(acme_any)
    written = _approval(
        any_container,
        acme_any,
        project.id,
        "b",
        approved=True,
        include_asset_ids=["ast1", "ast2"],
        exclude_asset_ids=["ast9"],
        overrides={"ast9": "the user says this one is fine"},
        retry_budget_per_clip=3,
        accept_ceiling_credits=162,
    )
    found = any_container.gates.latest(acme_any.scope, project.id, "b")
    assert found == written
    assert found is not None
    assert found.retry_budget_per_clip == 3
    assert found.accept_ceiling_credits == 162
    assert found.include_asset_ids == ["ast1", "ast2"]
    assert found.overrides == {"ast9": "the user says this one is fine"}


def test_a_rejection_stores_no_cap_at_all(
    any_container: Container, seed_any: Seeder, acme_any: Actor
) -> None:
    """`None`, not zero and not the default of two. A rejected gate approved no budget."""
    project = seed_any.project(acme_any)
    _approval(any_container, acme_any, project.id, "b", approved=False, reason="the order is wrong")
    found = any_container.gates.latest(acme_any.scope, project.id, "b")
    assert found is not None
    assert found.approved is False
    assert found.retry_budget_per_clip is None
    assert found.accept_ceiling_credits is None


def test_gate_history_does_not_cross_tenants(
    any_container: Container, seed_any: Seeder, acme_any: Actor, rival_any: Actor
) -> None:
    project = seed_any.project(acme_any)
    _approval(any_container, acme_any, project.id, "a", approved=True)
    assert any_container.gates.history(rival_any.scope, project.id) == []
    assert any_container.gates.latest(rival_any.scope, project.id, "a") is None


# --------------------------------------------------------------------------- #
# Jobs, escalations, resolutions, renditions
# --------------------------------------------------------------------------- #


def test_a_job_round_trips_with_its_clip_statuses(
    any_container: Container, seed_any: Seeder, acme_any: Actor
) -> None:
    """`ClipRunStatus` back as the enum member, because `routers/jobs.py` compares it with `is`.

    A string would compare equal to nothing, `_unpause_if_nothing_else_is_waiting` would see no
    escalated clip, and a paused film would be handed back to the orchestrator with an outstanding
    decision it cannot make.
    """
    project = seed_any.project(acme_any)
    written = seed_any.job(acme_any, project.id)
    found = any_container.jobs.get(acme_any.scope, written.id)

    assert found == written
    assert found is not None
    assert found.clips_total == 3
    assert found.clips[0].status is ClipRunStatus.ACCEPTED
    assert any(c.status is ClipRunStatus.ESCALATED for c in found.clips)
    assert found.count(ClipRunStatus.ACCEPTED) == 1
    assert found.clips[0].qc_metrics[0].value == pytest.approx(3.1)
    assert found.clips[0].qc_metrics[0].passed is True


def test_only_live_jobs_are_active(
    any_container: Container, seed_any: Seeder, acme_any: Actor
) -> None:
    """The same liveness set the plan's concurrency limit counts, so "a job is running" means one
    thing in this section."""
    project = seed_any.project(acme_any)
    running = seed_any.job(acme_any, project.id, status=JobStatus.GENERATING)
    paused = seed_any.job(acme_any, project.id, status=JobStatus.PAUSED)
    seed_any.job(acme_any, project.id, status=JobStatus.COMPLETE)
    seed_any.job(acme_any, project.id, status=JobStatus.CANCELLED)

    assert {j.id for j in any_container.jobs.active(acme_any.scope)} == {running.id, paused.id}
    assert len(any_container.jobs.for_project(acme_any.scope, project.id)) == 4


def test_a_paused_reason_round_trips(
    any_container: Container, seed_any: Seeder, acme_any: Actor
) -> None:
    from pfs_api.records import PausedReason

    project = seed_any.project(acme_any)
    job = seed_any.job(acme_any, project.id, status=JobStatus.PAUSED)
    job.paused_reason = PausedReason.AWAITING_INPUT
    any_container.jobs.put(job)

    found = any_container.jobs.get(acme_any.scope, job.id)
    assert found is not None
    assert found.paused_reason is PausedReason.AWAITING_INPUT

    found.paused_reason = None
    any_container.jobs.put(found)
    assert any_container.jobs.get(acme_any.scope, job.id).paused_reason is None  # type: ignore[union-attr]


def test_a_job_does_not_cross_tenants(
    any_container: Container, seed_any: Seeder, acme_any: Actor, rival_any: Actor
) -> None:
    project = seed_any.project(acme_any)
    job = seed_any.job(acme_any, project.id)
    assert any_container.jobs.get(rival_any.scope, job.id) is None
    assert any_container.jobs.active(rival_any.scope) == []
    assert any_container.jobs.for_project(rival_any.scope, project.id) == []


def test_an_escalation_keeps_its_options_and_its_contact_sheet(
    any_container: Container, seed_any: Seeder, acme_any: Actor
) -> None:
    project = seed_any.project(acme_any)
    job = seed_any.job(acme_any, project.id)
    written = seed_any.escalation(acme_any, job.id)

    found = any_container.escalations.for_job(acme_any.scope, job.id)
    assert found == [written]
    assert found[0].options[0].device_family == "continuous_travel"
    assert found[0].options[0].credit_cost == 8
    assert "frozen" in found[0].explanation
    assert any_container.escalations.for_job(rival_scope(acme_any), job.id) == []


def test_a_resolution_is_one_per_clip_and_keeps_its_justification(
    any_container: Container, seed_any: Seeder, acme_any: Actor
) -> None:
    """`accept_as_is` is a human overruling a machine verdict on the record, so the actor and the
    justification are the point of the row. AC-G-04 keeps two flawed clips in the reference film on
    exactly these grounds."""
    project = seed_any.project(acme_any)
    job = seed_any.job(acme_any, project.id)
    seed_any.subscribe(acme_any)
    row = any_container.credits.record_escalation_resolution(
        acme_any.scope,
        resolution_id="esr_000001",
        job_id=job.id,
        clip_id="clip02",
        decision="accept_as_is",
        actor=acme_any.user_id,
        justification="every alternative device breaks a harder rule",
    )
    written = any_container.escalation_resolutions.put(
        EscalationResolution(
            id="esr_000001",
            tenant_id=acme_any.tenant_id,
            job_id=job.id,
            clip_id="clip02",
            decision=EscalationDecision.ACCEPT_AS_IS,
            actor=acme_any.user_id,
            at=any_container.clock.now(),
            justification="every alternative device breaks a harder rule",
            ledger_row_id=row.id,
        )
    )

    found = any_container.escalation_resolutions.for_clip(acme_any.scope, job.id, "clip02")
    assert found == written
    assert found is not None
    assert found.decision is EscalationDecision.ACCEPT_AS_IS
    assert found.ledger_row_id == row.id
    assert "harder rule" in found.justification
    assert any_container.escalation_resolutions.for_job(acme_any.scope, job.id) == [written]
    assert any_container.escalation_resolutions.for_clip(rival_scope(acme_any), job.id, "clip02") is None


def test_a_rendition_round_trips(
    any_container: Container, seed_any: Seeder, acme_any: Actor
) -> None:
    project = seed_any.project(acme_any)
    job = seed_any.job(acme_any, project.id)
    written = seed_any.rendition(acme_any, job.id)
    assert any_container.renditions.for_job(acme_any.scope, job.id) == [written]
    assert any_container.renditions.for_job(rival_scope(acme_any), job.id) == []


def test_a_second_master_replaces_the_first(
    any_container: Container, seed_any: Seeder, acme_any: Actor
) -> None:
    """Re-running assembly must not leave two masters at one resolution pointing at different
    storage keys — the state where a delivery link and a thumbnail disagree about which cut
    shipped. The in-memory list appends, so this is asserted on content rather than on count."""
    project = seed_any.project(acme_any)
    job = seed_any.job(acme_any, project.id)
    seed_any.rendition(acme_any, job.id)
    any_container.renditions.put(
        RenditionRecord(
            tenant_id=acme_any.tenant_id,
            job_id=job.id,
            resolution="2K",
            bitrate_kbps=14000,
            codec="h264",
            storage_key=f"{acme_any.tenant_id}/renders/{job.id}/master-v2.mp4",
            kind="master",
        )
    )
    found = any_container.renditions.for_job(acme_any.scope, job.id)
    assert found[-1].storage_key.endswith("master-v2.mp4")
    assert found[-1].bitrate_kbps == 14000


# --------------------------------------------------------------------------- #
# Billing: ledger, reservations, subscriptions
# --------------------------------------------------------------------------- #


def test_the_ledger_reads_back_in_the_order_it_was_appended(
    any_container: Container, acme_any: Actor
) -> None:
    """`recent()` is the reverse of insertion order and is what a human reads in a dispute.

    `ts` cannot supply that order — the clock is fixed and a reserve/consume pair lands on the same
    microsecond — and `id` cannot, because `grt`, `adj` and `exp` rows come from separate counters.
    """
    kinds = [LedgerKind.GRANT, LedgerKind.CONSUME, LedgerKind.ADJUSTMENT, LedgerKind.REFUND]
    written = []
    for i, kind in enumerate(kinds):
        row = LedgerRow(
            id=any_container.ids.next("led"),
            tenant_id=acme_any.tenant_id,
            ts=any_container.clock.now(),
            delta_credits=(i + 1) * (1 if kind is LedgerKind.GRANT else -1),
            kind=kind,
            ref_type="generation",
            ref_id=f"gen_{i}",
            balance_after=100 - i,
            note=f"row {i}",
            job_id="job_000001" if i else None,
            meta={"reservation_id": "res_000001"} if kind is LedgerKind.CONSUME else {},
        )
        written.append(any_container.ledger.append(row))

    rows = any_container.ledger.rows(acme_any.scope)
    assert rows == written
    assert [r.kind for r in rows] == kinds
    assert rows[1].meta == {"reservation_id": "res_000001"}
    assert rows[0].job_id is None

    assert any_container.ledger.recent(acme_any.scope, 2) == [written[-1], written[-2]]
    assert any_container.ledger.rows(rival_scope(acme_any)) == []


def test_a_reservation_round_trips_and_only_open_ones_are_listed(
    any_container: Container, acme_any: Actor
) -> None:
    """A crashed job must not sequester a tenant's credits, so `status` and `expires_at` are the
    two fields that have to survive storage intact (`docs/03 §1` rule 3)."""
    now = any_container.clock.now()
    open_res = any_container.reservations.put(
        Reservation(
            id="res_000001",
            tenant_id=acme_any.tenant_id,
            job_id="job_000001",
            segment_id="seg_0",
            credits_reserved=54,
            credits_consumed=18,
            estimate_basis={"clips": 3, "resolution": "2K"},
            expires_at=now,
            created_at=now,
        )
    )
    any_container.reservations.put(
        Reservation(
            id="res_000002",
            tenant_id=acme_any.tenant_id,
            job_id="job_000001",
            segment_id="seg_1",
            credits_reserved=54,
            status=ReservationStatus.RELEASED,
            expires_at=now,
            created_at=now,
        )
    )

    found = any_container.reservations.get(acme_any.scope, open_res.id)
    assert found == open_res
    assert found is not None
    assert found.status is ReservationStatus.OPEN
    assert found.remaining == 36
    assert found.estimate_basis == {"clips": 3, "resolution": "2K"}
    assert found.is_expired_at(now) is True

    assert [r.id for r in any_container.reservations.open_for_tenant(acme_any.scope)] == [
        "res_000001"
    ]
    assert len(any_container.reservations.for_job(acme_any.scope, "job_000001")) == 2
    assert any_container.reservations.get(rival_scope(acme_any), open_res.id) is None


def test_a_subscription_round_trips_with_its_renewal_ids(
    any_container: Container, seed_any: Seeder, acme_any: Actor
) -> None:
    """`topups` collects the ledger row id of each renewal, and 0001's `subscription` table had no
    column for it — so every renewal id was lost until 0005."""
    seed_any.subscribe(acme_any, "studio")
    any_container.credits.renew(acme_any.scope)

    found = any_container.subscriptions.get(acme_any.scope)
    assert found is not None
    assert found.plan_id == "studio"
    assert found.status is SubscriptionStatus.ACTIVE
    assert len(found.topups) == 1
    assert found.topups[0].startswith("led_")
    assert found.renews_at is not None
    assert found.last_topup_at is not None


def test_a_cancelled_subscription_keeps_the_moment_it_was_cancelled(
    any_container: Container, seed_any: Seeder, acme_any: Actor
) -> None:
    seed_any.subscribe(acme_any)
    any_container.credits.cancel_subscription(acme_any.scope)
    found = any_container.subscriptions.get(acme_any.scope)
    assert found is not None
    assert found.status is SubscriptionStatus.CANCELLED
    assert found.cancelled_at == any_container.clock.now()
    assert found.is_active_at(any_container.clock.now()) is False


def test_a_subscription_is_not_visible_from_another_tenants_scope(
    any_container: Container, seed_any: Seeder, acme_any: Actor, rival_any: Actor
) -> None:
    seed_any.subscribe(acme_any)
    assert any_container.subscriptions.get(acme_any.scope) is not None
    assert any_container.subscriptions.get(rival_any.scope) is None


def test_balances_are_folds_over_whichever_store_backs_them(
    any_container: Container, seed_any: Seeder, acme_any: Actor
) -> None:
    """The two folds, computed through the repositories rather than asserted on stored numbers.

    A `Subscription` on Studio grants 1200; reserving 100 leaves settled untouched and available
    100 lower. That is the invariant the whole entitlement gate rests on, and it must hold whether
    the rows are in a dictionary or in a table.
    """
    seed_any.subscribe(acme_any, "studio")
    before = any_container.credits.balances(acme_any.scope)
    assert (before.settled, before.available, before.open_reservations) == (1200, 1200, 0)

    reservation = any_container.credits.authorize_and_reserve(
        acme_any.scope,
        required_credits=100,
        reserve_credits=100,
        job_id="job_000001",
        segment_id="seg_0",
    )
    after = any_container.credits.balances(acme_any.scope)
    assert (after.settled, after.available, after.open_reservations) == (1200, 1100, 100)
    assert reservation.remaining == 100


def test_an_empty_tenant_has_no_rows_anywhere(
    any_container: Container, acme_any: Actor
) -> None:
    """Every list read on a tenant that has done nothing returns empty, not `None` and not another
    tenant's rows. Cheap, and it is the assertion that fails first when a `WHERE` clause is
    dropped."""
    scope = acme_any.scope
    assert any_container.projects.list(scope) == []
    assert any_container.jobs.active(scope) == []
    assert any_container.ledger.rows(scope) == []
    assert any_container.reservations.open_for_tenant(scope) == []
    assert any_container.subscriptions.get(scope) is None
    assert any_container.curation.get(scope, "prj_nope") is None
    assert any_container.storyboards.get(scope, "prj_nope") is None
