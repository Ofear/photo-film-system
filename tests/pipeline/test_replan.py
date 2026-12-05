"""`PipelineReplanner`: a Gate B edit answered by the real planner.

`docs/ccr/api-storyboard-editing-needs-a-replan-port.md` names the two things the local bridge
could not do, and both are asserted here rather than described: the STATIC rules really run over
the edited route, and a join whose transition changed gets prose written for the transition that
is actually on it.

Everything in this file is real. The planner is `FilmPlanner`, the rules are
`pfs_contracts.validation`, the device catalogue is `DEVICE_LIBRARY` and the compiler is S5's. No
`VideoModel` appears: editing is free (`AC-M2-06b`) and nothing here spends anything.
"""

from __future__ import annotations

import pytest

from pfs_api.identity import TenantScope
from pfs_api.records import JoinChoiceRecord, StoryboardEdit
from pfs_api.repositories import Replanner
from pfs_models import H3KeyframeCompiler
from pfs_pipeline import (
    InMemoryPlanRequests,
    PipelineReplanner,
    UnknownProject,
    storyboard_from_plan,
)

TENANT = "tenant-1"
PROJECT = "project-1"


@pytest.fixture
def scope() -> TenantScope:
    return TenantScope(tenant_id=TENANT)


@pytest.fixture
def requests(pipeline) -> InMemoryPlanRequests:
    store = InMemoryPlanRequests()
    store.remember_pipeline(TENANT, PROJECT, pipeline)
    return store


@pytest.fixture
def replanner(requests) -> PipelineReplanner:
    return PipelineReplanner(requests=requests, compiler=H3KeyframeCompiler())


@pytest.fixture
def current(pipeline):
    """The storyboard as first planned — what the editor would be showing the user."""
    return storyboard_from_plan(
        pipeline.context.require("film_plan"),
        project_id=PROJECT,
        tenant_id=TENANT,
        photos=pipeline.context.plan_request.photos,
        clip_ids=pipeline.context.clip_order,
        compiler=H3KeyframeCompiler(),
        policy=pipeline.context.plan_request.policy,
    )


def _route(record) -> list[str]:
    clips = sorted(record.clips, key=lambda c: c.ordinal)
    return [clips[0].from_photo] + [c.to_photo for c in clips]


def test_it_satisfies_the_port_the_api_declares(replanner) -> None:
    """A structural check, because `Replanner` is `runtime_checkable`: a signature that drifted
    would be a plain `False` here rather than an error at definition time."""
    assert isinstance(replanner, Replanner)


def test_an_empty_edit_keeps_the_planners_own_route(replanner, scope, current) -> None:
    """"The planner's order stands" is what an empty `photo_order` means, and a re-plan of nothing
    must be a no-op on the route. If this shifted, every other assertion here would be measuring
    an edit nobody made."""
    after = replanner.replan(
        scope, current, StoryboardEdit(tenant_id=TENANT, project_id=PROJECT, actor="usr-1")
    )
    assert _route(after) == _route(current)
    assert [c.clip_id for c in after.clips] == [c.clip_id for c in current.clips]


def test_the_users_running_order_is_used_verbatim(replanner, scope, current) -> None:
    """The point of the editor: the user's order wins. It is not a hint to be re-optimised, so
    `order_photos` must not get a second say."""
    reversed_order = list(reversed(_route(current)))
    after = replanner.replan(
        scope,
        current,
        StoryboardEdit(
            tenant_id=TENANT, project_id=PROJECT, actor="usr-1", photo_order=reversed_order
        ),
    )
    assert _route(after) == reversed_order


def test_a_clip_id_follows_its_join_through_a_reorder(replanner, scope, current) -> None:
    """A `clip_id` is how a ledger row, a rendition and a running job all refer to one clip, so a
    pair that survives the reorder must keep its id. Renumbering by position would silently move a
    spend record onto a different join.
    """
    route = _route(current)
    # Move the last photo to the front: every join but one is destroyed, and the joins between
    # the untouched photos survive.
    moved = [route[-1], *route[:-1]]
    after = replanner.replan(
        scope,
        current,
        StoryboardEdit(tenant_id=TENANT, project_id=PROJECT, actor="usr-1", photo_order=moved),
    )
    before_ids = {(c.from_photo, c.to_photo): c.clip_id for c in current.clips}
    survivors = [
        c for c in after.clips if (c.from_photo, c.to_photo) in before_ids
    ]
    assert survivors, "the reorder destroyed every join; this proves nothing"
    for clip in survivors:
        assert clip.clip_id == before_ids[(clip.from_photo, clip.to_photo)]
    assert len({c.clip_id for c in after.clips}) == len(after.clips), "a clip id was reused"


def test_a_chosen_transition_is_honoured_and_its_objections_reported(
    replanner, scope, current
) -> None:
    """`AC-M2-18`: every device is selectable, warnings and all — including the two that produce
    the dissolve the owner rejected four times.

    This is limit 1 of the CCR closing. `LocalReplanner` could raise V1 on the family and nothing
    else; the real planner runs every STATIC rule with the `PhotoFacts` in hand, so the objection
    arrives with its evidence and the clip is still the user's.
    """
    join = sorted(current.clips, key=lambda c: c.ordinal)[0]
    after = replanner.replan(
        scope,
        current,
        StoryboardEdit(
            tenant_id=TENANT,
            project_id=PROJECT,
            actor="usr-1",
            join_choices=[
                JoinChoiceRecord(
                    from_photo=join.from_photo,
                    to_photo=join.to_photo,
                    device_id="confetti_particles",
                )
            ],
        ),
    )
    edited = next(c for c in after.clips if (c.from_photo, c.to_photo) == (join.from_photo, join.to_photo))
    assert edited.device_id == "confetti_particles", "the user's choice was overruled"
    assert edited.chosen_by_user is True
    rules = {v.rule_id for v in edited.advisories}
    assert "V1" in rules, rules
    assert edited.needs_acknowledgement is True


def test_a_device_s5_will_not_write_prose_for_is_still_honoured(replanner, scope, current) -> None:
    """The contradiction this adapter uncovered, held at the seam until somebody rules on it.

    The owner's 2026-08-20 decision is that every device is selectable, warnings and all, and that
    includes the two banned rows (`AC-M2-18`). S5 has not been told: `prose.occluder_sentences`
    still raises for PARTICLE and LIGHT — *"a compiler that would happily render them anyway is a
    second, silent path back to the failure"*, which was the right call before the reversal.

    So the edit is honoured and the storyboard is complete except for the one field S5 owns, and
    the reason is recorded rather than dropped. Refusing the edit instead would be a 422 on a
    choice the product says is the user's, which is the product blocking the user again. Filed as
    `docs/ccr/s5-refuses-the-two-devices-the-product-now-allows.md`.
    """
    head = next(c for c in sorted(current.clips, key=lambda c: c.ordinal) if c.compiled_prompt)
    after = replanner.replan(
        scope,
        current,
        StoryboardEdit(
            tenant_id=TENANT,
            project_id=PROJECT,
            actor="usr-1",
            join_choices=[
                JoinChoiceRecord(
                    from_photo=head.from_photo,
                    to_photo=head.to_photo,
                    device_id="confetti_particles",
                )
            ],
        ),
    )
    edited = next(c for c in after.clips if c.clip_id == head.clip_id)
    assert edited.device_id == "confetti_particles"
    assert edited.occluder is not None and edited.occluder.kind == "particle"
    assert {v.rule_id for v in edited.advisories} == {"V1"}
    assert edited.compiled_prompt == "", "S5 refuses this device; a prompt here would be invented"
    assert head.clip_id in replanner.prose_refusals
    assert "cannot hide a scene change" in replanner.prose_refusals[head.clip_id]


def test_acknowledging_a_choice_marks_its_objections_overridden(replanner, scope, current) -> None:
    """One "Understood" button clears it, and the override is recorded as the USER's — which is
    what `TransitionSpec.overrides` has always been for. The planner never writes it for itself.
    """
    join = sorted(current.clips, key=lambda c: c.ordinal)[0]
    after = replanner.replan(
        scope,
        current,
        StoryboardEdit(
            tenant_id=TENANT,
            project_id=PROJECT,
            actor="usr-1",
            join_choices=[
                JoinChoiceRecord(
                    from_photo=join.from_photo,
                    to_photo=join.to_photo,
                    device_id="light_bloom",
                    acknowledged=True,
                )
            ],
        ),
    )
    edited = next(c for c in after.clips if (c.from_photo, c.to_photo) == (join.from_photo, join.to_photo))
    assert edited.advisories, "a banned family with no objection at all is the bug"
    assert all(v.overridden for v in edited.advisories)
    assert edited.needs_acknowledgement is False


def test_the_static_rules_are_re_run_over_the_edited_route(replanner, scope, current) -> None:
    """CCR limit 1, from the other side: `validation` carries verdicts a family check alone
    cannot reach.

    `validate_plan` rebuilds the film context from the plan itself rather than trusting the
    planner's bookkeeping, so a variety bug cannot hide behind the counter that produced it. Each
    finding carries its own `clip_id` — parsed out of the message it would attribute
    "clip_15 repeats a family within 3 clips of clip_14" to clip_14, the wrong row.
    """
    join = sorted(current.clips, key=lambda c: c.ordinal)[0]
    after = replanner.replan(
        scope,
        current,
        StoryboardEdit(
            tenant_id=TENANT,
            project_id=PROJECT,
            actor="usr-1",
            join_choices=[
                JoinChoiceRecord(
                    from_photo=join.from_photo, to_photo=join.to_photo, device_id="light_bloom"
                )
            ],
        ),
    )
    known = {c.clip_id for c in after.clips}
    assert after.validation, "an edit that breaks V1 reported no film-level validation at all"
    for finding in after.validation:
        assert finding.clip_id in known, finding
        assert finding.message.strip(), finding


def test_prose_is_rewritten_for_a_changed_transition(replanner, scope, current) -> None:
    """CCR limit 2. The bridge could only *clear* `beat` and `compiled_prompt` on a changed join.

    The real thing asks S5 for new prose, so the prompt on the film's first clip describes the
    transition that is actually there. A beat line describing the coat that is no longer in the
    shot would be a lie on the screen — and a prompt saying so would be a lie to the model.
    """
    head = next(c for c in sorted(current.clips, key=lambda c: c.ordinal) if c.compiled_prompt)
    after = replanner.replan(
        scope,
        current,
        StoryboardEdit(
            tenant_id=TENANT,
            project_id=PROJECT,
            actor="usr-1",
            join_choices=[
                JoinChoiceRecord(
                    from_photo=head.from_photo, to_photo=head.to_photo, device_id="cloth_billow"
                )
            ],
        ),
    )
    edited = next(c for c in after.clips if c.clip_id == head.clip_id)
    assert edited.device_id == "cloth_billow"
    assert edited.compiled_prompt.strip(), "the changed join was left with no prose at all"
    assert edited.compiled_prompt != head.compiled_prompt, "the old prompt was carried across"
    assert edited.occluder is not None and edited.occluder.kind == "cloth"


def test_prose_is_carried_for_an_untouched_join(replanner, scope, current) -> None:
    """The other half of the same rule: words that still describe what is on screen are kept.

    Re-compiling every clip on every edit would be cheap and wrong — it would churn the prompt
    ledger's rows for joins nobody touched, and the ledger's value is that a row means something.
    """
    head = next(c for c in sorted(current.clips, key=lambda c: c.ordinal) if c.compiled_prompt)
    after = replanner.replan(
        scope, current, StoryboardEdit(tenant_id=TENANT, project_id=PROJECT, actor="usr-1")
    )
    kept = next(c for c in after.clips if c.clip_id == head.clip_id)
    assert kept.compiled_prompt == head.compiled_prompt


def test_the_device_catalogue_carries_the_measured_risk_columns(replanner, scope, current) -> None:
    """CCR Ask 2, the half that needed no change to S4.

    `pfs_api.memory._BRIDGED_DEVICE_CATALOGUE` deliberately left the three risk levels at their
    defaults, because they are measurements and a second copy of a measurement is one that can
    disagree with the first. Wiring the real planner in is what makes them real — and `requires`
    arrives as plain tokens, so a client can say *why* a device may not fit a pair without
    importing S4's enum.
    """
    after = replanner.replan(
        scope, current, StoryboardEdit(tenant_id=TENANT, project_id=PROJECT, actor="usr-1")
    )
    by_id = {d.device_id: d for d in after.devices}
    assert by_id, "no devices offered; the editor would have nothing to choose from"
    assert by_id["solid_object_past_lens"].freeze_risk == "high"
    assert by_id["architectural_edge"].dead_hold_risk != "none"
    assert by_id["cloth_billow"].requires == ["fabric"]
    # Nothing is filtered, and banned does not mean unselectable (`AC-M2-18`).
    assert by_id["confetti_particles"].banned is True
    assert by_id["light_bloom"].banned is True


def test_an_edit_that_drops_a_photo_is_refused(replanner, scope, current) -> None:
    """Every one of these is silent data loss if it is repaired by guessing: an omitted photo
    vanishes from the user's film without anyone saying so."""
    route = _route(current)
    with pytest.raises(ValueError, match="omits"):
        replanner.replan(
            scope,
            current,
            StoryboardEdit(
                tenant_id=TENANT, project_id=PROJECT, actor="usr-1", photo_order=route[:-1]
            ),
        )


def test_an_edit_that_repeats_a_photo_is_refused(replanner, scope, current) -> None:
    route = _route(current)
    with pytest.raises(ValueError, match="repeats"):
        replanner.replan(
            scope,
            current,
            StoryboardEdit(
                tenant_id=TENANT,
                project_id=PROJECT,
                actor="usr-1",
                photo_order=[route[0], *route],
            ),
        )


def test_a_choice_for_a_pair_that_is_not_a_join_is_refused_not_dropped(
    replanner, scope, current
) -> None:
    """`docs/ccr/api-error-bodies-and-a-silently-dropped-join-choice.md` §2, at the layer that was
    dropping it.

    Measured against the real API, a choice naming a known device for a pair that is not adjacent
    came back **200 with the choice gone**: `LocalReplanner` did `choices.get(join)`, missed, and
    moved on. It is the same failure as an omitted photo, one step smaller — the user picked the
    transition this whole screen exists for and the film does not have it.

    S4 owns the rule now (`planner._index_choices`). What this test adds is that the rule survives
    the adapter: `edit_storyboard` turns a `ValueError` from the port into the documented 422, so
    the refusal has to *reach* it. A planner-level test cannot see this layer at all.
    """
    route = _route(current)
    detached = (route[0], route[3])
    with pytest.raises(ValueError, match="not a join in this route"):
        replanner.replan(
            scope,
            current,
            StoryboardEdit(
                tenant_id=TENANT,
                project_id=PROJECT,
                actor="usr-1",
                join_choices=[
                    JoinChoiceRecord(
                        from_photo=detached[0],
                        to_photo=detached[1],
                        device_id="cloth_billow",
                    )
                ],
            ),
        )


def test_a_choice_is_judged_against_the_order_submitted_with_it(replanner, scope, current) -> None:
    """The case the CCR says will bite first: a user reorders and re-chooses in one request.

    `route[1] -> route[0]` is not a join today — the film runs the other way — so choosing a
    transition for it alone is refused. Send it together with the reversed order that *makes* it a
    join and it is honoured. Both halves matter: the first says a stale pair cannot be dropped in
    silence, the second says the check reads the resulting route and not the old one, which is the
    difference between a rule and an obstacle.
    """
    route = _route(current)
    backwards = JoinChoiceRecord(
        from_photo=route[1], to_photo=route[0], device_id="cloth_billow"
    )

    with pytest.raises(ValueError, match="not a join in this route"):
        replanner.replan(
            scope,
            current,
            StoryboardEdit(
                tenant_id=TENANT, project_id=PROJECT, actor="usr-1", join_choices=[backwards]
            ),
        )

    after = replanner.replan(
        scope,
        current,
        StoryboardEdit(
            tenant_id=TENANT,
            project_id=PROJECT,
            actor="usr-1",
            photo_order=list(reversed(route)),
            join_choices=[backwards],
        ),
    )
    honoured = next(
        c for c in after.clips if (c.from_photo, c.to_photo) == (route[1], route[0])
    )
    assert honoured.device_id == "cloth_billow"
    assert honoured.chosen_by_user is True


def test_an_unknown_device_is_refused(replanner, scope, current) -> None:
    """A client and a server disagreeing about which devices exist is not something to repair by
    picking one."""
    join = current.clips[0]
    with pytest.raises(ValueError, match="unknown device_id"):
        replanner.replan(
            scope,
            current,
            StoryboardEdit(
                tenant_id=TENANT,
                project_id=PROJECT,
                actor="usr-1",
                join_choices=[
                    JoinChoiceRecord(
                        from_photo=join.from_photo, to_photo=join.to_photo, device_id="crossfade"
                    )
                ],
            ),
        )


def test_two_choices_for_one_join_are_refused(replanner, scope, current) -> None:
    """A repeated join is a client bug, not a merge: nothing here may pick a winner."""
    join = current.clips[0]
    with pytest.raises(ValueError, match="same join"):
        replanner.replan(
            scope,
            current,
            StoryboardEdit(
                tenant_id=TENANT,
                project_id=PROJECT,
                actor="usr-1",
                join_choices=[
                    JoinChoiceRecord(
                        from_photo=join.from_photo, to_photo=join.to_photo, device_id="whip_pan"
                    ),
                    JoinChoiceRecord(
                        from_photo=join.from_photo,
                        to_photo=join.to_photo,
                        device_id="cloth_billow",
                    ),
                ],
            ),
        )


def test_a_project_with_no_planner_inputs_says_so(scope, current) -> None:
    """The alternative is planning a film from no photos, which returns an empty storyboard —
    indistinguishable from a film the user deleted every photo from."""
    replanner = PipelineReplanner(requests=InMemoryPlanRequests())
    with pytest.raises(UnknownProject, match="no planner inputs"):
        replanner.replan(
            scope, current, StoryboardEdit(tenant_id=TENANT, project_id=PROJECT, actor="usr-1")
        )


def test_another_tenants_storyboard_cannot_be_replanned(replanner, current) -> None:
    """The port takes the scope first precisely so this is checkable rather than assumed: a
    cross-tenant re-plan would hand one tenant's film to another."""
    with pytest.raises(ValueError, match="does not own"):
        replanner.replan(
            TenantScope(tenant_id="tenant-2"),
            current,
            StoryboardEdit(tenant_id="tenant-2", project_id=PROJECT, actor="usr-1"),
        )
