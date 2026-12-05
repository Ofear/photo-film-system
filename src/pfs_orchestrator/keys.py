"""Idempotency keys, and the one subtlety that breaks the repair loop if it is missed.

`docs/01 §5`:

    step_key = H(stage, config_version, input_artifact_hashes, params)

Re-running a job re-uses everything unchanged and recomputes from the first changed step
onward. For the eleven deterministic stages that is the whole story.

**Video generation is not deterministic**, so an input-hash cache is only valid for
*accepted* outputs:

  * cache hit on an accepted generation  ⇒ reuse. Correct, and free.
  * a QC-driven retry with an IDENTICAL prompt must MISS ⇒ the key carries a
    `mutation_token` (the attempt counter plus whatever the repair ladder changed).

Get that wrong and the repair loop returns the same rejected clip forever — the prompt did
not change, so the hash does not change, so the cache serves back the take QC just
rejected, which QC rejects again, until the attempt cap escalates a clip that was never
actually regenerated. The `mutation_token` is the only thing standing between the repair
ladder and that loop, which is why it is a required argument here rather than an optional
one with a `None` default.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Sequence
from typing import Any

from pfs_contracts.domain.spec import TransitionSpec

from .state import PAID_STAGES, Stage

#: Bumped when a stage's own logic changes in a way that invalidates prior outputs. Part of
#: every key so a code change is a cache miss rather than a stale artifact.
CONFIG_VERSION = "1"


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _digest(*parts: str) -> str:
    h = hashlib.sha256()
    for part in parts:
        h.update(part.encode())
        h.update(b"\x1f")  # unit separator: ("ab","c") must not collide with ("a","bc")
    return h.hexdigest()


def mutation_token(attempt: int, repairs: Sequence[str] = ()) -> str:
    """The cache-busting component of a generation's key (`docs/01 §5`).

    Two independent sources of mutation, both required:

    * `attempt` — a plain retry of an identical prompt. Non-determinism means attempt 2 is a
      genuinely different roll of the dice, so it must not reuse attempt 1's output.
    * `repairs` — the rule ids the repair ladder acted on, in order. Recorded as well as
      counted so the key says *why* it changed and BI can correlate a device family's pass
      rate with the repairs it needed (`docs/07 §5`).

    >>> mutation_token(1)
    'a1'
    >>> mutation_token(2, ["V10"])
    'a2+V10'
    """
    if attempt < 1:
        raise ValueError(f"attempt is 1-based; got {attempt}")
    suffix = "".join(f"+{r}" for r in repairs)
    return f"a{attempt}{suffix}"


def artifact_hash(payload: Any) -> str:
    """Hash of an input artifact's identity — a storage key, a spec, a list of either."""
    return _digest("artifact", _canonical(payload))[:32]


def spec_hash(spec: TransitionSpec) -> str:
    """Hash of the creative intent. Two specs that would compile to the same prompt hash the
    same; a repair that rewrites a prop entry does not."""
    return _digest("spec", _canonical(spec.model_dump(mode="json")))[:32]


def step_key(
    stage: Stage,
    *,
    input_hashes: Iterable[str] = (),
    params: dict[str, Any] | None = None,
    mutation: str | None = None,
    config_version: str = CONFIG_VERSION,
) -> str:
    """`H(stage, config_version, input_artifact_hashes, params)`, plus `mutation` where the
    stage is non-deterministic.

    `mutation` is REQUIRED for every stage in `PAID_STAGES` and REJECTED for the rest. Both
    halves matter: without it a repair retry silently reuses a rejected take, and with it on
    a deterministic stage every re-run misses the cache and the cheap-iteration property
    that makes development on a real project affordable is gone.
    """
    if stage in PAID_STAGES and not mutation:
        raise ValueError(
            f"stage {stage.value!r} is non-deterministic and paid: a mutation_token is "
            "required, or a QC retry with an unchanged prompt will hit the cache and "
            "return the take QC just rejected"
        )
    if stage not in PAID_STAGES and mutation:
        raise ValueError(
            f"stage {stage.value!r} is deterministic; a mutation_token would defeat the "
            "input-hash cache for no benefit"
        )
    ordered = sorted(input_hashes)
    return _digest(
        stage.value,
        config_version,
        _canonical(ordered),
        _canonical(params or {}),
        mutation or "",
    )


__all__ = [
    "CONFIG_VERSION",
    "artifact_hash",
    "mutation_token",
    "spec_hash",
    "step_key",
]
