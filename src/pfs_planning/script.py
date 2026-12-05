"""Planning a **scripted** film: written scenes plus reference images, no source photos.

The film this repo was built for starts from photographs of a real event and chains a clip
between each pair. A scripted film is the other shape entirely — a written brief, some images
for look, and no photograph of the thing being filmed anywhere. A LinkedIn teaser is the case
that forced it: six written scenes, stock images used only as mood references, nobody real in
it at all.

**A `SceneBrief` is words, a length, and references. Nothing else.**

No camera enums, no person actions, no phases, no occluder, no device family. Those fields
exist on the photo route because a transition between two photographs has a small number of
mechanisms that work and a long list that fail, and the planner has to pick from the working
set. A written scene is not that problem — the words already say what happens, and
`H3ScriptCompiler` reads them. What still protects the output is what always protected it: the
three prose gates in `pfs_models.prose`, which refuse fabricated speech, the freeze sentence
and the blend sentences no matter who wrote the prompt.

**How a scripted clip chains, and why it is not by a frame.**

Reference roles and `first_frame`/`last_frame` are mutually exclusive on H3. The vendor's own
words: *"if any reference_image / reference_video / reference_audio role appears in content,
then first_frame / last_frame must not appear (and vice versa)"*. So a reference clip has no
anchor on either side. Measured on one shot, both ways: **8.39 / 19.62** joins in reference
mode against **2.14 / 10.63** with anchors.

That ruled out frame chaining, and for a while it was read as ruling out chaining altogether —
every scripted clip became its own segment and the film became a set of deliberate cuts. The
owner's revised brief is what showed the cost of that reading: *"Scenes 1-5 must feel like one
continuous escalation, not disconnected shots"*, with *"hard cuts that make the early scenes
feel unrelated"* named in its DO NOT SHOW list. Six independently generated clips cannot satisfy
that, however well each one is written.

`reference_video` is the way through, and it was available the whole time: it is a
reference-family role, so it may travel WITH `reference_image` — the exclusivity is against the
anchors, not within the family. A scene marked `continues_previous` therefore chains on the
predecessor's **accepted video**, which is a stronger continuity signal than a single frame ever
was: the model sees the motion, the grade and the framing, not one still.

The cost is real and has to be said. Chained scenes are **serial** — scene 3 cannot start until
scene 2 is accepted — so a continuous film generates in sequence rather than all at once, and
the vendor charges for the input video as well as the output. A scene left with
`continues_previous=False` is still a segment head and still fans out.

`docs/ccr/reference-mode-and-anchors-cannot-both-exist.md`.

**What this module does NOT do**, because each is a separate job:

* It does not read a document. A `.docx`, a Google Doc or a form all become `SceneBrief`s
  somewhere else; this takes the structured-enough form.
* It does not write prose. The scene text is carried **verbatim** as the author's own words,
  the same way `soundscape` carries a copy of analysis output. Every word a model reads is
  still produced inside `pfs_models` (`docs/08 §7 item 2`).
* It does not draw the reference images. They are assets, ingested the normal way.
* It does not render on-screen text. The corpus is unambiguous: text belongs in the edit.
  `Capabilities.text_latin_caps_only` and `text_needs_max_res` exist because the model garbles
  it, and a teaser whose whole point is eleven lines of copy should not gamble them on a
  generator.
"""

from __future__ import annotations

from pfs_contracts.domain.capabilities import Capabilities
from pfs_contracts.domain.enums import ClipRole, GenMode
from pfs_contracts.domain.spec import TransitionSpec
from pfs_contracts.domain.values import ConstraintSet, Frozen, PhotoFacts, Violation
from pfs_contracts.validation import PlanContext, validate_static

from .beats import DurationPlan
from .devices import HARD_CUT_FAMILY
from .planner import FilmPlan, PlannedClip, _resolution_hint
from .segments import BoundaryKind, Segment

#: A scripted film's timing comes from the script, not from a music track, so there is no beat
#: to quantize to. Recorded as 0.0 rather than as a plausible tempo, for the reason
#: `NOMINAL_BPM` is documented the way it is: a made-up 2.0 would invite someone to believe a
#: track had been analysed.
NOT_BEAT_DRIVEN = 0.0


class ScriptError(ValueError):
    """A brief that cannot be planned at all, as opposed to one that plans with advisories.

    Raised only for what no human decision can rescue: a model that cannot do reference mode,
    a scene the model will refuse outright, and a brief that contradicts itself. Everything
    creative comes back as an advisory on the clip, because the planner is a proposer.
    """


class SceneBrief(Frozen):
    """One written scene.

    `text` is the author's own words and is carried verbatim. Write it the way a scene is
    written for a person — what is in shot, what moves, how it feels. Do not try to write a
    model prompt here; that is `H3ScriptCompiler`'s job, and it knows the rules this file
    deliberately does not encode.
    """

    scene_id: str
    #: The written scene. Verbatim.
    text: str
    duration_s: int
    #: Look references, by asset id. Empty is legal and means the look comes from the words
    #: alone, which is recorded as a warning because it will vary between takes.
    reference_asset_ids: tuple[str, ...] = ()
    #: `ClipRole.END_CARD` is the one place a frozen tail is CORRECT and QC suppresses the
    #: freeze metrics for it (`AC-G-05`). A teaser's closing name card is exactly that, so it
    #: is selectable rather than guessed from being last.
    role: ClipRole = ClipRole.BODY
    #: Policy and craft bans for this scene. The one piece of structure kept, because a ban is
    #: a decision a human makes and a compiler must not soften.
    constraints: ConstraintSet = ConstraintSet()
    #: True when this scene should read as a direct continuation of the one before it. Affects
    #: the prose: the compiler names what must stay identical across the join.
    continues_previous: bool = False


def plan_scripted_film(
    scenes: tuple[SceneBrief, ...],
    *,
    caps: Capabilities,
    identity_asset_ids: tuple[str, ...] = (),
    film_asset_ids: tuple[str, ...] = (),
    has_on_image_text: bool = False,
) -> FilmPlan:
    """Turn written scenes into a `FilmPlan` the existing orchestrator can already run.

    `identity_asset_ids` and `film_asset_ids` are FILM-LEVEL references, added to every scene:

    * **identity** — who is in the film. A face. Six scenes generated independently produce six
      different people unless something says otherwise, and a teaser that follows one coordinator
      through an escalating day cannot survive that. These lead every scene's reference list, and
      the compiler locks to them by name.
    * **film** — what the whole film looks like. The office, the workstation, the palette.

    Per-scene references come last, so a scene panel refines the film look rather than replacing
    it. Order is the contract: the prose names images positionally.

    Returns the same `FilmPlan` the photo route returns, so nothing downstream needs a second
    code path: the graph builder, the scheduler, QC and assembly all see one film whose
    segments happen to be one clip long.

    Advisories rather than refusals, matching `FilmPlanner.plan`. A scene that trips a STATIC
    rule is still planned and still carries the violation, because Gate B is where a human
    decides and a dead end helps nobody (`AC-M2-18`, `AC-M2-19`).
    """
    if not scenes:
        raise ScriptError("a scripted film needs at least one scene")
    if not caps.supports(GenMode.REFERENCE):
        raise ScriptError(
            "this model cannot generate in reference mode, so it cannot make a scripted film; "
            "a scripted scene has no source photograph to use as an anchor"
        )

    warnings: list[str] = []
    clips: list[PlannedClip] = []
    segments: list[Segment] = []
    durations: list[int] = []
    starts: list[float] = []
    elapsed = 0.0
    hint = _resolution_hint(caps, has_on_image_text=has_on_image_text)

    over = [
        s.scene_id
        for s in scenes
        if len(identity_asset_ids) + len(film_asset_ids) + len(s.reference_asset_ids)
        > caps.ref_image_max
    ]
    if over:
        raise ScriptError(
            f"film-level references ({len(identity_asset_ids)} identity + "
            f"{len(film_asset_ids)} look) plus per-scene references exceed the model's maximum "
            f"of {caps.ref_image_max} on {over}"
        )

    seen: set[str] = set()
    for ordinal, scene in enumerate(scenes):
        if scene.scene_id in seen:
            raise ScriptError(f"duplicate scene id {scene.scene_id!r}")
        seen.add(scene.scene_id)
        if not scene.text.strip() and not (
            scene.reference_asset_ids or identity_asset_ids or film_asset_ids
        ):
            raise ScriptError(
                f"scene {scene.scene_id!r} has neither words nor a reference image, so there is "
                "nothing to generate it from"
            )

        # Identity FIRST, then the film look, then this scene's own. `TransitionSpec`
        # enforces the identity images leading, because the prose names them positionally.
        references = identity_asset_ids + film_asset_ids + scene.reference_asset_ids
        problems = caps.validate_request(
            hint, scene.duration_s, GenMode.REFERENCE, reference_images=len(references)
        )
        if problems:
            # Raised, not warned. Every one of these is the model saying it will not accept the
            # request, and the next thing after planning is a paid call.
            raise ScriptError(
                f"scene {scene.scene_id!r} cannot be generated: {'; '.join(problems)}"
            )

        spec = TransitionSpec(
            # BOTH name the scene. `metrics.dissolve._is_scene_change` and
            # `metrics.coverage.is_exempt` read exactly this comparison, and one written scene
            # does not change scene inside itself -- so the two agreeing is what makes QC treat
            # it correctly. `TransitionSpec._a_scripted_clip_is_one_scene` enforces it.
            from_photo=scene.scene_id,
            to_photo=scene.scene_id,
            role=scene.role,
            duration_s=scene.duration_s,
            # A cut uses no device, and TEMPORAL is what the photo route already records for a
            # deliberate cut (`devices.HARD_CUT_FAMILY`). Reusing it keeps V7's variety check
            # reading one vocabulary instead of two.
            device_family=HARD_CUT_FAMILY,
            occluder=None,
            constraints=scene.constraints,
            reference_asset_ids=references,
            identity_asset_ids=identity_asset_ids,
            # The first scene continues nothing, whatever the brief says.
            continues_previous=scene.continues_previous and ordinal > 0,
            scene_text=scene.text,
        )
        # A scripted scene has no photo pair, so both sides of the context are the same scene.
        # Nothing is invented here: `setting` stays empty because nobody has claimed one, and a
        # rule that needs a setting must not be answered with a guess.
        facts = PhotoFacts(photo_id=scene.scene_id, setting="")
        ctx = PlanContext(from_facts=facts, to_facts=facts)
        advisories: tuple[Violation, ...] = tuple(validate_static(spec, ctx))

        # Which segment this clip belongs to, decided BEFORE the clip is built because
        # `segment_ordinal` has to name it. A continuing scene joins the open segment; anything
        # else opens a new one.
        joins_open_segment = spec.continues_previous and bool(segments)
        segment_ordinal = len(segments) - 1 if joins_open_segment else len(segments)

        clips.append(
            PlannedClip(
                ordinal=ordinal,
                segment_ordinal=segment_ordinal,
                device_id=None,
                spec=spec,
                start_s=elapsed,
                # A scripted clip never chains on a FRAME -- it has no anchor, and claiming
                # otherwise would put an edge in the graph that nothing can satisfy. It chains
                # on the predecessor's accepted VIDEO instead, and `spec.continues_previous` is
                # what carries that. `graph.build_job_graph` reads the spec, not this flag.
                chains_from_previous=False,
                resolution_hint=hint,
                advisories=advisories,
            )
        )
        # A run of scenes that continue one another is ONE segment, because a segment is
        # exactly "clips that must be generated in order". Scenes that continue nothing stay
        # their own segment and still fan out. Getting this wrong in either direction is
        # expensive: one segment per scene loses the continuity the brief asks for, and one
        # segment for the whole film serialises scenes that had no reason to wait.
        if joins_open_segment:
            head = segments[-1]
            segments[-1] = Segment(
                ordinal=head.ordinal,
                boundary_kind=head.boundary_kind,
                clip_ordinals=(*head.clip_ordinals, ordinal),
            )
        else:
            segments.append(
                Segment(
                    ordinal=len(segments),
                    boundary_kind=BoundaryKind.HARD_CUT,
                    clip_ordinals=(ordinal,),
                )
            )
        durations.append(scene.duration_s)
        starts.append(elapsed)
        elapsed += scene.duration_s
        if not references:
            warnings.append(
                f"scene {scene.scene_id!r} has no reference image, so its look comes from the "
                "words alone and will vary between takes"
            )
        elif not identity_asset_ids and any(
            s.continues_previous for s in scenes
        ):
            warnings.append(
                f"scene {scene.scene_id!r} is meant to continue the previous scene but the film "
                "has no identity reference, so the person will change between scenes"
            )

    return FilmPlan(
        photo_order=tuple(s.scene_id for s in scenes),
        connective_object=None,
        clips=tuple(clips),
        segments=tuple(segments),
        duration_plan=DurationPlan(
            durations_s=tuple(durations), starts_s=tuple(starts), beat_s=NOT_BEAT_DRIVEN
        ),
        warnings=tuple(warnings),
    )


__all__ = ["NOT_BEAT_DRIVEN", "SceneBrief", "ScriptError", "plan_scripted_film"]
