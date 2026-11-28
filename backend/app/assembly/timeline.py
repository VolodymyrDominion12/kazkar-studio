"""Spec 007: таймлайн серії — чиста логіка без БД.

- `sync_state` — узгодити редагований стан (порядок, обрізання) з обраними дублями.
- `resolve` — абсолютні часи всіх кліпів: відео, голос, музика, SFX, заставки, субтитри.
- `to_otio` (FR-007-01), `to_fcpxml` і `to_srt` (FR-007-04) — формати для DaVinci Resolve.
Усі часи квантуються до кадрів (25 fps), щоб OTIO, FCPXML і рендер збігалися кадр у кадр.
"""

import hashlib
import json
import math
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import asdict, dataclass, field

from app.voice.timing import GAP_S, LEAD_IN_S, Cue, estimate_line_s
from app.voice.timing import to_srt as cues_to_srt

FPS = 25
MIN_CLIP_S = 0.2
MUSIC_VOLUME = 0.25
SFX_VOLUME = 0.6
MUSIC_FADE_S = 2.0
DEFAULT_GRAIN = 4
SIZES = {"16:9": (1920, 1080), "9:16": (1080, 1920)}


def frames(seconds: float) -> int:
    """Секунди → кадри, округлення «половина вгору» (не банківське: 0.3 с завжди = 8 кадрів)."""
    return max(0, math.floor(seconds * FPS + 0.5 + 1e-9))


def q(seconds: float) -> float:
    """Квантування до кадру."""
    return frames(seconds) / FPS


# --- Вхідні дані (з БД) ---------------------------------------------------------------

@dataclass
class LineIn:
    line_id: int
    text: str
    speaker: str
    duration_s: float | None  # тривалість репліки для таймінгу (FR-003-02)
    clip_asset_id: int | None = None  # обраний дубль озвучки
    clip_duration_s: float = 0.0


@dataclass
class ShotIn:
    shot_id: int
    code: str
    duration_s: float
    take_id: int | None = None
    take_asset_id: int | None = None  # обраний дубль (або його постобробка)
    take_duration_s: float = 0.0
    take_label: str = ""
    animatic_asset_id: int | None = None  # запасний варіант — сегмент аніматика
    lines: list[LineIn] = field(default_factory=list)


@dataclass
class TemplateIn:
    kind: str  # intro | outro | endcard
    asset_id: int
    duration_s: float
    has_audio: bool = False


# --- Розв'язаний таймлайн ---------------------------------------------------------------

@dataclass
class VClip:
    kind: str  # take | animatic | gap | intro | outro | endcard
    start: float
    duration: float
    asset_id: int | None = None
    source_in: float = 0.0
    media_duration: float | None = None
    shot_id: int | None = None
    take_id: int | None = None
    name: str = ""
    grade: bool = True  # LUT і зерно — лише на тіло серії
    still: bool = False


@dataclass
class AClip:
    role: str  # voice | music | sfx | template
    asset_id: int
    start: float
    duration: float
    source_in: float = 0.0
    media_duration: float | None = None
    volume: float = 1.0
    loop: bool = False
    fade_out: float = 0.0
    name: str = ""


@dataclass
class Resolved:
    aspect: str
    video: list[VClip]
    audio: list[AClip]
    subtitles: list[Cue]
    duration: float
    body_start: float
    body_end: float
    warnings: list[str]
    grain: int = DEFAULT_GRAIN
    lut_asset_id: int | None = None


def empty_state() -> dict:
    return {"clips": [], "music": None, "sfx": {}, "render": {"grain": DEFAULT_GRAIN}}


def _media_len(s: ShotIn) -> float:
    if s.take_asset_id:
        return s.take_duration_s or s.duration_s
    return s.duration_s


def sync_state(state: dict | None, shots: list[ShotIn]) -> dict:
    """US-007-01: зберегти порядок і обрізання; нові шоти — в кінець; інший дубль — скинути обрізання."""
    st = {**empty_state(), **(state or {})}
    by_id = {s.shot_id: s for s in shots}
    clips, seen = [], set()
    for c in st.get("clips") or []:
        sid = c.get("shot_id")
        if sid in by_id and sid not in seen:
            clips.append(dict(c))
            seen.add(sid)
    clips += [{"shot_id": s.shot_id} for s in shots if s.shot_id not in seen]
    for c in clips:
        s = by_id[c["shot_id"]]
        if c.get("take_id") != s.take_id:  # дубль змінився → обрізання за замовчуванням
            c.pop("in_s", None)
            c.pop("out_s", None)
        c["take_id"] = s.take_id
        media = _media_len(s)
        default_out = min(media, s.duration_s) if s.take_asset_id else s.duration_s
        in_s = min(max(float(c.get("in_s") or 0.0), 0.0), max(media - MIN_CLIP_S, 0.0))
        out = c.get("out_s")
        out = default_out if out is None else float(out)
        out = min(max(out, in_s + MIN_CLIP_S), media)
        c["in_s"], c["out_s"] = round(q(in_s), 3), round(q(out), 3)
    st["clips"] = clips
    st["sfx"] = {k: v for k, v in (st.get("sfx") or {}).items() if int(k) in by_id}
    st["render"] = {"grain": DEFAULT_GRAIN, **(st.get("render") or {})}
    return st


def resolve(state: dict, shots: list[ShotIn], templates: list[TemplateIn],
            aspect: str = "16:9", lut_asset_id: int | None = None) -> Resolved:
    by_id = {s.shot_id: s for s in shots}
    tpl = {t.kind: t for t in templates}
    video: list[VClip] = []
    audio: list[AClip] = []
    subs: list[Cue] = []
    warnings: list[str] = []
    t = 0.0

    def add_template(kind: str) -> None:
        nonlocal t
        tp = tpl.get(kind)
        if tp is None or tp.duration_s <= 0:
            return
        d = q(tp.duration_s)
        video.append(VClip(kind, t, d, tp.asset_id, 0.0, d, name=kind, grade=False,
                           still=kind == "endcard"))
        if tp.has_audio and kind != "endcard":
            audio.append(AClip("template", tp.asset_id, t, d, media_duration=d, name=kind))
        t = q(t + d)

    add_template("intro")
    body_start = t
    for c in state["clips"]:
        s = by_id.get(c["shot_id"])
        if s is None:
            continue
        in_s, out_s = float(c["in_s"]), float(c["out_s"])
        d = q(out_s - in_s)
        if s.take_asset_id:
            video.append(VClip("take", t, d, s.take_asset_id, q(in_s), _media_len(s), s.shot_id,
                               s.take_id, f"{s.code} {s.take_label}".strip()))
        elif s.animatic_asset_id:
            warnings.append(f"{s.code}: немає обраного дубля — сегмент аніматика")
            video.append(VClip("animatic", t, d, s.animatic_asset_id, q(in_s), s.duration_s,
                               s.shot_id, None, f"{s.code} аніматик"))
        else:
            warnings.append(f"{s.code}: немає ні дубля, ні аніматика — чорний кадр")
            video.append(VClip("gap", t, d, None, 0.0, None, s.shot_id, None, s.code))
        cursor = LEAD_IN_S
        for ln in s.lines:
            rel = cursor - in_s  # позиція репліки відносно початку кліпу
            if ln.clip_asset_id is None:
                warnings.append(f"{s.code}: репліка «{ln.text[:30]}» не озвучена")
            else:
                src_in = max(0.0, -rel)
                dur = ln.clip_duration_s - src_in
                if dur <= 0.05:
                    warnings.append(f"{s.code}: репліку «{ln.text[:30]}» повністю обрізано")
                else:
                    start = q(t + max(0.0, rel))
                    if src_in > 0:
                        warnings.append(f"{s.code}: початок репліки «{ln.text[:30]}» обрізано")
                    if max(0.0, rel) + dur > d + 0.05:
                        warnings.append(f"{s.code}: репліка «{ln.text[:30]}» довша за кліп")
                    audio.append(AClip("voice", ln.clip_asset_id, start, q(dur), q(src_in),
                                       ln.clip_duration_s, name=f"{s.code} {ln.speaker}"))
                    subs.append(Cue(round(start, 3), round(start + q(dur), 3), ln.text))
            cursor += (ln.duration_s or estimate_line_s(ln.text)) + GAP_S
        sfx = (state.get("sfx") or {}).get(str(s.shot_id))
        if sfx and sfx.get("asset_id"):
            # align=take — фолі згенеровано з усього дубля: зсуваємо разом з обрізанням
            src_in = q(in_s) if sfx.get("align") == "take" else 0.0
            length = float(sfx.get("duration_s") or (src_in + d))
            sd = q(min(length - src_in, d))
            if sd > 0:
                audio.append(AClip("sfx", int(sfx["asset_id"]), t, sd, src_in,
                                   sfx.get("duration_s"), float(sfx.get("volume", SFX_VOLUME)),
                                   name=f"{s.code} SFX"))
        t = q(t + d)
    body_end = t
    music = state.get("music")
    if music and music.get("asset_id") and body_end > body_start:
        md = body_end - body_start
        audio.append(AClip("music", int(music["asset_id"]), body_start, q(md), 0.0,
                           music.get("duration_s"), float(music.get("volume", MUSIC_VOLUME)),
                           loop=True, fade_out=min(MUSIC_FADE_S, md / 2), name="Музика"))
    add_template("outro")
    add_template("endcard")
    render = state.get("render") or {}
    return Resolved(aspect, video, audio, subs, t, body_start, body_end, warnings,
                    int(render.get("grain", DEFAULT_GRAIN)), lut_asset_id)


def fingerprint(r: Resolved) -> str:
    """Свіжість фінального рендера: будь-яка зміна таймлайна → інший відбиток."""
    data = {"aspect": r.aspect, "video": [asdict(v) for v in r.video],
            "audio": [asdict(a) for a in r.audio], "grain": r.grain, "lut": r.lut_asset_id}
    return hashlib.sha1(json.dumps(data, sort_keys=True).encode()).hexdigest()


# --- OpenTimelineIO (FR-007-01) ------------------------------------------------------------

def _rt(n: int) -> dict:
    return {"OTIO_SCHEMA": "RationalTime.1", "rate": float(FPS), "value": float(n)}


def _tr(start: float, duration: float) -> dict:
    return {"OTIO_SCHEMA": "TimeRange.1", "duration": _rt(frames(duration)),
            "start_time": _rt(frames(start))}


def _gap(duration: float) -> dict:
    return {"OTIO_SCHEMA": "Gap.1", "metadata": {}, "name": "", "source_range": _tr(0, duration),
            "effects": [], "markers": [], "enabled": True}


def _clip(name: str, url: str, source_in: float, duration: float, media: float | None,
          meta: dict) -> dict:
    return {
        "OTIO_SCHEMA": "Clip.2", "metadata": {"kazkar": meta}, "name": name,
        "source_range": _tr(source_in, duration), "effects": [], "markers": [], "enabled": True,
        "media_references": {"DEFAULT_MEDIA": {
            "OTIO_SCHEMA": "ExternalReference.1", "metadata": {}, "name": name,
            "available_range": _tr(0, media) if media else None,
            "available_image_bounds": None, "target_url": url}},
        "active_media_reference_key": "DEFAULT_MEDIA",
    }


def _track(name: str, kind: str, children: list[dict]) -> dict:
    return {"OTIO_SCHEMA": "Track.1", "metadata": {}, "name": name, "source_range": None,
            "effects": [], "markers": [], "enabled": True, "children": children, "kind": kind}


def _pack(items: list[AClip]) -> list[list[AClip]]:
    """Доріжка OTIO послідовна: кліпи, що перекриваються, розкладаємо на кілька доріжок."""
    lanes: list[list[AClip]] = []
    for a in sorted(items, key=lambda x: x.start):
        for lane in lanes:
            last = lane[-1]
            if frames(last.start + last.duration) <= frames(a.start):
                lane.append(a)
                break
        else:
            lanes.append([a])
    return lanes


def _sequence(items, url_of: Callable[[int], str], meta_of) -> list[dict]:
    out, cursor = [], 0
    for it in items:
        gap = frames(it.start) - cursor
        if gap > 0:
            out.append(_gap(gap / FPS))
        if it.asset_id is None:
            out.append(_gap(it.duration))
        else:
            out.append(_clip(it.name or f"asset {it.asset_id}", url_of(it.asset_id),
                             it.source_in, it.duration, it.media_duration, meta_of(it)))
        cursor = frames(it.start) + frames(it.duration)
    return out


AUDIO_TRACKS = (("voice", "Голос"), ("music", "Музика"), ("sfx", "SFX"),
                ("template", "Заставки"))


def to_otio(r: Resolved, name: str, url_of: Callable[[int], str]) -> dict:
    v_meta = lambda v: {"kind": v.kind, "shot_id": v.shot_id, "take_id": v.take_id,
                        "asset_id": v.asset_id, "grade": v.grade, "still": v.still}
    a_meta = lambda a: {"role": a.role, "asset_id": a.asset_id, "volume": a.volume,
                        "loop": a.loop, "fade_out": a.fade_out}
    tracks = [_track("V1", "Video", _sequence(r.video, url_of, v_meta))]
    n = 1
    for role, title in AUDIO_TRACKS:
        for i, lane in enumerate(_pack([a for a in r.audio if a.role == role])):
            tracks.append(_track(f"A{n} {title}" + (f" {i + 1}" if i else ""), "Audio",
                                 _sequence(lane, url_of, a_meta)))
            n += 1
    markers = [{"OTIO_SCHEMA": "Marker.2", "metadata": {"kazkar": {"subtitle": c.text}},
                "name": c.text[:60], "color": "PURPLE", "comment": c.text,
                "marked_range": _tr(c.start_s, c.end_s - c.start_s)} for c in r.subtitles]
    w, h = SIZES.get(r.aspect, SIZES["16:9"])
    return {
        "OTIO_SCHEMA": "Timeline.1", "name": name, "global_start_time": _rt(0),
        "metadata": {"kazkar": {"aspect": r.aspect, "width": w, "height": h, "fps": FPS,
                                "grain": r.grain, "lut_asset_id": r.lut_asset_id,
                                "body": [r.body_start, r.body_end]}},
        "tracks": {"OTIO_SCHEMA": "Stack.1", "metadata": {}, "name": "tracks",
                   "source_range": None, "effects": [], "markers": markers, "enabled": True,
                   "children": tracks},
    }


# --- FCPXML 1.9 (FR-007-04) -----------------------------------------------------------------

def _t(seconds: float) -> str:
    n = frames(seconds)
    return "0s" if n == 0 else f"{n}/{FPS}s"


def _db(volume: float) -> str:
    return f"{20 * math.log10(volume):.1f}dB" if volume > 0 else "-96dB"


AUDIO_LANES = {"voice": -1, "music": -2, "sfx": -3, "template": -4}


def to_fcpxml(r: Resolved, name: str, url_of: Callable[[int], str],
              media_kind: Callable[[int], str]) -> str:
    """Послідовність із відео в основному ряду; звук — підключені кліпи нижче (lane < 0)."""
    w, h = SIZES.get(r.aspect, SIZES["16:9"])
    root = ET.Element("fcpxml", version="1.9")
    res = ET.SubElement(root, "resources")
    ET.SubElement(res, "format", id="r0", name=f"FFVideoFormat{h}p{FPS}",
                  frameDuration=f"1/{FPS}s", width=str(w), height=str(h))
    lengths: dict[int, float] = {}
    for it in [*r.video, *r.audio]:
        if it.asset_id is not None:
            end = it.media_duration or (it.source_in + it.duration)
            lengths[it.asset_id] = max(lengths.get(it.asset_id, 0.0), end)
    for aid, length in lengths.items():
        kind = media_kind(aid)
        attrs = {"id": f"a{aid}", "name": url_of(aid).rsplit("/", 1)[-1], "start": "0s",
                 "duration": "0s" if kind == "image" else _t(length)}
        if kind in ("video", "image"):
            template_audio = any(a.asset_id == aid and a.role == "template" for a in r.audio)
            attrs |= {"hasVideo": "1", "format": "r0",
                      "hasAudio": "1" if template_audio else "0"}  # звук дублів не беремо
        else:
            attrs |= {"hasAudio": "1", "audioSources": "1", "audioChannels": "2",
                      "audioRate": "48000"}
        asset = ET.SubElement(res, "asset", **attrs)
        ET.SubElement(asset, "media-rep", kind="original-media", src=url_of(aid))

    lib = ET.SubElement(root, "library")
    project = ET.SubElement(ET.SubElement(lib, "event", name="Kazkar Studio"), "project",
                            name=name)
    seq = ET.SubElement(project, "sequence", format="r0", duration=_t(r.duration),
                        tcStart="0s", tcFormat="NDF", audioLayout="stereo", audioRate="48k")
    spine = ET.SubElement(seq, "spine")
    parents: list[tuple[VClip, ET.Element]] = []
    for v in r.video:
        if v.asset_id is None:
            el = ET.SubElement(spine, "gap", name=v.name or "Gap", offset=_t(v.start),
                               start="0s", duration=_t(v.duration))
        elif v.still:
            el = ET.SubElement(spine, "video", ref=f"a{v.asset_id}", name=v.name,
                               offset=_t(v.start), start="0s", duration=_t(v.duration))
        else:
            el = ET.SubElement(spine, "asset-clip", ref=f"a{v.asset_id}", name=v.name,
                               offset=_t(v.start), start=_t(v.source_in),
                               duration=_t(v.duration), tcFormat="NDF")
        parents.append((v, el))
    for a in sorted(r.audio, key=lambda x: (x.start, AUDIO_LANES[x.role])):
        host = next(((v, el) for v, el in parents
                     if frames(v.start) <= frames(a.start) < frames(v.start + v.duration)),
                    parents[-1] if parents else None)
        if host is None:
            continue
        v, el = host
        local = (0 if v.asset_id is None or v.still else frames(v.source_in)) \
            + frames(a.start) - frames(v.start)
        clip = ET.SubElement(el, "asset-clip", ref=f"a{a.asset_id}", name=a.name,
                             lane=str(AUDIO_LANES[a.role]), offset=_t(local / FPS),
                             start=_t(a.source_in), duration=_t(a.duration),
                             audioRole="dialogue" if a.role == "voice" else
                             "music" if a.role == "music" else "effects")
        if a.volume != 1.0:
            ET.SubElement(clip, "adjust-volume", amount=_db(a.volume))
    ET.indent(root)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n'
            + ET.tostring(root, encoding="unicode") + "\n")


def to_srt(r: Resolved) -> str:
    return cues_to_srt(r.subtitles)
