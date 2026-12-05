"""`PUT /projects/{projectId}/storyboard` — the editable half of Gate B.

The owner's answer to `docs/ccr/planning-identity-change-routes-are-unplannable.md`: the planner
proposes, the user disposes, and nothing is spent either way (`AC-M2-17`, `AC-M2-18`, `AC-M2-21`,
`AC-M2-22`).

Two properties here are worth more than the rest, because both are bugs that produce a film that
plays and is *wrong* rather than an error anyone would see:

1. **A choice is keyed by its two photos, never by clip ordinal.** Reordering shifts every ordinal,
   so an ordinal-keyed choice reattaches to a different join. Asserted by making one request that
   reorders *and* chooses, and checking the choice landed on the pair.
2. **A photo may not silently leave the film.** An order that omits one is refused, not repaired.
"""

from __future__ import annotations

from itertools import pairwise

import pytest
from fastapi.testclient import TestClient

from pfs_api import create_app
from pfs_api.container import Container
from pfs_api.entitlements import is_paid
from pfs_api.identity import TenantScope
from pfs_api.memory import LocalReplanner
from pfs_api.records import (
    ClipPlanRecord,
    GateApproval,
    JoinChoiceRecord,
    ProjectStatus,
    StoryboardEdit,
    StoryboardRecord,
)

from .conftest import CEILING_AT_2, CLIP_COUNT, DEVICE_CATALOGUE, Actor, Seeder


def photo_ids(project_id: str, *indexes: int) -> list[str]:
    return [f"{project_id}-ast{i}" for i in indexes]


def storyboard_url(project_id: str) -> str:
    return f"/api/v1/projects/{project_id}/storyboard"


@pytest.fixture
def editable(container: Container, seed: Seeder, acme: Actor) -> str:
    """A project sitting at Gate B with a six-clip route, nothing approved and nothing spent."""
    project = seed.project(acme, status=ProjectStatus.AWAITING_GATE_B)
    seed.storyboard(acme, project.id)
    return project.id


def route_of(payload: dict) -> list[tuple[str, str]]:
    return [(c["from_photo"], c["to_photo"]) for c in payload["route"]]


# --- AC-M2-17: the user's route wins, and it persists --------------------- #


def test_the_users_order_is_used_verbatim_and_a_later_get_returns_it(
    client: TestClient, editable: str, acme: Actor
) -> None:
    """`getStoryboard` -> edit -> `getStoryboard` returns the USER's route (`AC-M2-17`).

    A screen that accepted an edit and then re-proposed its own order on the next read would be the
    planner overruling the person, one refresh later.
    """
    reversed_order = photo_ids(editable, 6, 5, 4, 3, 2, 1, 0)

    saved = client.put(
        storyboard_url(editable), json={"photo_order": reversed_order}, headers=acme.headers
    )

    assert saved.status_code == 200, saved.text
    expected = list(pairwise(reversed_order))
    assert route_of(saved.json()) == expected
    assert [c["ordinal"] for c in saved.json()["route"]] == list(range(CLIP_COUNT))

    reread = client.get(storyboard_url(editable), headers=acme.headers)
    assert reread.status_code == 200
    assert route_of(reread.json()) == expected


def test_an_empty_edit_is_a_legal_no_op(
    client: TestClient, editable: str, acme: Actor
) -> None:
    """An empty `photo_order` means "the planner's order stands" — the default, not an error."""
    before = client.get(storyboard_url(editable), headers=acme.headers).json()

    after = client.put(storyboard_url(editable), json={}, headers=acme.headers)

    assert after.status_code == 200, after.text
    assert route_of(after.json()) == route_of(before)
    assert after.json()["quote"]["ceiling_credits"] == before["quote"]["ceiling_credits"]


def test_a_join_choice_is_keyed_by_its_photos_not_by_its_ordinal(
    client: TestClient, editable: str, acme: Actor
) -> None:
    """The bug this keying exists to prevent, exercised in one request.

    `(ast5, ast6)` is the LAST join of the seeded route and the FIRST of the requested one. An
    ordinal-keyed choice would put `whip_pan` on the final clip; a pair-keyed one puts it on the
    join the user was looking at.
    """
    moved = photo_ids(editable, 5, 6, 0, 1, 2, 3, 4)
    from_photo, to_photo = photo_ids(editable, 5, 6)

    saved = client.put(
        storyboard_url(editable),
        json={
            "photo_order": moved,
            "join_choices": [
                {"from_photo": from_photo, "to_photo": to_photo, "device_id": "whip_pan"}
            ],
        },
        headers=acme.headers,
    )

    assert saved.status_code == 200, saved.text
    route = saved.json()["route"]
    chosen = [c for c in route if c["chosen_by_user"]]
    assert [(c["from_photo"], c["to_photo"]) for c in chosen] == [(from_photo, to_photo)]
    assert chosen[0]["ordinal"] == 0
    assert chosen[0]["device_id"] == "whip_pan"
    assert route[-1]["device_id"] != "whip_pan"


def test_changing_one_transition_leaves_the_other_five_alone(
    client: TestClient, editable: str, acme: Actor
) -> None:
    """A user who changes one join out of six does not restate the other five."""
    before = client.get(storyboard_url(editable), headers=acme.headers).json()["route"]
    target = before[2]

    saved = client.put(
        storyboard_url(editable),
        json={
            "join_choices": [
                {
                    "from_photo": target["from_photo"],
                    "to_photo": target["to_photo"],
                    "device_id": "whip_pan",
                }
            ]
        },
        headers=acme.headers,
    )

    assert saved.status_code == 200, saved.text
    after = saved.json()["route"]
    assert [c.get("device_id") for c in after] == [
        c.get("device_id") if i != 2 else "whip_pan" for i, c in enumerate(before)
    ]
    assert [c["chosen_by_user"] for c in after] == [False, False, True, False, False, False]


def test_a_null_device_id_is_a_deliberate_hard_cut(
    client: TestClient, editable: str, acme: Actor
) -> None:
    """A cut is a legitimate choice that uses no device — and it starts a new segment.

    `device_id` is absent from the payload rather than null because the route sets
    `response_model_exclude_none`; `role` is what says a cut was chosen.
    """
    before = client.get(storyboard_url(editable), headers=acme.headers).json()["route"]
    target = before[3]

    saved = client.put(
        storyboard_url(editable),
        json={
            "join_choices": [
                {
                    "from_photo": target["from_photo"],
                    "to_photo": target["to_photo"],
                    "device_id": None,
                }
            ]
        },
        headers=acme.headers,
    )

    assert saved.status_code == 200, saved.text
    payload = saved.json()
    cut = payload["route"][3]
    assert cut["role"] == "hard_cut"
    assert "device_id" not in cut  # excluded because it is null: a cut has no device
    assert "occluder" not in cut  # V3: only a HARD_CUT may go uncovered, having nothing between
    assert cut["chosen_by_user"] is True
    # The clip after a cut cannot chain from anything, so the cut opens a segment.
    assert [s["clip_ids"][0] for s in payload["segments"]][1] == cut["clip_id"]


def test_a_choice_must_say_whether_it_is_a_cut(
    client: TestClient, editable: str, acme: Actor
) -> None:
    """An OMITTED `device_id` is not the same as `null`, and the 422 carries `violations`.

    Reading an omission as a cut would give the user a cut they never asked for. The body shape
    matters as much as the status: `openapi.yaml` types this 422 as `ValidationError`.
    """
    from_photo, to_photo = photo_ids(editable, 0, 1)

    refused = client.put(
        storyboard_url(editable),
        json={"join_choices": [{"from_photo": from_photo, "to_photo": to_photo}]},
        headers=acme.headers,
    )

    assert refused.status_code == 422, refused.text
    assert refused.json()["violations"][0]["rule_id"] == "gate_b.join_choice_device_required"


# --- AC-M2-18: every device is selectable, warnings and all --------------- #


def test_the_device_catalogue_is_offered_unfiltered(
    client: TestClient, editable: str, acme: Actor
) -> None:
    """Including the banned rows. A device the screen cannot offer is one the user cannot argue
    with, and filtering here would be this section deciding for them."""
    payload = client.get(storyboard_url(editable), headers=acme.headers).json()

    assert [d["device_id"] for d in payload["devices"]] == [
        d.device_id for d in DEVICE_CATALOGUE
    ]
    banned = [d for d in payload["devices"] if d["banned"]]
    assert [d["device_id"] for d in banned] == ["confetti_particles"]
    assert "POWERPOINT DISSOLVE" in banned[0]["warning"]


def test_a_banned_device_is_selectable_and_comes_back_with_its_objection(
    client: TestClient, editable: str, acme: Actor
) -> None:
    """`confetti_particles` produces the dissolve the owner rejected four times. It is still the
    user's to pick (`AC-M2-18`); what they are owed is the objection with its evidence."""
    target = client.get(storyboard_url(editable), headers=acme.headers).json()["route"][1]

    saved = client.put(
        storyboard_url(editable),
        json={
            "join_choices": [
                {
                    "from_photo": target["from_photo"],
                    "to_photo": target["to_photo"],
                    "device_id": "confetti_particles",
                }
            ]
        },
        headers=acme.headers,
    )

    assert saved.status_code == 200, saved.text
    clip = saved.json()["route"][1]
    assert clip["device_id"] == "confetti_particles"
    assert clip["device_family"] == "particle"
    assert clip["chosen_by_user"] is True
    assert clip["needs_acknowledgement"] is True
    advisory = clip["advisories"][0]
    assert advisory["rule_id"] == "V1"
    assert advisory["overridden"] is False
    # The evidence is the contracts' own sentence, which is what makes the warning arguable.
    assert advisory["evidence"] == "confetti (clip 12), light bloom (clip 16)"
    assert advisory["suggested_repair"]


def test_one_understood_clears_the_gate_without_erasing_the_finding(
    client: TestClient, editable: str, acme: Actor
) -> None:
    """`acknowledged` takes one button and no written justification (2026-08-20).

    The advisory stays on the clip, marked `overridden` — the clip was kept *despite* the
    measurement, and deleting the finding would delete why the decision was needed.
    """
    target = client.get(storyboard_url(editable), headers=acme.headers).json()["route"][1]
    choice = {
        "from_photo": target["from_photo"],
        "to_photo": target["to_photo"],
        "device_id": "confetti_particles",
        "acknowledged": True,
    }

    saved = client.put(
        storyboard_url(editable), json={"join_choices": [choice]}, headers=acme.headers
    )

    assert saved.status_code == 200, saved.text
    clip = saved.json()["route"][1]
    assert clip["needs_acknowledgement"] is False
    assert [(v["rule_id"], v["overridden"]) for v in clip["advisories"]] == [("V1", True)]


def test_an_unknown_device_id_is_refused_rather_than_ignored(
    client: TestClient, editable: str, acme: Actor
) -> None:
    """Ignoring it would leave the user looking at a transition they did not choose."""
    from_photo, to_photo = photo_ids(editable, 0, 1)

    refused = client.put(
        storyboard_url(editable),
        json={
            "join_choices": [
                {"from_photo": from_photo, "to_photo": to_photo, "device_id": "cross_dissolve"}
            ]
        },
        headers=acme.headers,
    )

    assert refused.status_code == 422, refused.text
    violation = refused.json()["violations"][0]
    assert violation["rule_id"] == "gate_b.storyboard_edit"
    assert "cross_dissolve" in violation["message"]


def test_two_choices_for_one_join_are_refused(
    client: TestClient, editable: str, acme: Actor
) -> None:
    """A repeated join is a client bug, not a merge: nothing here may pick a winner."""
    from_photo, to_photo = photo_ids(editable, 0, 1)
    pair = {"from_photo": from_photo, "to_photo": to_photo}

    refused = client.put(
        storyboard_url(editable),
        json={
            "join_choices": [
                {**pair, "device_id": "whip_pan"},
                {**pair, "device_id": None},
            ]
        },
        headers=acme.headers,
    )

    assert refused.status_code == 422, refused.text
    assert "same join" in refused.json()["violations"][0]["message"]


# --- a photo may not silently leave the film ------------------------------ #


@pytest.mark.parametrize(
    ("case", "indexes", "expected"),
    [
        ("unknown", None, "not in the route"),
        ("repeat", (0, 0, 1, 2, 3, 4, 5), "repeats a photo"),
        ("omission", (0, 1, 2, 3, 4, 5), "omits"),
    ],
)
def test_an_order_that_is_not_a_permutation_is_refused(
    case: str,
    indexes: tuple[int, ...] | None,
    expected: str,
    client: TestClient,
    editable: str,
    acme: Actor,
) -> None:
    """None of the three may be repaired by guessing.

    An unknown id means the client and the server disagree about which photos exist; a repeat means
    a photo appears twice; an omission means a photo the user still has selected vanishes from
    their film with nobody saying so. The last is the dangerous one — it is the only failure whose
    silent repair still produces a playable film.
    """
    order = (
        photo_ids(editable, *indexes) if indexes else [*photo_ids(editable, 0), "ast-nope"]
    )

    refused = client.put(
        storyboard_url(editable), json={"photo_order": order}, headers=acme.headers
    )

    assert refused.status_code == 422, refused.text
    violation = refused.json()["violations"][0]
    assert violation["rule_id"] == "gate_b.storyboard_edit"
    assert expected in violation["message"]


def test_a_refused_edit_leaves_the_stored_storyboard_alone(
    client: TestClient, container: Container, editable: str, acme: Actor
) -> None:
    """A 422 must not half-apply. Otherwise a rejected reorder still moved the film."""
    before = client.get(storyboard_url(editable), headers=acme.headers).json()

    refused = client.put(
        storyboard_url(editable),
        json={"photo_order": photo_ids(editable, 0, 1, 2, 3, 4, 5)},
        headers=acme.headers,
    )
    assert refused.status_code == 422, refused.text

    after = client.get(storyboard_url(editable), headers=acme.headers).json()
    assert route_of(after) == route_of(before)


# --- AC-M2-21: the cost is re-quoted from the route the user now has ------ #


class _LongerRouteReplanner:
    """A stub S4 that returns a route one clip longer in duration than it was given.

    Not a straw man: changing a transition genuinely can change what a clip costs, and the
    `LocalReplanner` cannot demonstrate that because it has no planner to re-quantize a duration.
    What is under test is the API's half — that the quote is re-derived from the storyboard the
    re-plan returned, not carried over from the one it replaced.
    """

    def __init__(self, extra_seconds: int = 3) -> None:
        self.extra_seconds = extra_seconds

    def replan(
        self, scope: TenantScope, current: StoryboardRecord, edit: StoryboardEdit
    ) -> StoryboardRecord:
        clips = [
            ClipPlanRecord(
                clip_id=c.clip_id,
                ordinal=c.ordinal,
                duration_s=c.duration_s + (self.extra_seconds if c.ordinal == 0 else 0),
                resolution=c.resolution,
                from_photo=c.from_photo,
                to_photo=c.to_photo,
                role=c.role,
                device_family=c.device_family,
                device_id=c.device_id,
            )
            for c in current.clips
        ]
        return StoryboardRecord(
            project_id=current.project_id,
            tenant_id=current.tenant_id,
            clips=clips,
            segments=current.segments,
            retry_factor=current.retry_factor,
            devices=current.devices,
        )


def test_saving_an_edit_re_quotes_the_film(
    container: Container, seed: Seeder, acme: Actor
) -> None:
    """`AC-M2-21`. A transition can change a clip's duration, and duration is what a clip costs.

    A screen that let the user rearrange the film and kept showing the old ceiling would be quoting
    a film they no longer have — and the ceiling is the number they are asked to agree to.
    """
    container.replanner = _LongerRouteReplanner(extra_seconds=3)
    client = TestClient(create_app(container))
    project = seed.project(acme, status=ProjectStatus.AWAITING_GATE_B)
    seed.storyboard(acme, project.id)
    assert (
        client.get(storyboard_url(project.id), headers=acme.headers).json()["quote"][
            "ceiling_credits"
        ]
        == CEILING_AT_2
    )

    saved = client.put(storyboard_url(project.id), json={}, headers=acme.headers)

    assert saved.status_code == 200, saved.text
    quote = saved.json()["quote"]
    # 8s at 2K is ceil(8 x 1.625) = 13 credits an attempt against the 5s clip's 9, at a cap of 2.
    assert quote["ceiling_credits"] == CEILING_AT_2 + (13 - 9) * 2
    assert quote["per_clip"][0]["credits_per_attempt"] == 13
    assert saved.json()["route"][0]["duration_s"] == 8
    # And the re-quote is what a later read shows, not a figure that lives only in this response.
    assert (
        client.get(storyboard_url(project.id), headers=acme.headers).json()["quote"]
        == quote
    )


# --- AC-M2-06b / AC-M2-22: editing is free, and it closes at approval ----- #


def test_editing_is_classified_free() -> None:
    """`is_paid` raises for an unclassified operation, so this is not a tautology: the operation
    had to be put on one side of the partition deliberately."""
    assert is_paid("editStoryboard") is False


def test_the_whole_edit_works_on_an_empty_account_and_charges_nothing(
    client: TestClient, container: Container, editable: str, acme: Actor
) -> None:
    """No subscription, zero balance (`AC-M2-06b`). Editing is where a user fixes a plan *before*
    they buy it — a paywall here would price the disagreement."""
    assert container.credits.balances(acme.scope).available == 0

    saved = client.put(
        storyboard_url(editable),
        json={
            "photo_order": photo_ids(editable, 6, 5, 4, 3, 2, 1, 0),
            "join_choices": [
                {
                    "from_photo": f"{editable}-ast5",
                    "to_photo": f"{editable}-ast4",
                    "device_id": "confetti_particles",
                    "acknowledged": True,
                }
            ],
        },
        headers=acme.headers,
    )

    assert saved.status_code == 200, saved.text
    balances = container.credits.balances(acme.scope)
    assert (balances.settled, balances.available, balances.open_reservations) == (0, 0, 0)
    assert container.credits.ledger_rows(acme.scope) == []


def test_editing_stops_at_gate_b_approval(
    client: TestClient, container: Container, editable: str, acme: Actor
) -> None:
    """`AC-M2-22`. The approved ceiling was priced from that exact route.

    A free edit afterwards would change the film the user is already committed to buying without
    re-quoting it — the one hole a free write next to a paid gate can open. Rejecting Gate B costs
    nothing, so the way back is not blocked.
    """
    container.gates.put(
        GateApproval(
            id=container.ids.next("gtb"),
            tenant_id=acme.tenant_id,
            project_id=editable,
            gate="b",
            approved=True,
            actor=acme.user_id,
            at=container.clock.now(),
            retry_budget_per_clip=2,
            accept_ceiling_credits=CEILING_AT_2,
        )
    )

    refused = client.put(storyboard_url(editable), json={}, headers=acme.headers)

    assert refused.status_code == 409, refused.text
    # `violations`, not `detail` — every error in this section uses the contract's one shape
    # (`errors.py`). The sentence is unchanged; only the envelope is.
    [violation] = refused.json()["violations"]
    assert violation["rule_id"] == "conflict"
    assert str(CEILING_AT_2) in violation["message"]
    assert "Reject Gate B first" in violation["message"]

    # Rejecting Gate B reopens it, and costs nothing.
    assert client.post(
        storyboard_url(editable),
        json={"reject": True, "reason": "wrong order"},
        headers=acme.headers,
    ).status_code == 200
    assert client.put(storyboard_url(editable), json={}, headers=acme.headers).status_code == 200


# --- tenancy and absence -------------------------------------------------- #


def test_another_tenant_cannot_edit_this_storyboard(
    client: TestClient, editable: str, rival: Actor
) -> None:
    """404, not 403: the existence of another tenant's project is itself not disclosed."""
    refused = client.put(storyboard_url(editable), json={}, headers=rival.headers)

    assert refused.status_code == 404, refused.text


def test_editing_a_project_with_no_storyboard_yet(
    client: TestClient, seed: Seeder, acme: Actor
) -> None:
    """Nothing has been proposed, so there is nothing to edit."""
    project = seed.project(acme, status=ProjectStatus.PLANNING)

    refused = client.put(storyboard_url(project.id), json={}, headers=acme.headers)

    assert refused.status_code == 404, refused.text
    [violation] = refused.json()["violations"]
    assert violation["rule_id"] == "not_found"
    assert "storyboard" in violation["message"]


def test_an_edit_moves_a_planning_project_to_gate_b(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """Same transition `getStoryboard` makes: an edit cannot leave the project sitting in
    `planning` while a person is plainly standing at Gate B."""
    project = seed.project(acme, status=ProjectStatus.PLANNING)
    seed.storyboard(acme, project.id)

    assert client.put(storyboard_url(project.id), json={}, headers=acme.headers).status_code == 200

    stored = container.projects.get(acme.scope, project.id)
    assert stored is not None
    assert stored.status is ProjectStatus.AWAITING_GATE_B


def test_the_edit_is_handed_to_the_planner_with_its_actor(
    client: TestClient, container: Container, editable: str, acme: Actor
) -> None:
    """The API forwards the edit; it does not plan (`docs/08 §3`). The actor travels with it so a
    route the user chose is attributable later, the same as a gate override."""
    from_photo, to_photo = photo_ids(editable, 0, 1)

    client.put(
        storyboard_url(editable),
        json={
            "photo_order": photo_ids(editable, 0, 1, 2, 3, 4, 5, 6),
            "join_choices": [
                {"from_photo": from_photo, "to_photo": to_photo, "device_id": None}
            ],
        },
        headers=acme.headers,
    )

    edits = container.replanner.edits  # type: ignore[attr-defined]
    assert len(edits) == 1
    assert edits[0].actor == acme.user_id
    assert edits[0].project_id == editable
    assert edits[0].photo_order == photo_ids(editable, 0, 1, 2, 3, 4, 5, 6)
    assert edits[0].join_choices[0].device_id is None
    assert edits[0].join_choices[0].acknowledged is False


# --- the stand-in planner's own guards ------------------------------------ #
#
# Reached directly rather than over HTTP: both cover a route the *planner* handed over in a shape
# the editor cannot honour, which no client request can produce.


def test_a_route_whose_photos_are_not_distinct_is_refused_not_shortened() -> None:
    """The one way an edit could silently drop clips, closed.

    A route that visits `ast0` twice has fewer distinct photos than joins, so an order naming each
    once asks for fewer joins than there are clips. Dealing the rows out anyway would return a
    shorter film and call it the user's edit.
    """
    record = StoryboardRecord(
        project_id="prj1",
        tenant_id="ten1",
        clips=[
            ClipPlanRecord(clip_id=f"clip{i:02d}", ordinal=i, duration_s=5, from_photo=a, to_photo=b)
            for i, (a, b) in enumerate([("ast0", "ast1"), ("ast1", "ast0"), ("ast0", "ast2")])
        ],
    )

    with pytest.raises(ValueError, match="cannot change"):
        LocalReplanner().replan(
            TenantScope(tenant_id="ten1"),
            record,
            StoryboardEdit(
                tenant_id="ten1",
                project_id="prj1",
                actor="usr1",
                photo_order=["ast0", "ast1", "ast2"],
            ),
        )


def test_reverting_a_cut_on_the_first_clip_restores_the_opener_role() -> None:
    """A role is derived, not defaulted. The first clip of a film is an OPENER, and mislabelling it
    as `body` would change how S5 compiles it."""
    record = StoryboardRecord(
        project_id="prj1",
        tenant_id="ten1",
        clips=[
            ClipPlanRecord(
                clip_id="clip00",
                ordinal=0,
                duration_s=5,
                from_photo="ast0",
                to_photo="ast1",
                role="hard_cut",
            ),
            ClipPlanRecord(
                clip_id="clip01", ordinal=1, duration_s=5, from_photo="ast1", to_photo="ast2",
                role="hard_cut",
            ),
        ],
        devices=list(DEVICE_CATALOGUE),
    )
    edit = StoryboardEdit(
        tenant_id="ten1",
        project_id="prj1",
        actor="usr1",
        join_choices=[
            JoinChoiceRecord(from_photo="ast0", to_photo="ast1", device_id="whip_pan"),
            JoinChoiceRecord(from_photo="ast1", to_photo="ast2", device_id="whip_pan"),
        ],
    )

    replanned = LocalReplanner().replan(TenantScope(tenant_id="ten1"), record, edit)

    assert [c.role for c in replanned.clips] == ["opener", "body"]
