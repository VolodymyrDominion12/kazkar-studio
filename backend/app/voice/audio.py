"""Аудіоутиліти: тривалість (ffprobe), обробка завантажень (FFmpeg), WAV для Fake-голосу."""

import io
import json
import math
import struct
import subprocess
import tempfile
import wave
from pathlib import Path

SAMPLE_RATE = 48_000

# US-003-03: обрізати тишу з обох кінців (через areverse) і нормалізувати гучність до −16 LUFS
CLEAN_FILTER = (
    "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.05,"
    "areverse,"
    "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.05,"
    "areverse,"
    "loudnorm=I=-16:TP=-1.5:LRA=11"
)


class AudioError(Exception):
    pass


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, check=True, timeout=120)
    except FileNotFoundError as e:
        raise AudioError(f"Не знайдено {cmd[0]} — встановіть FFmpeg") from e
    except subprocess.CalledProcessError as e:
        tail = e.stderr.decode(errors="replace")[-400:]
        raise AudioError(f"{cmd[0]} не зміг обробити файл: {tail}") from e


def probe_duration(data: bytes) -> float:
    """FR-003-02: тривалість у секундах через ffprobe (будь-який формат)."""
    with tempfile.NamedTemporaryFile(suffix=".audio") as f:
        f.write(data)
        f.flush()
        out = _run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                    "-of", "json", f.name])
    try:
        return round(float(json.loads(out.stdout)["format"]["duration"]), 3)
    except (KeyError, ValueError) as e:
        raise AudioError("Не вдалося визначити тривалість аудіо") from e


def clean_recording(data: bytes, suffix: str = ".bin") -> bytes:
    """Власний запис → обрізана тиша + нормалізація → WAV 48 kHz mono."""
    with tempfile.TemporaryDirectory() as d:
        src, dst = Path(d) / f"in{suffix}", Path(d) / "out.wav"
        src.write_bytes(data)
        _run(["ffmpeg", "-hide_banner", "-nostdin", "-y", "-i", str(src), "-af", CLEAN_FILTER,
              "-ar", str(SAMPLE_RATE), "-ac", "1", "-c:a", "pcm_s16le", str(dst)])
        out = dst.read_bytes()
    try:
        duration = probe_duration(out)
    except AudioError:  # після обрізання не лишилось жодного семпла
        duration = 0.0
    if duration < 0.1:
        raise AudioError("Після обрізання тиші запис порожній — перевірте мікрофон")
    return out


def tone_wav(duration_s: float, freq: float = 220.0, silence_s: tuple[float, float] = (0, 0),
             rate: int = SAMPLE_RATE) -> bytes:
    """Простий WAV: тиша + тихий тон + тиша. Для Fake-голосу й тестів."""
    lead, tail = silence_s
    frames = bytearray()
    for i in range(int(lead * rate)):
        frames += struct.pack("<h", 0)
    for i in range(int(duration_s * rate)):
        frames += struct.pack("<h", int(6000 * math.sin(2 * math.pi * freq * i / rate)))
    for i in range(int(tail * rate)):
        frames += struct.pack("<h", 0)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))
    return buf.getvalue()


def pad_to_wav(data: bytes, min_s: float) -> bytes:
    """Доповнити аудіо тишею до min_s (вимога деяких моделей ліпсінку)."""
    with tempfile.TemporaryDirectory() as d:
        src, dst = Path(d) / "in.audio", Path(d) / "out.wav"
        src.write_bytes(data)
        _run(["ffmpeg", "-hide_banner", "-nostdin", "-y", "-i", str(src), "-af",
              f"apad=whole_dur={min_s:.3f}", "-ar", str(SAMPLE_RATE), "-ac", "1",
              "-c:a", "pcm_s16le", str(dst)])
        return dst.read_bytes()


def mix_at(clips: list[tuple[float, bytes]], total_s: float) -> bytes:
    """Звести кліпи на їхні позиції (с) в одну WAV-доріжку тривалістю total_s."""
    with tempfile.TemporaryDirectory() as d:
        inputs, filters, labels = [], [], []
        for i, (start, data) in enumerate(clips):
            p = Path(d) / f"c{i}.audio"
            p.write_bytes(data)
            inputs += ["-i", str(p)]
            filters.append(f"[{i}:a]aresample={SAMPLE_RATE},aformat=channel_layouts=mono,"
                           f"adelay={max(0, round(start * 1000))}:all=1[a{i}]")
            labels.append(f"[a{i}]")
        n = len(clips)
        inputs += ["-f", "lavfi", "-t", f"{total_s:.3f}", "-i",
                   f"anullsrc=r={SAMPLE_RATE}:cl=mono"]
        labels.append(f"[{n}:a]")
        filters.append(f"{''.join(labels)}amix=inputs={len(labels)}:normalize=0:"
                       f"duration=longest,atrim=0:{total_s:.3f}[out]")
        dst = Path(d) / "mix.wav"
        _run(["ffmpeg", "-hide_banner", "-nostdin", "-y", *inputs, "-filter_complex",
              ";".join(filters), "-map", "[out]", "-c:a", "pcm_s16le", str(dst)])
        return dst.read_bytes()
