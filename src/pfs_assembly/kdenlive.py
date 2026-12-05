"""Editor-project export and import — MLT XML, as kdenlive writes it.

Why export at all: `docs/00 §6` — *"No in-browser NLE. Deliver an MP4 plus an editor project
export; don't compete with kdenlive."* The film is the deliverable; the project file is what lets
a user disagree with one cut without regenerating anything.

Why *import*: the hand-assembled `Dairyco-2026.kdenlive` is the ground truth for this section's
"done when". Reading it is how the cut points our code produces are compared against the cut
points a human chose, frame by frame, without decoding 175 seconds of 2.5K video.

The one non-obvious thing about the reference project, which any reader of it has to handle: it
is a **two-video-track** timeline where the upper track's clips overlap the lower track's tails
by 6-17 frames. Those overlaps are not dissolves — the project contains no video transition at
all (verified: its only `transition` elements are kdenlive's always-active internal `mix` and
`qtblend` composites, and there is not one `luma`/`dissolve` among them, exactly as
`CLAUDE.md` rule 4 demands). The upper track simply covers the lower one, which *is* an early
cut. So flattening "topmost track wins, frame by frame" reproduces the film's real cut list —
25 gapless runs, 4215 frames, 175.625 s at 24 fps.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from xml.dom import minidom

from pfs_contracts.domain import ClipRole

from .timeline import Item, MusicBed, Timeline, TimelineError

#: MLT writes timecodes as HH:MM:SS.mmm, and `out` is INCLUSIVE. Every off-by-one in a project
#: file traces back to that inclusivity, so it is converted once, here, and never again.
_MS = 1000


def _tc(frames: int, fps: int) -> str:
    total_ms = round(frames * _MS / fps)
    h, rem = divmod(total_ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def _frames(tc: str, fps: int) -> int:
    """Timecode to frame count. Rounds, because MLT stores milliseconds and 1/24 s is 41.667 ms
    — truncation loses a frame roughly every third clip."""
    hh, mm, ss = tc.split(":")
    seconds = int(hh) * 3600 + int(mm) * 60 + float(ss)
    return round(seconds * fps)


# --------------------------------------------------------------------------- export


def write_project(
    timeline: Timeline,
    dest: Path,
    *,
    width: int = 2560,
    height: int = 1440,
    project_name: str = "PFS film",
) -> Path:
    """Write `timeline` as a kdenlive-openable MLT project.

    Single video track and single audio track by design. The hand assembly used two video
    tracks because a human was sliding clips around to find each cut; a generated project has
    already decided its cuts, and one track states that plainly. A user who wants to slide
    something can add a track — that is what the export is for.
    """
    fps = timeline.fps
    root = ET.Element(
        "mlt",
        {
            "LC_NUMERIC": "C",
            "version": "7.38.0",
            "producer": "main_bin",
            "root": str(Path(dest).resolve().parent),
        },
    )
    ET.SubElement(
        root,
        "profile",
        {
            "description": f"{width}x{height} {fps} fps",
            "width": str(width),
            "height": str(height),
            "progressive": "1",
            "sample_aspect_num": "1",
            "sample_aspect_den": "1",
            "display_aspect_num": "16",
            "display_aspect_den": "9",
            "frame_rate_num": str(fps),
            "frame_rate_den": "1",
            "colorspace": "709",
        },
    )

    total = timeline.total_frames
    _producer(root, "black_track", "black", total, fps, service="color")

    # One producer per distinct source, reused across items. kdenlive tolerates duplicates but
    # a user editing a duplicated producer's properties would see the change on only one cut.
    producer_ids: dict[str, str] = {}
    for item in timeline.items:
        key = str(item.source)
        if key in producer_ids:
            continue
        pid = f"producer{len(producer_ids)}"
        producer_ids[key] = pid
        _producer(
            root,
            pid,
            str(item.source),
            timeline.total_frames if item.is_still else 0,
            fps,
            service="qimage" if item.is_still else "avformat",
            source_frames=item.src_out,
        )

    music_id: str | None = None
    if timeline.music is not None:
        music_id = "producer_music"
        _producer(root, music_id, str(timeline.music.source), 0, fps, service="avformat")

    video_pl = ET.SubElement(root, "playlist", {"id": "playlist_v1"})
    for item in timeline.items:
        entry = ET.SubElement(
            video_pl,
            "entry",
            {
                "producer": producer_ids[str(item.source)],
                "in": _tc(item.src_in, fps),
                # INCLUSIVE out: an item of `length` frames ends at src_in + length - 1.
                "out": _tc(item.src_out - 1, fps),
            },
        )
        _property(entry, "kdenlive:clipname", item.name)
        if item.role is not ClipRole.BODY:
            _property(entry, "kdenlive:comment", f"role={item.role.value}")

    audio_pl = ET.SubElement(root, "playlist", {"id": "playlist_a1"})
    _property(audio_pl, "kdenlive:audio_track", "1")
    if timeline.music is not None and music_id is not None:
        bed = timeline.music
        if bed.start_frame:
            ET.SubElement(audio_pl, "blank", {"length": _tc(bed.start_frame, fps)})
        music_len = max(1, total - bed.start_frame)
        entry = ET.SubElement(
            audio_pl,
            "entry",
            {"producer": music_id, "in": _tc(0, fps), "out": _tc(music_len - 1, fps)},
        )
        if bed.fade_out_frames:
            fade = ET.SubElement(entry, "filter", {"id": "fadeout"})
            _property(fade, "mlt_service", "volume")
            _property(fade, "gain", "1")
            _property(fade, "end", "0")
            _property(fade, "kdenlive_id", "fadeout")

    empty_v = ET.SubElement(root, "playlist", {"id": "playlist_v1_b"})
    empty_a = ET.SubElement(root, "playlist", {"id": "playlist_a1_b"})

    v_tractor = _track_tractor(
        root, "tractor_v1", total, fps, video_pl.get("id"), empty_v.get("id")
    )
    a_tractor = _track_tractor(
        root, "tractor_a1", total, fps, audio_pl.get("id"), empty_a.get("id"), audio=True
    )

    main = ET.SubElement(
        root, "tractor", {"id": "tractor_main", "in": _tc(0, fps), "out": _tc(total - 1, fps)}
    )
    _property(main, "kdenlive:projectname", project_name)
    _property(main, "kdenlive:docproperties.version", "1.1")
    ET.SubElement(main, "track", {"producer": "black_track"})
    ET.SubElement(main, "track", {"producer": a_tractor, "hide": "video"})
    ET.SubElement(main, "track", {"producer": v_tractor})

    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    xml = minidom.parseString(ET.tostring(root, encoding="unicode")).toprettyxml(indent=" ")
    dest.write_text(xml, encoding="utf-8")
    return dest


def _producer(
    parent: ET.Element,
    pid: str,
    resource: str,
    length_frames: int,
    fps: int,
    *,
    service: str,
    source_frames: int = 0,
) -> ET.Element:
    span = max(length_frames, source_frames, 1)
    el = ET.SubElement(
        parent,
        "producer",
        {"id": pid, "in": _tc(0, fps), "out": _tc(span - 1, fps)},
    )
    _property(el, "resource", resource)
    _property(el, "mlt_service", service)
    if service == "qimage":
        # A still needs an explicit length or MLT treats it as a single frame and the end card
        # lasts 1/24 s.
        _property(el, "length", str(span))
        _property(el, "ttl", "1")
    return el


def _property(parent: ET.Element, name: str, value: str) -> ET.Element:
    el = ET.SubElement(parent, "property", {"name": name})
    el.text = value
    return el


def _track_tractor(
    parent: ET.Element,
    tid: str,
    total: int,
    fps: int,
    playlist_a: str | None,
    playlist_b: str | None,
    *,
    audio: bool = False,
) -> str:
    tractor = ET.SubElement(
        parent, "tractor", {"id": tid, "in": _tc(0, fps), "out": _tc(total - 1, fps)}
    )
    if audio:
        _property(tractor, "kdenlive:audio_track", "1")
    ET.SubElement(tractor, "track", {"producer": playlist_a or ""})
    ET.SubElement(tractor, "track", {"producer": playlist_b or ""})
    return tid


# --------------------------------------------------------------------------- import


@dataclass(frozen=True)
class ProjectRead:
    """A parsed MLT project, flattened.

    `gaps` is reported rather than silently filled. A hole in a flattened timeline means the
    finished film had black frames there, and turning that into a `Timeline` — which is gapless
    by construction — would be inventing content.
    """

    timeline: Timeline
    fps: int
    width: int
    height: int
    gaps: tuple[tuple[int, int], ...] = ()
    music: MusicBed | None = None


def read_project(path: Path) -> ProjectRead:
    """Flatten an MLT/kdenlive project into a single-track `Timeline`.

    Track order comes from the main tractor's `<track>` order, which is MLT's compositing order:
    later tracks are on top. Where two video tracks carry content on the same frame, the upper
    one wins — which is how the reference project's 6-17 frame overlaps read as early cuts
    rather than as dissolves.
    """
    root = ET.parse(path).getroot()
    profile = root.find("profile")
    if profile is None:
        raise TimelineError(f"{path} has no <profile>: not an MLT project")
    fps = round(
        int(profile.get("frame_rate_num", "24")) / int(profile.get("frame_rate_den", "1"))
    )
    width = int(profile.get("width", "0"))
    height = int(profile.get("height", "0"))

    # `root` on the <mlt> element is what relative resources are relative to. Resolving here
    # rather than at use time means an Item's source is always openable, which is what the
    # corpus test needs in order to decode the clip a cut point refers to.
    base = Path(root.get("root") or Path(path).parent)
    resources: dict[str, str] = {}
    for el in list(root.findall("chain")) + list(root.findall("producer")):
        pid = el.get("id")
        if pid is None:
            continue
        props = {p.get("name"): (p.text or "") for p in el.findall("property")}
        resource = props.get("resource", "")
        # A `timewarp` producer -- a clip whose speed was changed in the editor -- does NOT
        # store a path in `resource`. It stores "<speed>:<path>", e.g. "1.25:/home/.../a.mp4",
        # and keeps the real path in `warp_resource`. Read verbatim, that string is not
        # absolute, so it was joined onto the project folder and produced
        # ".../final videos/1.25:/home/.../a.mp4" -- a path that cannot be opened. Every test
        # that decodes the clip behind a cut then fails at SETUP, which is how two speed-changed
        # clips in the reference project took seven tests down with them.
        if props.get("mlt_service") == "timewarp":
            resource = props.get("warp_resource") or resource.split(":", 1)[-1]
        if resource and not Path(resource).is_absolute() and props.get("mlt_service") != "color":
            resource = str(base / resource)
        resources[pid] = resource

    playlists = {pl.get("id"): pl for pl in root.findall("playlist")}
    tractors = {tr.get("id"): tr for tr in root.findall("tractor")}

    ordered = _video_playlists_in_order(root, tractors, playlists)
    if not ordered:
        raise TimelineError(f"{path} has no video playlists")

    layers = [_lay_out(playlists[pid], fps, resources) for pid in ordered]
    total = max((sum(e[1] for e in layer) for layer in layers), default=0)
    if total == 0:
        raise TimelineError(f"{path} has no content on any video track")

    # Frame-by-frame occupancy. 4215 frames on the reference project: small enough that the
    # obvious implementation is the right one, and it makes "topmost wins" literal instead of
    # an interval-arithmetic argument that has to be re-read to be believed.
    occupancy: list[tuple[str, int, str] | None] = [None] * total
    for layer_index, layer in enumerate(layers):
        t = 0
        for kind, length, resource, src_in in layer:
            if kind == "entry":
                for offset in range(length):
                    occupancy[t + offset] = (resource, src_in + offset, ordered[layer_index])
            t += length

    items: list[Item] = []
    gaps: list[tuple[int, int]] = []
    run_start = 0
    while run_start < total:
        cell = occupancy[run_start]
        end = run_start + 1
        if cell is None:
            while end < total and occupancy[end] is None:
                end += 1
            gaps.append((run_start, end))
        else:
            resource, src, track = cell
            while end < total:
                nxt = occupancy[end]
                if (
                    nxt is None
                    or nxt[0] != resource
                    or nxt[2] != track
                    or nxt[1] != src + (end - run_start)
                ):
                    break
                end += 1
            items.append(
                Item(
                    source=Path(resource),
                    src_in=src,
                    length=end - run_start,
                    is_still=_is_still(resource),
                    label=Path(resource).name,
                )
            )
        run_start = end

    music = _read_music(playlists, resources, fps)
    return ProjectRead(
        timeline=Timeline(items=tuple(items), fps=fps, music=music),
        fps=fps,
        width=width,
        height=height,
        gaps=tuple(gaps),
        music=music,
    )


def _is_still(resource: str) -> bool:
    return Path(resource).suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"}


def _lay_out(
    playlist: ET.Element, fps: int, resources: dict[str, str]
) -> list[tuple[str, int, str, int]]:
    """One playlist as a sequence of (kind, length, resource, src_in), in timeline order."""
    out: list[tuple[str, int, str, int]] = []
    for el in playlist:
        if el.tag == "blank":
            out.append(("blank", _frames(el.get("length", "00:00:00.000"), fps), "", 0))
        elif el.tag == "entry":
            pid = el.get("producer", "")
            src_in = _frames(el.get("in", "00:00:00.000"), fps)
            src_out = _frames(el.get("out", "00:00:00.000"), fps)
            out.append(("entry", src_out - src_in + 1, resources.get(pid, pid), src_in))
    return out


def _video_playlists_in_order(
    root: ET.Element,
    tractors: dict[str | None, ET.Element],
    playlists: dict[str | None, ET.Element],
) -> list[str]:
    """Video playlist ids, bottom track first.

    Walks the main tractor (the one referencing other tractors) so track order is MLT's own,
    not document order. Audio tracks are identified by `kdenlive:audio_track` and skipped;
    `hide="video"` on the main tractor's track element is honoured for the same reason.
    """
    # The main tractor is the one referencing the most other tractors. kdenlive also writes a
    # one-track `projectTractor` that references the main one, so "references a tractor" alone
    # picks the wrapper and finds no tracks at all.
    main = None
    best = 0
    for tractor in tractors.values():
        refs = sum(1 for t in tractor.findall("track") if t.get("producer") in tractors)
        if refs > best:
            main, best = tractor, refs
    if main is None:
        return [pid for pid, pl in playlists.items() if pid and not _is_audio(pl)]

    ordered: list[str] = []
    for track in main.findall("track"):
        ref = track.get("producer")
        if track.get("hide") in {"video", "both"}:
            continue
        inner = tractors.get(ref)
        if inner is None:
            continue
        if _is_audio(inner):
            continue
        for sub in inner.findall("track"):
            pid = sub.get("producer")
            pl = playlists.get(pid)
            if pl is None or _is_audio(pl) or pid is None:
                continue
            if any(e.tag == "entry" for e in pl):
                ordered.append(pid)
    return ordered


def _is_audio(el: ET.Element) -> bool:
    return any(
        p.get("name") == "kdenlive:audio_track" and (p.text or "") == "1"
        for p in el.findall("property")
    )


def _read_music(
    playlists: dict[str | None, ET.Element],
    resources: dict[str, str],
    fps: int,
) -> MusicBed | None:
    """The first audio-only source on any playlist, with its start frame.

    Audio-only is decided by file extension rather than by stream inspection: this is a
    project-file reader, and opening every referenced media file to classify it would make
    reading a project depend on the media still existing.

    Every playlist is searched rather than only those flagged `kdenlive:audio_track`, because
    in the reference project that flag lives on the *tractor* wrapping the music playlist and
    not on the playlist itself — filtering on it here found no music at all.
    """
    for pid, pl in playlists.items():
        if not pid:
            continue
        t = 0
        for el in pl:
            if el.tag == "blank":
                t += _frames(el.get("length", "00:00:00.000"), fps)
                continue
            if el.tag != "entry":
                continue
            resource = resources.get(el.get("producer", ""), "")
            if Path(resource).suffix.lower() in {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}:
                return MusicBed(source=Path(resource), start_frame=t)
            t += _frames(el.get("out", "00:00:00.000"), fps) - _frames(
                el.get("in", "00:00:00.000"), fps
            ) + 1
    return None
