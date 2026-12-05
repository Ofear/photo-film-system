"""Idempotency keys, and the `mutation_token` rule of `docs/01 §5`.

The rule the whole repair loop depends on: a QC-driven retry with an identical prompt must MISS
the cache. Miss it and the loop returns the same rejected clip forever.
"""

from __future__ import annotations

import pytest

from pfs_orchestrator.keys import (
    CONFIG_VERSION,
    artifact_hash,
    mutation_token,
    spec_hash,
    step_key,
)
from pfs_orchestrator.simulation import build_film_plan, build_transition_spec
from pfs_orchestrator.state import PAID_STAGES, Stage


def a_spec():
    return build_transition_spec(build_film_plan(clips=2, segments=1).clips[0])


# --------------------------------------------------------------------------- #
# mutation_token
# --------------------------------------------------------------------------- #


def test_token_is_the_attempt_number():
    assert mutation_token(1) == "a1"
    assert mutation_token(2) == "a2"


def test_token_records_which_rules_were_repaired_not_just_how_many():
    """`docs/07 §5` correlates a device family's pass rate with the repairs it needed, so the
    key has to say *why* it changed."""
    assert mutation_token(2, ["V10"]) == "a2+V10"
    assert mutation_token(3, ["V10", "V5"]) == "a3+V10+V5"


def test_repair_order_is_part_of_the_token():
    assert mutation_token(2, ["V10", "V5"]) != mutation_token(2, ["V5", "V10"])


def test_attempt_is_one_based():
    with pytest.raises(ValueError, match="1-based"):
        mutation_token(0)


# --------------------------------------------------------------------------- #
# step_key
# --------------------------------------------------------------------------- #


def test_deterministic_stage_key_is_stable_across_calls():
    first = step_key(Stage.ANCHORS, input_hashes=("a", "b"), params={"ratio": "16x9"})
    second = step_key(Stage.ANCHORS, input_hashes=("b", "a"), params={"ratio": "16x9"})
    assert first == second  # input order must not matter


def test_changing_any_component_changes_the_key():
    base = dict(input_hashes=("a",), params={"ratio": "16x9"})
    key = step_key(Stage.ANCHORS, **base)
    assert step_key(Stage.ANCHORS, input_hashes=("a2",), params={"ratio": "16x9"}) != key
    assert step_key(Stage.ANCHORS, input_hashes=("a",), params={"ratio": "9x16"}) != key
    assert step_key(Stage.CURATE, **base) != key
    assert step_key(Stage.ANCHORS, **base, config_version=CONFIG_VERSION + "x") != key


def test_a_paid_stage_refuses_to_be_keyed_without_a_mutation_token():
    """The guard that makes the repair loop possible. Without it a retry of an unchanged
    prompt hashes identically and the cache returns the rejected take."""
    with pytest.raises(ValueError, match="non-deterministic and paid"):
        step_key(Stage.GENERATE, input_hashes=("a",))


def test_a_deterministic_stage_refuses_a_mutation_token():
    """The other half: a token on a deterministic stage would miss on every re-run and destroy
    the cheap-iteration property that makes development on a real project affordable."""
    with pytest.raises(ValueError, match="deterministic"):
        step_key(Stage.ANCHORS, input_hashes=("a",), mutation="a1")


def test_qc_retry_with_an_identical_prompt_gets_a_different_key():
    spec = a_spec()
    common = dict(
        input_hashes=(spec_hash(spec), artifact_hash("first"), artifact_hash("last")),
        params={"resolution": "2K", "duration_s": 5},
    )
    attempt_1 = step_key(Stage.GENERATE, **common, mutation=mutation_token(1))
    attempt_2 = step_key(Stage.GENERATE, **common, mutation=mutation_token(2))
    assert attempt_1 != attempt_2, (
        "an identical prompt on attempt 2 must not reuse attempt 1's key, or the repair loop "
        "returns the same rejected clip forever"
    )


def test_a_repair_changes_the_key_even_at_the_same_attempt_number():
    spec = a_spec()
    common = dict(input_hashes=(spec_hash(spec),), params={})
    assert step_key(Stage.GENERATE, **common, mutation=mutation_token(2)) != step_key(
        Stage.GENERATE, **common, mutation=mutation_token(2, ["V10"])
    )


def test_paid_stages_are_exactly_generation():
    """Generation is the only non-deterministic stage. If another one joins it, `step_key`'s
    guard has to be extended along with this assertion."""
    assert sorted(PAID_STAGES) == [Stage.GENERATE]


# --------------------------------------------------------------------------- #
# artifact / spec hashing
# --------------------------------------------------------------------------- #


def test_spec_hash_tracks_the_creative_intent():
    plan = build_film_plan(clips=2, segments=1)
    one, two = plan.clips
    assert spec_hash(build_transition_spec(one)) == spec_hash(build_transition_spec(one))
    assert spec_hash(build_transition_spec(one)) != spec_hash(build_transition_spec(two))


def test_artifact_hash_does_not_collide_on_concatenation():
    assert artifact_hash(["ab", "c"]) != artifact_hash(["a", "bc"])
