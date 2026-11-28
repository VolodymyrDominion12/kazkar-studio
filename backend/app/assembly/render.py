"""FFmpeg для spec 007: фінальний рендер (FR-007-03), постобробка (FR-007-02), допоміжне."""

import json
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from app.assembly.timeline import FPS, SIZES, frames
from app.voice.audio import AudioError

TARGET_LUFS, TARGET_TP, TARGET_LRA = -14.0, -1.5, 11.0  # YouTube
TIMEOUT_S = 1800
X264 = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
        "-r", str(FPS), "-g", str(FPS * 2)]


class RenderError(AudioError):
    pass


def run(cmd: list[str], timeout: int = TIMEOUT_S) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, check=True, timeout=timeout)
    except FileNotFoundError as e:
        raise RenderError(f"Не знайдено {cmd[0]} — встановіть FFmpeg") from e
    except subprocess.TimeoutExpired as e:
        raise RenderError(f"{cmd[0]}: перевищено час обробки ({timeout} с)") from e
    except subprocess.CalledProcessError as e:
        raise RenderError(f"{cmd[0]}: {e.stderr.decode(errors='replace')[-500:]}") from e


FF = ["ffmpeg", "-hide_banner", "-nostdin", "-y"]


def _probe(path: Path) -> dict:
    out = run(["ffprobe", "-v", "error", "-show_entries",
               "stream=codec_type,width,height,r_frame_rate:format=duration", "-of", "json",
               str(path)], timeout=60)
    return json.loads(out.stdout)


def media_info(data: bytes) -> dict:
    """Тривалість, роздільність, fps і чи є звук — для шаблонів і постобробки."""
    with tempfile.NamedTemporaryFile(suffix=".media") as f:
        f.write(data)
        f.flush()
        info = _probe(Path(f.name))
    streams = info.get("streams", [])
    v = next((s for s in streams if s["codec_type"] == "video"), None)
    fps = 0.0
    if v and v.get("r_frame_rate", "0/0") != "0/0":
        num, den = (int(x) for x in v["r_frame_rate"].split("/"))
        fps = num / den if den else 0.0
    return {"duration_s": float(info.get("format", {}).get("duration") or 0.0),
            "width": v["width"] if v else 0, "height": v["height"] if v else 0, "fps": fps,
            "has_video": v is not None,
            "has_audio": any(s["codec_type"] == "audio" for s in streams)}


# --- LUT ---------------------------------------------------------------------------------

def default_lut(size: int = 17) -> str:
    """Вбудований «теплий казковий» LUT: трохи тепліше, м'який S-контраст, +5% насиченості."""
    lines = ['TITLE "Kazkar warm"', f"LUT_3D_SIZE {size}"]
    for b in range(size):
        for g in range(size):
            for r in range(size):
                rgb = [r / (size - 1), g / (size - 1), b / (size - 1)]
                luma = 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]
                out = []
                for c, x in enumerate(rgb):
                    x = luma + (x - luma) * 1.05  # насиченість
                    x = x + 0.06 * (x - 0.5) * (1 - abs(2 * x - 1))  # S-крива
                    x = x * (1.03, 1.0, 0.95)[c] + (0.01, 0.0, 0.0)[c]  # теплий баланс
                    out.append(min(max(x, 0.0), 1.0))
                lines.append(" ".join(f"{x:.6f}" for x in out))
    return "\n".join(lines) + "\n"


def valid_cube(text: str) -> bool:
    return bool(re.search(r"^\s*LUT_3D_SIZE\s+\d+", text, re.MULTILINE))


# --- Постобробка (локальні реалізації) ----------------------------------------------------

def _transform(video: bytes, vf: str, suffix: str = "mp4") -> bytes:
    with tempfile.TemporaryDirectory() as d:
        src, dst = Path(d) / "in.mp4", Path(d) / f"out.{suffix}"
        src.write_bytes(video)
        run([*FF, "-i", str(src), "-vf", vf, "-c:v", "libx264", "-preset", "veryfast",
             "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart",
             str(dst)])
        return dst.read_bytes()


def upscale_lanczos(video: bytes, aspect: str = "16:9") -> bytes:
    w, h = SIZES.get(aspect, SIZES["16:9"])
    return _transform(video, f"scale={w}:{h}:force_original_aspect_ratio=decrease:"
                             f"flags=lanczos,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1")


def interpolate_blend(video: bytes, factor: int = 2) -> bytes:
    """Заглушка RIFE: змішування сусідніх кадрів (`framerate`) до fps × factor."""
    fps = media_info(video)["fps"] or FPS
    return _transform(video, f"framerate=fps={round(fps * factor, 3)}")


def deflicker(video: bytes) -> bytes:
    """FR-007-02: останній крок — згладити мерехтіння яскравості між кадрами."""
    return _transform(video, "deflicker=mode=pm:size=5")


def extract_audio(video: bytes) -> bytes:
    """MMAudio повертає відео зі звуком — забираємо доріжку як WAV."""
    with tempfile.TemporaryDirectory() as d:
        src, dst = Path(d) / "in.mp4", Path(d) / "out.wav"
        src.write_bytes(video)
        run([*FF, "-i", str(src), "-vn", "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le",
             str(dst)])
        return dst.read_bytes()


# --- Фінальний рендер ------------------------------------------------------------------------

@dataclass
class FinalVideo:
    data: bytes | None  # None → чорний кадр
    duration: float
    source_in: float = 0.0
    still: bool = False
    grade: bool = True


@dataclass
class FinalAudio:
    data: bytes
    start: float
    duration: float
    source_in: float = 0.0
    volume: float = 1.0
    loop: bool = False
    fade_out: float = 0.0


@dataclass
class FinalResult:
    video: bytes
    duration_s: float
    loudness: dict


def _segment(v: FinalVideo, i: int, wd: Path, size: tuple[int, int], lut: Path | None,
             grain: int) -> Path:
    w, h = size
    n = max(1, frames(v.duration))
    out = wd / f"seg_{i:03d}.mp4"
    chain = [f"fps={FPS}", f"scale={w}:{h}:force_original_aspect_ratio=decrease",
             f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black", "setsar=1"]
    if v.grade and lut is not None:
        chain.append(f"lut3d=file='{lut}':interp=tetrahedral")
    if v.grade and grain > 0:
        chain.append(f"noise=alls={grain}:allf=t")  # легке «плівкове» зерно
    chain += ["tpad=stop_mode=clone:stop=-1", "format=yuv420p"]
    if v.data is None:
        inp = ["-f", "lavfi", "-i", f"color=c=black:s={w}x{h}:r={FPS}"]
    else:
        src = wd / f"src_{i:03d}.media"
        src.write_bytes(v.data)
        inp = (["-loop", "1", "-framerate", str(FPS), "-i", str(src)] if v.still
               else ["-ss", f"{v.source_in:.3f}", "-i", str(src)])
    run([*FF, *inp, "-vf", ",".join(chain), *X264, "-frames:v", str(n), "-an", str(out)])
    return out


def _mix(audio: list[FinalAudio], total: float, wd: Path) -> Path:
    inputs, filters, labels = [], [], []
    for i, a in enumerate(audio):
        p = wd / f"a_{i:03d}.media"
        p.write_bytes(a.data)
        inputs += (["-stream_loop", "-1"] if a.loop else []) + ["-i", str(p)]
        chain = [f"atrim=start={a.source_in:.3f}:duration={a.duration:.3f}", "asetpts=PTS-STARTPTS",
                 "aresample=48000", "aformat=sample_fmts=fltp:channel_layouts=stereo",
                 f"volume={a.volume:.3f}"]
        if a.fade_out > 0:
            chain.append(f"afade=t=out:st={max(a.duration - a.fade_out, 0):.3f}:"
                         f"d={a.fade_out:.3f}")
        chain.append(f"adelay={max(0, round(a.start * 1000))}:all=1")
        filters.append(f"[{i}:a]{','.join(chain)}[a{i}]")
        labels.append(f"[a{i}]")
    n = len(audio)
    inputs += ["-f", "lavfi", "-t", f"{total:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]
    labels.append(f"[{n}:a]")
    filters.append(f"{''.join(labels)}amix=inputs={len(labels)}:normalize=0:duration=longest,"
                   f"atrim=0:{total:.3f}[out]")
    out = wd / "mix.wav"
    run([*FF, *inputs, "-filter_complex", ";".join(filters), "-map", "[out]",
         "-c:a", "pcm_s24le", "-ar", "48000", str(out)])
    return out


def _loudnorm_filter(measured: dict | None) -> str:
    base = f"loudnorm=I={TARGET_LUFS}:TP={TARGET_TP}:LRA={TARGET_LRA}"
    if not measured:
        return base
    return (f"{base}:measured_I={measured['input_i']}:measured_TP={measured['input_tp']}:"
            f"measured_LRA={measured['input_lra']}:measured_thresh={measured['input_thresh']}:"
            f"offset={measured['target_offset']}:linear=true")


def measure_loudnorm(path: Path) -> dict | None:
    """Перший прохід loudnorm: виміряні параметри (None — тиша)."""
    out = run([*FF, "-i", str(path), "-af", _loudnorm_filter(None) + ":print_format=json",
               "-f", "null", "-"])
    text = out.stderr.decode(errors="replace")
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", text, re.DOTALL)
    if not m:
        return None
    data = json.loads(m.group(0))
    try:
        if float(data["input_i"]) < -70:  # тиша — нормалізувати нічого
            return None
    except ValueError:  # "-inf"
        return None
    return data


def integrated_lufs(data: bytes) -> float:
    """Інтегрована гучність (EBU R128) — для перевірки результату."""
    with tempfile.NamedTemporaryFile(suffix=".media") as f:
        f.write(data)
        f.flush()
        out = run([*FF, "-i", f.name, "-vn", "-af", "ebur128=framelog=quiet", "-f", "null",
                   "-"])
    found = re.findall(r"I:\s+(-?[\d.]+|-inf) LUFS", out.stderr.decode(errors="replace"))
    if not found or found[-1] == "-inf":
        return float("-inf")
    return float(found[-1])


def render_final(video: list[FinalVideo], audio: list[FinalAudio], aspect: str = "16:9",
                 grain: int = 4, lut_text: str | None = None) -> FinalResult:
    """US-007-03: кліпи → 1080p @25 fps з LUT і зерном; звук → loudnorm −14 LUFS → MP4."""
    if not video:
        raise RenderError("Таймлайн порожній")
    size = SIZES.get(aspect, SIZES["16:9"])
    with tempfile.TemporaryDirectory() as d:
        wd = Path(d)
        lut = None
        if lut_text:
            lut = wd / "grade.cube"
            lut.write_text(lut_text)
        segs = [_segment(v, i, wd, size, lut, max(0, min(int(grain), 30)))
                for i, v in enumerate(video)]
        lst = wd / "list.txt"
        lst.write_text("".join(f"file '{p.name}'\n" for p in segs))
        body = wd / "video.mp4"
        run([*FF, "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(body)])
        total = sum(max(1, frames(v.duration)) for v in video) / FPS
        mix = _mix(audio, total, wd)
        measured = measure_loudnorm(mix)
        final = wd / "final.mp4"
        af = (_loudnorm_filter(measured) + ",aresample=48000") if measured else "anull"
        run([*FF, "-i", str(body), "-i", str(mix), "-map", "0:v", "-map", "1:a", "-c:v", "copy",
             "-af", af, "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags",
             "+faststart", "-shortest", str(final)])
        return FinalResult(final.read_bytes(), round(total, 3),
                           {"measured": measured, "target_lufs": TARGET_LUFS})
