"""FFmpeg-рендер аніматика (FR-005-02): Ken Burns за камерою шоту, склейка, звук."""

import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from app.voice.audio import AudioError, _run

FPS = 25
SIZES = {"16:9": (1280, 720), "9:16": (720, 1280)}
PLACEHOLDER_RGB = "0x9a9590"
MUSIC_VOLUME = 0.15


def motion(camera: str) -> str:
    """Камера шоту → тип руху Ken Burns."""
    c = camera.strip().lower()
    if "pull" in c or "out" in c:
        return "pull_out"
    if "pan" in c or "tracking" in c or "orbit" in c:
        return "pan"
    if "tilt" in c:
        return "tilt"
    if "push" in c or "zoom" in c or "dolly" in c:
        return "push_in"
    return "subtle"  # locked-off / static — ледь помітний наїзд, щоб кадр «жив»


def zoompan_expr(kind: str, frames: int, w: int, h: int) -> str:
    n = max(frames - 1, 1)
    center = "x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
    z = {
        "push_in": f"z='1+0.10*on/{n}':{center}",
        "pull_out": f"z='1.10-0.10*on/{n}':{center}",
        "pan": f"z=1.10:x='(iw-iw/zoom)*on/{n}':y='ih/2-(ih/zoom/2)'",
        "tilt": f"z=1.10:x='iw/2-(iw/zoom/2)':y='(ih-ih/zoom)*(1-on/{n})'",
        "subtle": f"z='1+0.03*on/{n}':{center}",
    }[kind]
    return f"zoompan={z}:d={frames}:s={w}x{h}:fps={FPS}"


@dataclass
class Segment:
    duration_s: float
    camera: str
    image: bytes | None  # None → плейсхолдер


@dataclass
class Voice:
    start_s: float
    audio: bytes


@dataclass
class RenderResult:
    video: bytes
    duration_s: float
    segments: list[bytes] = field(default_factory=list)


def render_segment(seg: Segment, aspect: str, workdir: Path, index: int) -> Path:
    w, h = SIZES.get(aspect, SIZES["16:9"])
    frames = max(1, round(seg.duration_s * FPS))
    out = workdir / f"seg_{index:03d}.mp4"
    enc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
           "-r", str(FPS), "-frames:v", str(frames), "-an"]
    if seg.image is None:
        _run(["ffmpeg", "-hide_banner", "-nostdin", "-y", "-f", "lavfi",
              "-i", f"color=c={PLACEHOLDER_RGB}:s={w}x{h}:r={FPS}", *enc, str(out)])
        return out
    src = workdir / f"frame_{index:03d}.img"
    src.write_bytes(seg.image)
    # 1.5× запас роздільності: zoompan не «мильніє» на наїзді
    bw, bh = int(w * 1.5) // 2 * 2, int(h * 1.5) // 2 * 2
    vf = (f"scale={bw}:{bh}:force_original_aspect_ratio=increase,crop={bw}:{bh},"
          f"{zoompan_expr(motion(seg.camera), frames, w, h)},format=yuv420p")
    _run(["ffmpeg", "-hide_banner", "-nostdin", "-y", "-i", str(src), "-vf", vf, *enc, str(out)])
    return out


def _audio_track(voices: list[Voice], music: bytes | None, total_s: float,
                 workdir: Path) -> Path:
    out = workdir / "audio.m4a"
    inputs: list[str] = []
    filters: list[str] = []
    labels: list[str] = []
    for i, v in enumerate(voices):
        p = workdir / f"voice_{i:03d}.audio"
        p.write_bytes(v.audio)
        inputs += ["-i", str(p)]
        ms = max(0, round(v.start_s * 1000))
        filters.append(f"[{i}:a]aresample=48000,aformat=channel_layouts=mono,"
                       f"adelay={ms}:all=1[v{i}]")
        labels.append(f"[v{i}]")
    if music:
        p = workdir / "music.audio"
        p.write_bytes(music)
        inputs += ["-stream_loop", "-1", "-i", str(p)]
        mi = len(voices)
        filters.append(f"[{mi}:a]aresample=48000,aformat=channel_layouts=mono,"
                       f"volume={MUSIC_VOLUME}[m]")
        labels.append("[m]")
    # Тиха «підкладка» на всю довжину: гарантує точну тривалість доріжки
    si = len(voices) + (1 if music else 0)
    inputs += ["-f", "lavfi", "-t", f"{total_s:.3f}", "-i", "anullsrc=r=48000:cl=mono"]
    labels.append(f"[{si}:a]")
    filters.append(f"{''.join(labels)}amix=inputs={len(labels)}:normalize=0:duration=longest,"
                   f"atrim=0:{total_s:.3f}[out]")
    _run(["ffmpeg", "-hide_banner", "-nostdin", "-y", *inputs, "-filter_complex",
          ";".join(filters), "-map", "[out]", "-c:a", "aac", "-b:a", "128k", str(out)])
    return out


def render_animatic(segments: list[Segment], voices: list[Voice], music: bytes | None = None,
                    aspect: str = "16:9", keep_segments: bool = True) -> RenderResult:
    """Сегменти шотів → concat → звук → MP4 (H.264 + AAC, faststart)."""
    if not segments:
        raise AudioError("Немає шотів для аніматика")
    with tempfile.TemporaryDirectory() as d:
        wd = Path(d)
        seg_paths = [render_segment(s, aspect, wd, i) for i, s in enumerate(segments)]
        lst = wd / "list.txt"
        lst.write_text("".join(f"file '{p.name}'\n" for p in seg_paths))
        video = wd / "video.mp4"
        _run(["ffmpeg", "-hide_banner", "-nostdin", "-y", "-f", "concat", "-safe", "0",
              "-i", str(lst), "-c", "copy", str(video)])
        total = round(sum(max(1, round(s.duration_s * FPS)) for s in segments) / FPS, 3)
        audio = _audio_track(voices, music, total, wd)
        final = wd / "animatic.mp4"
        _run(["ffmpeg", "-hide_banner", "-nostdin", "-y", "-i", str(video), "-i", str(audio),
              "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "copy",
              "-movflags", "+faststart", "-shortest", str(final)])
        return RenderResult(
            video=final.read_bytes(), duration_s=total,
            segments=[p.read_bytes() for p in seg_paths] if keep_segments else [],
        )


def probe_video(data: bytes) -> dict:
    """Ширина, висота, тривалість і чи є аудіо — для тестів і перевірок."""
    import json

    with tempfile.NamedTemporaryFile(suffix=".mp4") as f:
        f.write(data)
        f.flush()
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                              "stream=codec_type,width,height:format=duration", "-of", "json",
                              f.name], capture_output=True, check=True)
    info = json.loads(out.stdout)
    video = next(s for s in info["streams"] if s["codec_type"] == "video")
    return {"width": video["width"], "height": video["height"],
            "duration_s": float(info["format"]["duration"]),
            "has_audio": any(s["codec_type"] == "audio" for s in info["streams"])}
