"""Spec 008: FFmpeg для Shorts — кроп 9:16 за ключами (FR-008-01), ASS-субтитри й плашка
в безпечних зонах (FR-008-02), гучність −14 LUFS.
"""

import itertools
import tempfile
from dataclasses import dataclass
from pathlib import Path

from app.assembly.render import (
    FF,
    TARGET_LUFS,
    X264,
    RenderError,
    _loudnorm_filter,
    _probe,
    measure_loudnorm,
    run,
)
from app.assembly.timeline import FPS, frames
from app.voice.timing import Cue

SIZE = (1080, 1920)
# ⚠️ Орієнтовні безпечні зони інтерфейсу YouTube Shorts (px у кадрі 1080×1920): угорі — пошук
# і вкладки, внизу — назва, канал, музика, праворуч — лайк/коментар/поширити.
SAFE = {"top": 240, "bottom": 480, "left": 60, "right": 200}
FADE_IN_S, FADE_OUT_S = 0.15, 0.5
DEFAULT_STYLE = {
    "font": "DejaVu Sans", "size": 78, "bold": True, "color": "#FFFFFF",
    "outline_color": "#1E1E1E", "outline": 6, "shadow": 2,
    "banner_color": "#FFFFFF", "banner_bg": "#E8505B", "banner_size": 64,
}


# --- Кроп за ключовими кадрами (FR-008-01) ----------------------------------------------------

def normalize_keys(keys: list[dict] | None, duration: float) -> list[dict]:
    """Відсортовані ключі {t, x}: t ∈ [0, duration], x ∈ [0, 1] (центр рамки)."""
    out: dict[float, float] = {}
    for k in keys or []:
        t = round(min(max(float(k.get("t", 0)), 0.0), max(duration, 0.0)), 3)
        out[t] = round(min(max(float(k.get("x", 0.5)), 0.0), 1.0), 4)
    if not out:
        out[0.0] = 0.5
    return [{"t": t, "x": x} for t, x in sorted(out.items())]


def x_at(keys: list[dict], t: float) -> float:
    """Лінійна інтерполяція центру рамки між ключами; поза ними — найближчий ключ."""
    if t <= keys[0]["t"]:
        return keys[0]["x"]
    for a, b in itertools.pairwise(keys):
        if t <= b["t"]:
            span = b["t"] - a["t"]
            return b["x"] if span <= 0 else a["x"] + (b["x"] - a["x"]) * (t - a["t"]) / span
    return keys[-1]["x"]


def _px(x: float, src_w: int, crop_w: int) -> float:
    return round(min(max(x * src_w - crop_w / 2, 0), src_w - crop_w), 2)


def crop_x_expr(keys: list[dict], src_w: int, crop_w: int) -> str:
    """Вираз для `crop=x=…`: FFmpeg обчислює його для кожного кадру за часом `t`."""
    pts = [(k["t"], _px(k["x"], src_w, crop_w)) for k in keys]
    expr = f"{pts[-1][1]}"
    for (t0, x0), (t1, x1) in reversed(list(itertools.pairwise(pts))):
        seg = f"{x0}" if t1 <= t0 else f"{x0}+({x1}-{x0})*(t-{t0})/{t1 - t0:.3f}"
        expr = f"if(lt(t,{t1}),{seg},{expr})"
    return f"if(lt(t,{pts[0][0]}),{pts[0][1]},{expr})"


def crop_width(src_w: int, src_h: int) -> int:
    return min(src_w, round(src_h * 9 / 16 / 2) * 2)


# --- ASS-субтитри й плашка (FR-008-02) ------------------------------------------------------

def ass_color(hex_color: str, alpha: int = 0) -> str:
    h = (hex_color or "#FFFFFF").lstrip("#")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def _ass_time(s: float) -> str:
    cs = max(0, round(s * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def _ass_text(text: str) -> str:
    return " ".join(text.replace("{", "(").replace("}", ")").split()).replace("\\", "/")


def ass_document(cues: list[Cue], duration: float, style: dict | None = None,
                 endcard_text: str = "", endcard_s: float = 0.0) -> str:
    st = {**DEFAULT_STYLE, **(style or {})}
    w, h = SIZE
    bold = -1 if st["bold"] else 0
    sub = (f"Style: Sub,{st['font']},{int(st['size'])},{ass_color(st['color'])},"
           f"{ass_color(st['color'])},{ass_color(st['outline_color'])},{ass_color('#000000', 128)},"
           f"{bold},0,0,0,100,100,0,0,1,{st['outline']},{st['shadow']},2,"
           f"{SAFE['left'] + 20},{SAFE['right'] + 20},{SAFE['bottom'] + 20},1")
    # BorderStyle=3 — суцільна плашка кольору OutlineColour; Outline — її поля
    banner = (f"Style: Banner,{st['font']},{int(st['banner_size'])},{ass_color(st['banner_color'])},"
              f"{ass_color(st['banner_color'])},{ass_color(st['banner_bg'])},"
              f"{ass_color(st['banner_bg'])},-1,0,0,0,100,100,0,0,3,18,0,8,"
              f"{SAFE['left'] + 20},{SAFE['right'] + 20},{SAFE['top'] + 60},1")
    lines = ["[Script Info]", "ScriptType: v4.00+", f"PlayResX: {w}", f"PlayResY: {h}",
             "WrapStyle: 0", "ScaledBorderAndShadow: yes", "",
             "[V4+ Styles]",
             ("Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
             "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
             "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding"),
             sub, banner, "", "[Events]",
             "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    for c in cues:
        if c.end_s > c.start_s:
            lines.append(f"Dialogue: 0,{_ass_time(c.start_s)},{_ass_time(c.end_s)},Sub,,0,0,0,,"
                         f"{_ass_text(c.text)}")
    if endcard_text.strip() and endcard_s > 0:
        start = max(0.0, duration - endcard_s)
        lines.append(f"Dialogue: 1,{_ass_time(start)},{_ass_time(duration)},Banner,,0,0,0,,"
                     f"{{\\fad(250,0)}}{_ass_text(endcard_text)}")
    return "\n".join(lines) + "\n"


def window_cues(cues: list[Cue], start: float, end: float) -> list[Cue]:
    """Субтитри серії → час Short: зсув на start, обрізання межами вікна."""
    out = []
    for c in cues:
        a, b = max(c.start_s, start), min(c.end_s, end)
        if b - a > 0.1:
            out.append(Cue(round(a - start, 3), round(b - start, 3), c.text))
    return out


# --- Рендер ---------------------------------------------------------------------------------

@dataclass
class ShortResult:
    video: bytes
    duration_s: float
    cropped: bool
    loudness: dict


def _video_chain(info: dict, keys: list[dict]) -> tuple[list[str], bool]:
    v = next((s for s in info.get("streams", []) if s["codec_type"] == "video"), None)
    if v is None:
        raise RenderError("У фінальному рендері немає відео")
    sw, sh = int(v["width"]), int(v["height"])
    w, h = SIZE
    if sw * 16 > sh * 9 + 16:  # ширше за 9:16 → кропимо рамкою, що рухається
        cw = crop_width(sw, sh)
        return [f"crop=w={cw}:h={sh}:x='{crop_x_expr(keys, sw, cw)}':y=0",
                f"scale={w}:{h}:flags=lanczos", "setsar=1"], True
    return [f"scale={w}:{h}:force_original_aspect_ratio=decrease:flags=lanczos",
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black", "setsar=1"], False


def render_short(source: bytes, start: float, end: float, keys: list[dict] | None = None,
                 ass_text: str | None = None) -> ShortResult:
    """US-008-02: відрізок фіналу → 1080×1920 @25 fps, кроп, субтитри/плашка, −14 LUFS."""
    duration = end - start
    if duration <= 0:
        raise RenderError("Порожній відрізок")
    n = max(1, frames(duration))
    with tempfile.TemporaryDirectory() as d:
        wd = Path(d)
        src = wd / "src.mp4"
        src.write_bytes(source)
        info = _probe(src)
        has_audio = any(s["codec_type"] == "audio" for s in info.get("streams", []))
        chain, cropped = _video_chain(info, normalize_keys(keys, duration))
        if ass_text:
            (wd / "subs.ass").write_text(ass_text, encoding="utf-8")
            chain.append(f"ass='{wd / 'subs.ass'}'")
        chain += [f"fps={FPS}", "format=yuv420p"]
        seek = ["-ss", f"{start:.3f}", "-t", f"{duration:.3f}"]
        cut = wd / "cut.wav"
        fades = (f"afade=t=in:d={FADE_IN_S},"
                 f"afade=t=out:st={max(duration - FADE_OUT_S, 0):.3f}:d={FADE_OUT_S}")
        if has_audio:
            run([*FF, *seek, "-i", str(src), "-vn", "-af", f"aresample=48000,{fades}",
                 "-ac", "2", "-c:a", "pcm_s24le", str(cut)])
        else:
            run([*FF, "-f", "lavfi", "-t", f"{duration:.3f}", "-i", "anullsrc=r=48000:cl=stereo",
                 "-c:a", "pcm_s24le", str(cut)])
        measured = measure_loudnorm(cut)
        af = (_loudnorm_filter(measured) + ",aresample=48000") if measured else "anull"
        out = wd / "short.mp4"
        run([*FF, *seek, "-i", str(src), "-i", str(cut), "-map", "0:v", "-map", "1:a",
             "-vf", ",".join(chain), *X264, "-frames:v", str(n), "-af", af, "-c:a", "aac",
             "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", str(out)])
        return ShortResult(out.read_bytes(), round(n / FPS, 3), cropped,
                           {"measured": measured, "target_lufs": TARGET_LUFS})


def preview_frame(source: bytes, at_s: float, x: float, safe_zones: bool = True) -> bytes:
    """Кадр-прев'ю 540×960: що побачить глядач у момент at_s при центрі рамки x."""
    with tempfile.TemporaryDirectory() as d:
        wd = Path(d)
        src = wd / "src.mp4"
        src.write_bytes(source)
        chain, _ = _video_chain(_probe(src), [{"t": 0.0, "x": x}])
        pw, ph = SIZE[0] // 2, SIZE[1] // 2
        chain.append(f"scale={pw}:{ph}")
        if safe_zones:
            s = {k: v // 2 for k, v in SAFE.items()}
            chain += [f"drawbox=x=0:y=0:w={pw}:h={s['top']}:color=red@0.3:t=fill",
                      (f"drawbox=x=0:y={ph - s['bottom']}:w={pw}:h={s['bottom']}:"
                      "color=red@0.3:t=fill"),
                      (f"drawbox=x={pw - s['right']}:y={s['top']}:w={s['right']}:"
                      f"h={ph - s['top'] - s['bottom']}:color=red@0.3:t=fill")]
        out = wd / "frame.jpg"
        run([*FF, "-ss", f"{max(at_s, 0):.3f}", "-i", str(src), "-frames:v", "1",
             "-vf", ",".join(chain), "-q:v", "3", str(out)], timeout=120)
        return out.read_bytes()
