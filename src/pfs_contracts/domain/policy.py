"""Policy packs and the two platform commitments.

**Nothing in this module refuses a request.** That is the point of it, and it is a reversal of
how it was written: we are not the model. The provider enforces its own terms on everything we
forward, so a content gate here could only ever block something the model was willing to
generate — removing capability from our user while protecting nobody.

So: `PolicyPack` is tenant taste, **empty by default**, offered as presets rather than imposed as
defaults. `PlatformInvariants` is down to two commitments that *record* rather than restrict.
Detection survives everywhere; only the verdicts changed, from refusal to a reported finding.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class _Sealed(type):
    """Refuses attribute writes on the class itself.

    Removing the constructor closed one door and left another open: a plain class's
    class attributes stay writable, so `PlatformInvariants.NEVER_FABRICATE_SPEECH = False`
    succeeded and `as_dict()` then reported it — and `as_dict()` is exactly what an API
    response or an admin screen calls. Filed by S11 as
    docs/ccr/policy-invariant-class-is-mutable.md.
    """

    def __setattr__(cls, name: str, value: object) -> None:
        raise TypeError(
            f"{cls.__name__}.{name} is a platform invariant and cannot be reassigned. "
            "If a tenant needs different behaviour, that belongs in a PolicyPack."
        )

    def __delattr__(cls, name: str) -> None:
        raise TypeError(f"{cls.__name__}.{name} is a platform invariant and cannot be deleted")


class PlatformInvariants(metaclass=_Sealed):
    """The two things the platform does unconditionally — **neither of which blocks a request.**

    This class used to hold five flags, three of which were content prohibitions
    (`NEVER_FABRICATE_A_FACE`, `NEVER_FABRICATE_SPEECH`, `NEVER_DEGRADE_A_REAL_PERSON`). They are
    gone, and the reasoning is worth keeping because it will be re-litigated: **we are not the
    model.** The provider enforces its own terms on every request we forward. A prohibition here
    could therefore only ever stop something the model was willing to generate — so it removed
    capability from our user and protected nobody. Those three are now *advice*: V6 still measures
    speech in a prompt and reports it at Gate B with the evidence, and a human decides.

    What is left is record-keeping, not refusal:

    * `REQUIRE_RIGHTS_ATTESTATION` — one checkbox asserting the uploader holds rights to the
      likenesses. It does not inspect, judge or reject anything; it records who said so and when.
      Kept because the input to this product is photographs of identifiable people who are
      usually not the buyer, and that record is what protects the BUYER later.
    * `ATTACH_PROVENANCE` — generated video is labelled as generated. Additive metadata; it
      forbids nothing.

    Still a plain sealed class so neither can be quietly switched off in a config path, since
    both are commitments the platform makes rather than settings.
    """

    REQUIRE_RIGHTS_ATTESTATION = True
    ATTACH_PROVENANCE = True

    @staticmethod
    def as_dict() -> dict[str, bool]:
        return {
            "require_rights_attestation": PlatformInvariants.REQUIRE_RIGHTS_ATTESTATION,
            "attach_provenance": PlatformInvariants.ATTACH_PROVENANCE,
        }


class ExclusionTopic(BaseModel):
    """A curation exclusion, with the lexicon needed to actually detect it.

    A bare id cannot be enforced or explained. `reason` is user-facing and Gate A shows it
    verbatim — "excluded: appears to be a memorial ceremony" — because an override the user
    cannot understand is not a knowing act, and the reason has to travel with the topic rather
    than living in whichever section happens to render it.

    `tones` exists because `ceremony_somber` is a TONE-only exclusion: without it the rule can
    only fire on the keyword fallback, which is the false-negative class AC-G-08 forbids.
    Promoted from S11's local shape after the deferred CCR.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    reason: str = ""
    keywords: tuple[str, ...] = ()
    tones: tuple[str, ...] = ()


class ContentBan(BaseModel):
    """A banned subject, checked on prompts AND on sampled output frames.

    `combinations` expresses co-occurrence: **meat plus dairy is non-kosher while neither half is
    banned alone**, which is exactly how the rejected cheeseburger reads to a frame classifier.
    This is why `non_kosher_food` cannot be enforced from its id — the id names a conclusion, not
    anything detectable.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    reason: str = ""
    phrases: tuple[str, ...] = ()
    combinations: tuple[tuple[str, ...], ...] = ()


#: Either a bare id (meaning "no lexicon, detection lives elsewhere") or the full rule. Keeping
#: the bare string valid is what makes this additive: every existing pack still constructs.
ExclusionTopicSpec = str | ExclusionTopic
ContentBanSpec = str | ContentBan


def topic_id(topic: ExclusionTopicSpec) -> str:
    return topic if isinstance(topic, str) else topic.id


def ban_id(ban: ContentBanSpec) -> str:
    return ban if isinstance(ban, str) else ban.id


class ProductHandling(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    forbid: tuple[str, ...] = ("dropped", "slammed", "crushed", "thrown", "spilled", "wasted")
    require: tuple[str, ...] = ("poured", "raised", "toasted", "presented", "set_down_gently")


class PolicyPack(BaseModel):
    """Tenant-configurable rules. Injected into curation, prompt constraints AND output
    verification — the last one matters because the cheeseburger was never requested; the
    model added it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pack_id: str = "default"

    #: Entries may be a bare id or a full ExclusionTopic/ContentBan carrying its lexicon.
    #: `ProductHandling.forbid` has the same shape problem the lexicons solve -- "crushed" alone
    #: does not match "crushes", "squashed" or "stomped on" -- so a tenant needing precision
    #: supplies surface forms rather than relying on the id.
    #:
    #: **Everything below is OFF by default.** A fresh pack excludes nothing, bans nothing and
    #: imposes no tone. This was not always true: the defaults used to carry eight exclusion
    #: topics and `no_mockery`/`warm_tone_only` set to True, which took ONE client's brand rules
    #: (Dairyco is a kosher dairy company that did not want to embarrass its staff) and made them
    #: platform law for everyone. A tenant that wants those rules picks a preset; see
    #: `CELEBRATION_FILM` and `BRAND_DAIRY` below.
    exclusion_topics: tuple[ExclusionTopicSpec, ...] = ()
    content_bans: tuple[ContentBanSpec, ...] = ()
    #: `None` means no product-handling opinion at all. `ProductHandling()` opts in to the
    #: reference set.
    product_handling: ProductHandling | None = None
    no_mockery: bool = False
    warm_tone_only: bool = False
    subject: str = "people"
    #: `None` = no cap. The 1.0s figure is real advice (effects crowd out faces) and is still
    #: reported by V9 — but as a measurement at Gate B, not a refusal.
    max_effect_seconds_per_transition: float | None = None
    latin_caps_only: bool = False
    min_resolution_for_text: str = "max"


#: Presets. These are **offered**, never applied by default — that is the whole point of moving
#: them out of `PolicyPack`'s field defaults. Picking one is a tenant decision; picking none is
#: a perfectly valid configuration and is what a bare `PolicyPack()` now gives you.

#: The curation exclusions that make sense for a *celebration* film specifically. Every entry
#: traces to a real rejection in the reference project, whose photo folder held Memorial Day
#: photos, an IDF unit visit, CPR drills and a breast-cancer awareness event alongside the party
#: shots. Useful — but only because of what that particular film was FOR. A documentary crew
#: wants none of it.
CELEBRATION_FILM = PolicyPack(
    pack_id="celebration-film",
    exclusion_topics=(
        "memorial",
        "remembrance",
        "holocaust",
        "military_visit",
        "medical",
        "safety_drill",
        "sensitive_health_cause",
        "ceremony_somber",
    ),
    no_mockery=True,
    warm_tone_only=True,
    product_handling=ProductHandling(),
    max_effect_seconds_per_transition=1.0,
)

#: The reference tenant, reproduced from the Dairyco project's actual rules. Kosher and
#: competitor bans are here because THIS CLIENT needs them, not because the product has an
#: opinion about food.
BRAND_DAIRY = CELEBRATION_FILM.model_copy(
    update={
        "pack_id": "dairyco-brand",
        "content_bans": ("non_kosher_food", "competitor_brands", "alcohol"),
        "latin_caps_only": True,
    }
)
