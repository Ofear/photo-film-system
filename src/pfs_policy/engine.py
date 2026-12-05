"""The policy engine — one object the rest of the system asks for verdicts.

Every constructor argument that could carry tenant intent is guarded before it is read, and
none of them can reach an invariant. The engine has no `invariants` parameter, no
`strict` flag and no `plan` special case: `invariant_enabled` is a literal lookup.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path

from pfs_contracts.domain.policy import PolicyPack
from pfs_contracts.domain.spec import TransitionSpec
from pfs_contracts.domain.values import ConstraintSet, FrameFinding, PhotoFacts
from pfs_contracts.domain.values import PolicyFlag as ContractPolicyFlag

from .consent import ConsentLedger
from .curation import PhotoObservation, excluded_photo_ids, screen_photo, screen_photos
from .invariants import assert_invariants_intact, guard_config, guard_environment
from .invariants import sealed_invariants as _sealed
from .output_verification import FrameObservation, verify_frames, verify_inspection
from .packs import PolicyPackSpec, load_pack, reference_pack
from .provenance import verify_provenance
from .specs import verify_prompt_text, verify_spec
from .verdicts import PolicyVerdict


class TenantPolicyEngine:
    """Verdict source for curation (S3), planning (S4), QC (S7) and delivery (S8).

    Named `TenantPolicyEngine`, not `PolicyEngine`: the plain name belongs to the protocol in
    `pfs_contracts.protocols`, which is the shared vocabulary. No alias is kept — an alias
    would put the colliding name back in the namespace, which is the thing being removed, and
    the risk is precisely that a consumer annotates against this concrete class by accident.
    """

    def __init__(
        self,
        pack: PolicyPackSpec,
        *,
        plan: str = "",
        plan_flags: Mapping[str, object] | None = None,
        overrides: Mapping[str, object] | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        guard_environment(environ)
        guard_config(plan_flags, where=f"plan_flags[{plan or 'default'}]")
        guard_config(overrides, where="engine overrides")
        assert_invariants_intact()
        self._pack = pack.with_overrides(overrides) if overrides else pack
        self._plan = plan
        self._plan_flags: dict[str, object] = dict(plan_flags or {})

    @classmethod
    def for_pack(cls, pack_id: str, **kwargs: object) -> TenantPolicyEngine:
        return cls(load_pack(pack_id), **kwargs)  # type: ignore[arg-type]

    @classmethod
    def from_yaml_path(cls, path: Path | str, **kwargs: object) -> TenantPolicyEngine:
        return cls(PolicyPackSpec.from_path(path), **kwargs)  # type: ignore[arg-type]

    @classmethod
    def reference(cls, **kwargs: object) -> TenantPolicyEngine:
        """The Dairyco tenant."""
        return cls(reference_pack(), **kwargs)  # type: ignore[arg-type]

    @property
    def pack(self) -> PolicyPackSpec:
        return self._pack

    @property
    def pack_id(self) -> str:
        """Required by `pfs_contracts.protocols.PolicyEngine`."""
        return self._pack.pack_id

    def evaluate_photo(self, facts: PhotoFacts) -> tuple[ContractPolicyFlag, ...]:
        """The `protocols.PolicyEngine` surface: verdicts on one photo, and no ranking.

        A thin projection of `screen_photo`, so the real engine and the fake cannot diverge
        on the two behaviours the conformance suite pins: an unclassified tone excludes, and
        every flag carries a sentence Gate A can show.
        """
        obs = PhotoObservation.from_photo_facts(facts)
        return tuple(f.to_contract_flag() for f in self.screen_photo(obs).flags)

    @property
    def plan(self) -> str:
        return self._plan

    @property
    def plan_flags(self) -> Mapping[str, object]:
        return dict(self._plan_flags)

    def invariants(self) -> Mapping[str, bool]:
        """Always the five sealed invariants, all True, whatever this engine was built with."""
        return _sealed()

    def to_contract_pack(self) -> PolicyPack:
        """The shared-contract projection, for callers typed against `PolicyPack`."""
        return self._pack.to_contract()

    def prompt_constraints(self) -> ConstraintSet:
        """Constraints S5 turns into prose. `no_speech` is forced True regardless of pack."""
        bans = tuple(b.id for b in self._pack.bans)
        handling = tuple(f"no_{r.id}" for r in self._pack.product_handling.forbid)
        return ConstraintSet(no_speech=True, policy_bans=bans + handling)

    def screen_photo(self, obs: PhotoObservation) -> PolicyVerdict:
        return screen_photo(self._pack, obs)

    def screen_photos(self, observations: Iterable[PhotoObservation]) -> tuple[PolicyVerdict, ...]:
        return screen_photos(self._pack, observations)

    def excluded_photo_ids(self, observations: Iterable[PhotoObservation]) -> tuple[str, ...]:
        return excluded_photo_ids(self.screen_photos(observations))

    def verify_spec(
        self, spec: TransitionSpec, photos: Mapping[str, PhotoFacts] | None = None
    ) -> PolicyVerdict:
        return verify_spec(self._pack, spec, photos)

    def verify_prompt(self, prompt: str, *, subject_id: str = "") -> PolicyVerdict:
        """Gate a compiled prompt just before spend. See `specs.verify_prompt_text`."""
        return verify_prompt_text(prompt, subject_id=subject_id)

    def verify_output_frames(
        self,
        frames: Iterable[FrameObservation],
        *,
        clip_id: str = "",
        source_faces_visible: bool | None = None,
    ) -> PolicyVerdict:
        return verify_frames(
            self._pack,
            frames,
            clip_id=clip_id,
            source_faces_visible=source_faces_visible,
        )

    def verify_inspection(
        self,
        findings: Iterable[FrameFinding],
        *,
        clip_id: str,
        source_faces_visible: bool | None = None,
    ) -> PolicyVerdict:
        """Verdict over a `FrameInspector` result. See `output_verification.verify_inspection`."""
        return verify_inspection(
            self._pack,
            findings,
            clip_id=clip_id,
            source_faces_visible=source_faces_visible,
        )

    def verify_project_consent(
        self, ledger: ConsentLedger, project_id: str, subject_ids: Iterable[str] = ()
    ) -> PolicyVerdict:
        return ledger.verify_project(project_id, subject_ids)

    def verify_render_provenance(
        self, assertion: Mapping[str, object] | None, *, render_id: str
    ) -> PolicyVerdict:
        return verify_provenance(assertion, render_id=render_id)
