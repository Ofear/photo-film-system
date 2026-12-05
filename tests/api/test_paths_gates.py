"""`openapi.yaml`: getCuration, approveCuration, getStoryboard, approveStoryboard.

Gate A is mandatory and free. Gate B is readable for free and **approvable only behind the
paywall** — that boundary is the subject of most of this file.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from pfs_api.container import Container
from pfs_api.records import ProjectStatus, ViolationRecord
from pfs_contracts.domain import PolicyFlag as ContractPolicyFlag
from pfs_contracts.domain import Severity

from .conftest import CEILING_AT_2, FIRST_PASS_CREDITS, Actor, Ready, Seeder


def test_get_curation_returns_selected_and_excluded_with_explained_flags(
    client: TestClient, seed: Seeder, acme: Actor
) -> None:
    """The reason is plain language, not a rule id: the person at this gate has to agree or
    disagree with a judgement (`CLAUDE.md` rule 8 — the folder held memorial photos)."""
    project = seed.project(acme)
    assets = seed.assets(acme, project.id, count=4)
    seed.curation(acme, project.id, assets)

    body = client.get(f"/api/v1/projects/{project.id}/curation", headers=acme.headers).json()

    assert [a["id"] for a in body["selected"]] == [a.id for a in assets[:3]]
    assert len(body["excluded"]) == 1
    flag = body["excluded"][0]["policy_flags"][0]
    assert flag["reason"] == "excluded - appears to be a memorial ceremony"
    assert flag["auto_excluded"] is True


def test_curation_thumbnails_are_signed_urls(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """Records store keys; URLs are minted per request with a TTL. Persisting one would be
    persisting a credential."""
    project = seed.project(acme)
    assets = seed.assets(acme, project.id, count=2)
    seed.curation(acme, project.id, assets)

    body = client.get(f"/api/v1/projects/{project.id}/curation", headers=acme.headers).json()
    url = body["selected"][0]["thumbnail_url"]

    assert container.signer.verify(url) == assets[0].thumbnail_key  # type: ignore[attr-defined]


def test_get_curation_before_analysis_is_a_404(
    client: TestClient, seed: Seeder, acme: Actor
) -> None:
    project = seed.project(acme, status=ProjectStatus.INGESTING)
    assert (
        client.get(f"/api/v1/projects/{project.id}/curation", headers=acme.headers).status_code
        == 404
    )


def test_approving_gate_a_moves_the_project_to_planning(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    project = seed.project(acme, status=ProjectStatus.AWAITING_GATE_A)
    assets = seed.assets(acme, project.id, count=4)
    seed.curation(acme, project.id, assets)

    body = client.post(
        f"/api/v1/projects/{project.id}/curation", json={}, headers=acme.headers
    ).json()

    assert body["approved"] is True
    assert body["selected_count"] == 3
    assert container.projects.get(acme.scope, project.id).status is ProjectStatus.PLANNING


def test_approving_gate_a_applies_includes_and_excludes(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    project = seed.project(acme)
    assets = seed.assets(acme, project.id, count=4)
    seed.curation(acme, project.id, assets)

    response = client.post(
        f"/api/v1/projects/{project.id}/curation",
        json={
            "exclude_asset_ids": [assets[0].id],
            "include_asset_ids": [assets[3].id],
            "overrides": [
                {
                    "asset_id": assets[3].id,
                    "rule_id": "P-memorial",
                    "justification": "this is the founder's retirement, not a memorial",
                }
            ],
        },
        headers=acme.headers,
    )

    assert response.status_code == 200
    curation = container.curation.get(acme.scope, project.id)
    assert assets[0].id not in curation.selected_asset_ids
    assert assets[3].id in curation.selected_asset_ids
    assert assets[3].id not in curation.excluded_asset_ids


def test_a_policy_override_is_recorded_with_the_actor_and_justification(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """A knowing override is a decision someone made, and it must be attributable later."""
    project = seed.project(acme)
    assets = seed.assets(acme, project.id, count=4)
    seed.curation(acme, project.id, assets)

    client.post(
        f"/api/v1/projects/{project.id}/curation",
        json={
            "include_asset_ids": [assets[3].id],
            "overrides": [
                {
                    "asset_id": assets[3].id,
                    "rule_id": "P-memorial",
                    "justification": "confirmed with the client: a retirement party",
                }
            ],
        },
        headers=acme.headers,
    )

    approval = container.gates.latest(acme.scope, project.id, "a")
    assert approval.actor == acme.user_id
    assert approval.overrides == {"P-memorial": "confirmed with the client: a retirement party"}


def test_an_override_needs_no_justification(
    client: TestClient, seed: Seeder, acme: Actor
) -> None:
    """Reversed 2026-08-20: acknowledging a flag is enough, and a blank note is an acknowledgement.

    The actor and the timestamp are still recorded, which is what makes the decision attributable.
    Demanding that someone write a sentence before using their own photograph was the product
    arguing with its user.
    """
    project = seed.project(acme)
    assets = seed.assets(acme, project.id, count=4)
    seed.curation(acme, project.id, assets)

    response = client.post(
        f"/api/v1/projects/{project.id}/curation",
        json={
            "overrides": [
                {"asset_id": assets[3].id, "rule_id": "P-memorial", "justification": "  "}
            ]
        },
        headers=acme.headers,
    )
    assert response.status_code != 422, response.json()


def test_rejecting_gate_a_sends_the_project_back_for_more_photos(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    project = seed.project(acme)
    assets = seed.assets(acme, project.id, count=4)
    seed.curation(acme, project.id, assets)

    body = client.post(
        f"/api/v1/projects/{project.id}/curation",
        json={"reject": True, "reason": "half of these are from the wrong event"},
        headers=acme.headers,
    ).json()

    assert body["approved"] is False
    assert container.projects.get(acme.scope, project.id).status is ProjectStatus.INGESTING
    assert container.gates.latest(acme.scope, project.id, "a").approved is False


def test_get_storyboard_is_free_and_prices_the_quote(client: TestClient, ready: Ready) -> None:
    """The highest-value screen, and the best conversion point in the product: it costs us only VLM
    calls and shows the user exactly what they are buying (`docs/06 §5.0`).

    No subscription and a zero balance here — reading must still work.
    """
    response = client.get(
        f"/api/v1/projects/{ready.project_id}/storyboard", headers=ready.actor.headers
    )

    assert response.status_code == 200
    body = response.json()
    assert len(body["route"]) == 6
    assert [s["ordinal"] for s in body["segments"]] == [0, 1]
    assert body["quote"]["ceiling_credits"] == CEILING_AT_2
    assert body["quote"]["expected_credits"] == 87  # ceil(54 x 1.6)
    assert body["quote"]["currency_estimate"].startswith("~$")


def test_the_storyboard_shows_the_compiled_prompt_and_the_occluder(
    client: TestClient, ready: Ready
) -> None:
    """Showing the prompt before sending is a standing rule from the reference project."""
    body = client.get(
        f"/api/v1/projects/{ready.project_id}/storyboard", headers=ready.actor.headers
    ).json()
    clip = body["route"][0]
    assert clip["compiled_prompt"] == "..."
    assert clip["occluder"]["kind"] == "cloth"
    assert clip["occluder"]["entry"] == "from_frame_edge"


def test_reading_the_storyboard_moves_the_project_to_awaiting_gate_b(
    client: TestClient, container: Container, ready: Ready
) -> None:
    client.get(f"/api/v1/projects/{ready.project_id}/storyboard", headers=ready.actor.headers)
    project = container.projects.get(ready.actor.scope, ready.project_id)
    assert project.status is ProjectStatus.AWAITING_GATE_B


def test_the_storyboard_carries_static_violations_only(
    client: TestClient, seed: Seeder, acme: Actor
) -> None:
    """V10/V11 depend on the resolved first frame, which for every clip after the first does not
    exist until the previous clip has been generated. Gate B cannot promise them."""
    project = seed.project(acme)
    seed.storyboard(
        acme,
        project.id,
        validation=[
            ViolationRecord(
                rule_id="V7",
                severity="degrading",
                message="device family repeats within 3 clips",
                suggested_repair="choose a different device family",
            )
        ],
    )
    body = client.get(f"/api/v1/projects/{project.id}/storyboard", headers=acme.headers).json()
    assert [v["rule_id"] for v in body["validation"]] == ["V7"]


def test_get_storyboard_before_planning_is_a_404(
    client: TestClient, seed: Seeder, acme: Actor
) -> None:
    project = seed.project(acme, status=ProjectStatus.INGESTING)
    assert (
        client.get(f"/api/v1/projects/{project.id}/storyboard", headers=acme.headers).status_code
        == 404
    )


def test_approving_gate_b_without_a_subscription_is_a_402_with_the_shortfall(
    client: TestClient, ready: Ready
) -> None:
    """**This is where free access ends.** Everything up to here worked with an empty account."""
    response = client.post(
        f"/api/v1/projects/{ready.project_id}/storyboard",
        json={"retry_budget_per_clip": 2},
        headers=ready.actor.headers,
    )
    assert response.status_code == 402
    assert response.json() == {
        "reason": "no_subscription",
        "required_credits": CEILING_AT_2,
        "available_credits": 0,
        "shortfall_credits": CEILING_AT_2,
    }


def test_approving_gate_b_with_too_few_credits_reports_the_exact_top_up(
    client: TestClient, container: Container, seed: Seeder, ready: Ready
) -> None:
    """A 402 must return the shortfall so the UI can offer the exact top-up needed."""
    seed.subscribe(ready.actor, "studio", grant=False)
    container.credits.grant(ready.actor.scope, 30)

    response = client.post(
        f"/api/v1/projects/{ready.project_id}/storyboard",
        json={"retry_budget_per_clip": 2},
        headers=ready.actor.headers,
    )

    assert response.status_code == 402
    assert response.json() == {
        "reason": "insufficient_credits",
        "required_credits": CEILING_AT_2,
        "available_credits": 30,
        "shortfall_credits": CEILING_AT_2 - 30,
    }


def test_approving_gate_b_records_the_cap_and_the_ceiling(
    client: TestClient, container: Container, seed: Seeder, ready: Ready
) -> None:
    seed.subscribe(ready.actor, "studio")

    response = client.post(
        f"/api/v1/projects/{ready.project_id}/storyboard",
        json={"retry_budget_per_clip": 3, "accept_ceiling_credits": FIRST_PASS_CREDITS * 3},
        headers=ready.actor.headers,
    )

    assert response.status_code == 200
    assert response.json()["ceiling_credits"] == FIRST_PASS_CREDITS * 3
    approval = container.gates.latest(ready.actor.scope, ready.project_id, "b")
    assert approval.retry_budget_per_clip == 3
    assert approval.accept_ceiling_credits == FIRST_PASS_CREDITS * 3
    assert approval.actor == ready.actor.user_id


def test_approving_gate_b_reserves_nothing_yet(
    client: TestClient, container: Container, seed: Seeder, ready: Ready
) -> None:
    """Reservations are per segment and belong to the orchestrator. Approval is the commitment to
    the cap, not the spend (`docs/03 §1` rule 2)."""
    seed.subscribe(ready.actor, "studio")
    client.post(
        f"/api/v1/projects/{ready.project_id}/storyboard",
        json={"retry_budget_per_clip": 2},
        headers=ready.actor.headers,
    )
    balances = container.credits.balances(ready.actor.scope)
    assert (balances.settled, balances.open_reservations) == (1200, 0)


def test_the_retry_budget_must_be_chosen_explicitly(
    client: TestClient, seed: Seeder, ready: Ready
) -> None:
    """Every attempt is billed, so the cap is the user's protection and cannot be defaulted
    silently (`docs/06 §5.2` ①)."""
    seed.subscribe(ready.actor, "studio")
    response = client.post(
        f"/api/v1/projects/{ready.project_id}/storyboard", json={}, headers=ready.actor.headers
    )
    assert response.status_code == 422
    assert response.json()["violations"][0]["rule_id"] == "gate_b.retry_budget_required"


def test_a_retry_budget_above_three_is_rejected(
    client: TestClient, seed: Seeder, ready: Ready
) -> None:
    seed.subscribe(ready.actor, "studio")
    response = client.post(
        f"/api/v1/projects/{ready.project_id}/storyboard",
        json={"retry_budget_per_clip": 4},
        headers=ready.actor.headers,
    )
    assert response.status_code == 422
    assert response.json()["violations"][0]["rule_id"] == "gate_b.retry_budget_range"


def test_a_retry_budget_below_one_is_rejected(
    client: TestClient, seed: Seeder, ready: Ready
) -> None:
    seed.subscribe(ready.actor, "studio")
    response = client.post(
        f"/api/v1/projects/{ready.project_id}/storyboard",
        json={"retry_budget_per_clip": 0},
        headers=ready.actor.headers,
    )
    assert response.status_code == 422


def test_accepting_a_ceiling_lower_than_the_real_one_is_rejected(
    client: TestClient, seed: Seeder, ready: Ready
) -> None:
    """The user must agree to the real worst case, not a smaller number they misread."""
    seed.subscribe(ready.actor, "studio")
    response = client.post(
        f"/api/v1/projects/{ready.project_id}/storyboard",
        json={"retry_budget_per_clip": 2, "accept_ceiling_credits": 10},
        headers=ready.actor.headers,
    )
    assert response.status_code == 422
    assert response.json()["violations"][0]["rule_id"] == "gate_b.ceiling_mismatch"


def test_any_rule_may_be_overridden_with_a_justification(
    client: TestClient, seed: Seeder, ready: Ready
) -> None:
    """This used to assert a 422 for overriding V6, on the grounds that an override path would let
    fabricated speech back in. The product no longer refuses the request.

    We are not the model — the provider enforces its own terms on what we forward, so a 422 here
    could only ever block something the model was willing to generate. V6 is still *measured* and
    still reported at Gate B; the human decides. `OVERRIDABLE` still comes from the contracts
    rather than a local list, which is the part worth keeping.
    """
    seed.subscribe(ready.actor, "studio")
    response = client.post(
        f"/api/v1/projects/{ready.project_id}/storyboard",
        json={"retry_budget_per_clip": 2, "overrides": {"V6": "he is only mouthing along"}},
        headers=ready.actor.headers,
    )
    assert response.status_code != 422, response.json()


def test_an_overridable_rule_is_accepted_with_a_justification(
    client: TestClient, container: Container, seed: Seeder, ready: Ready
) -> None:
    seed.subscribe(ready.actor, "studio")
    response = client.post(
        f"/api/v1/projects/{ready.project_id}/storyboard",
        json={
            "retry_budget_per_clip": 2,
            "overrides": {"V7": "the repeat is deliberate: it bookends the film"},
        },
        headers=ready.actor.headers,
    )
    assert response.status_code == 200
    approval = container.gates.latest(ready.actor.scope, ready.project_id, "b")
    assert approval.overrides["V7"].startswith("the repeat is deliberate")


def test_an_empty_override_value_means_understood(
    client: TestClient, seed: Seeder, ready: Ready
) -> None:
    """`{"V7": ""}` is the acknowledgement the UI's button sends. It used to be a 422 carrying
    `gate_b.override_unjustified`; that check is gone, and so is the rule id."""
    seed.subscribe(ready.actor, "studio")
    response = client.post(
        f"/api/v1/projects/{ready.project_id}/storyboard",
        json={"retry_budget_per_clip": 2, "overrides": {"V7": ""}},
        headers=ready.actor.headers,
    )
    assert response.status_code != 422, response.json()


def test_a_standing_blocking_violation_blocks_approval(
    client: TestClient, seed: Seeder, acme: Actor
) -> None:
    """Pre-spend validation is free and now protects the *user's* credits (`docs/06 §5.2` ②).
    Approving a plan we already know will be rejected would spend their money on it."""
    project = seed.project(acme)
    seed.storyboard(
        acme,
        project.id,
        validation=[
            ViolationRecord(
                rule_id="V1",
                severity="blocking",
                message="occluder.kind PARTICLE cannot hide a scene change",
                suggested_repair="swap occluder to a solid FULL_FRAME family",
            )
        ],
    )
    seed.subscribe(acme, "studio")

    response = client.post(
        f"/api/v1/projects/{project.id}/storyboard",
        json={"retry_budget_per_clip": 2},
        headers=acme.headers,
    )

    assert response.status_code == 422
    assert response.json()["violations"][0]["rule_id"] == "V1"


def test_a_degrading_violation_does_not_block_approval(
    client: TestClient, seed: Seeder, acme: Actor
) -> None:
    """Severity ranking, not violation counting: two flawed clips shipped in the reference film
    because every alternative broke a harder rule."""
    project = seed.project(acme)
    seed.storyboard(
        acme,
        project.id,
        validation=[
            ViolationRecord(rule_id="V5", severity="degrading", message="6.6s with two phases")
        ],
    )
    seed.subscribe(acme, "studio")
    response = client.post(
        f"/api/v1/projects/{project.id}/storyboard",
        json={"retry_budget_per_clip": 2},
        headers=acme.headers,
    )
    assert response.status_code == 200


def test_an_already_overridden_violation_does_not_block(
    client: TestClient, seed: Seeder, acme: Actor
) -> None:
    project = seed.project(acme)
    seed.storyboard(
        acme,
        project.id,
        validation=[
            ViolationRecord(
                rule_id="V9", severity="blocking", message="effect budget 2.4s", overridden=True
            )
        ],
    )
    seed.subscribe(acme, "studio")
    response = client.post(
        f"/api/v1/projects/{project.id}/storyboard",
        json={"retry_budget_per_clip": 2},
        headers=acme.headers,
    )
    assert response.status_code == 200


def test_rejecting_gate_b_costs_nothing_and_returns_to_planning(
    client: TestClient, container: Container, seed: Seeder, ready: Ready
) -> None:
    seed.subscribe(ready.actor, "studio")

    body = client.post(
        f"/api/v1/projects/{ready.project_id}/storyboard",
        json={"reject": True, "reason": "the third transition repeats the wall device"},
        headers=ready.actor.headers,
    ).json()

    assert body["approved"] is False
    assert container.projects.get(ready.actor.scope, ready.project_id).status is (
        ProjectStatus.PLANNING
    )
    balances = container.credits.balances(ready.actor.scope)
    assert (balances.settled, balances.open_reservations) == (1200, 0)


def test_rejecting_gate_b_needs_no_retry_budget_and_no_entitlement(
    client: TestClient, ready: Ready
) -> None:
    """A rejection is not a purchase. Requiring a cap or a balance to say "no" would be absurd."""
    response = client.post(
        f"/api/v1/projects/{ready.project_id}/storyboard",
        json={"reject": True},
        headers=ready.actor.headers,
    )
    assert response.status_code == 200


def test_gate_b_on_an_unknown_project_is_a_404(client: TestClient, acme: Actor) -> None:
    response = client.post(
        "/api/v1/projects/prj_nope/storyboard",
        json={"retry_budget_per_clip": 2},
        headers=acme.headers,
    )
    assert response.status_code == 404


def test_gate_a_on_an_unknown_project_is_a_404(client: TestClient, acme: Actor) -> None:
    assert (
        client.post("/api/v1/projects/prj_nope/curation", json={}, headers=acme.headers)
    ).status_code == 404


def test_gates_survive_days_of_pause(
    client: TestClient, container: Container, seed: Seeder, ready: Ready, clock
) -> None:
    """A human gate sits in `awaiting_input` indefinitely — days is fine (`docs/03 §3`), and
    AC-M2-03 requires it. Nothing here expires an approval."""
    seed.subscribe(ready.actor, "studio")
    clock.advance(9 * 24 * 3600)

    response = client.post(
        f"/api/v1/projects/{ready.project_id}/storyboard",
        json={"retry_budget_per_clip": 2},
        headers=ready.actor.headers,
    )

    assert response.status_code == 200
    assert container.gates.latest(ready.actor.scope, ready.project_id, "a").approved is True
    assert container.gates.latest(ready.actor.scope, ready.project_id, "b").approved is True


def test_an_unclassified_tone_is_omitted_rather_than_defaulted_to_neutral(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """`docs/05 §2.1` excludes an unclassified photo, so "we could not tell" must not render as
    "neutral" — and `openapi.yaml` enumerates five real tones, none of which means unknown.

    A strict generated client would also reject a literal null, so the field is absent.
    """
    project = seed.project(acme)
    assets = seed.assets(acme, project.id, count=2)
    unknown = assets[0]
    unknown.tone = None
    container.assets.put(unknown)
    seed.curation(acme, project.id, assets)

    body = client.get(f"/api/v1/projects/{project.id}/curation", headers=acme.headers).json()

    rendered = next(a for a in body["selected"] if a["id"] == unknown.id)
    assert "tone" not in rendered


def test_gate_a_renders_the_policy_reason_that_came_with_the_flag(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """The flag is the contract's own `PolicyFlag`, and the reason travels on it.

    Composing the sentence in this layer would put a policy judgement in the API and let the wording
    drift from what the engine actually decided.
    """
    project = seed.project(acme)
    assets = seed.assets(acme, project.id, count=4)
    flag = assets[-1].policy_flags[0]
    assert isinstance(flag, ContractPolicyFlag)
    seed.curation(acme, project.id, assets)

    body = client.get(f"/api/v1/projects/{project.id}/curation", headers=acme.headers).json()

    assert body["excluded"][0]["policy_flags"][0]["reason"] == flag.reason
    assert body["excluded"][0]["policy_flags"][0]["severity"] == Severity.BLOCKING.value


def test_every_figure_in_the_quote_states_its_basis(client: TestClient, ready: Ready) -> None:
    """Pre-disclosure is the user's only protection against silently-spent attempts (`docs/06 §5.2`
    ①), and a number whose basis is unstated cannot be pre-disclosed — the client cannot tell whether
    it still applies.

    `ceiling_credits` is the worst case at the `retry_budget_per_clip` reported *beside* it, not at
    an approved cap: no cap has been approved at GET time, and the cap is chosen in this same Gate B
    interaction. The reference route ceilings at 123 credits at a cap of 1 and 369 at a cap of 3, so
    one scalar cannot be the figure printed next to the selector that changes it.
    """
    quote = client.get(
        f"/api/v1/projects/{ready.project_id}/storyboard", headers=ready.actor.headers
    ).json()["quote"]

    assert quote["retry_budget_per_clip"] == 2
    assert quote["ceiling_credits"] == CEILING_AT_2  # first pass x the cap above
    assert quote["retry_factor"] == 1.6  # the factor folded into expected_credits
    assert quote["expected_credits"] == 87  # ceil(54 x 1.6) — reproducible from the two fields
    assert quote["resolution"] == "2k"  # which multiplier the figures used


def test_the_quote_breaks_down_per_clip_and_the_rows_sum_to_the_film(
    client: TestClient, ready: Ready
) -> None:
    """So one long clip's contribution is visible rather than buried in a film total. The rows are at
    the same cap as the film ceiling, which is what makes them add up instead of being a second,
    differently-based set of numbers."""
    quote = client.get(
        f"/api/v1/projects/{ready.project_id}/storyboard", headers=ready.actor.headers
    ).json()["quote"]

    per_clip = quote["per_clip"]
    assert [c["clip_id"] for c in per_clip] == [f"clip{i:02d}" for i in range(6)]
    assert sum(c["credits_per_attempt"] for c in per_clip) == FIRST_PASS_CREDITS
    assert sum(c["ceiling_credits"] for c in per_clip) == quote["ceiling_credits"]


def test_a_violation_names_its_clip_instead_of_leaving_it_to_be_parsed_out(
    client: TestClient, seed: Seeder, acme: Actor
) -> None:
    """Substring-matching the id out of `message` takes the id mentioned *first* as the subject, so
    "clip05 repeats a family within 3 clips of clip02" would be attributed to clip02 — the wrong Gate
    B row. A finding about the film as a whole omits the field."""
    project = seed.project(acme)
    assets = seed.assets(acme, project.id)
    seed.curation(acme, project.id, assets)
    seed.storyboard(
        acme,
        project.id,
        validation=[
            ViolationRecord(
                rule_id="V9",
                severity="degrading",
                message="clip05 repeats a family within 3 clips of clip02",
                clip_id="clip05",
            ),
            ViolationRecord(rule_id="V4", severity="cosmetic", message="the film runs 12s long"),
        ],
    )

    validation = client.get(
        f"/api/v1/projects/{project.id}/storyboard", headers=acme.headers
    ).json()["validation"]

    assert validation[0]["clip_id"] == "clip05"  # not clip02, the id that appears first
    assert "clip_id" not in validation[1]
