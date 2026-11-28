"""T3: FFmpeg для Shorts — кроп за ключами (FR-008-01), субтитри й плашка (FR-008-02), гучність."""

import subprocess
import tempfile
from pathlib import Path

import pytest

from app.assembly.render import TARGET_LUFS, integrated_lufs
from app.shorts import render as sr
from app.storyboard.render import probe_video
from app.voice.timing import Cue


def lavfi(graph: str, seconds: float, audio: bool = True) -> bytes:
    """Тестове джерело 1920×1080 з графа lavfi (+ тон −30 dB)."""
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "src.mp4"
        cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", graph]
        if audio:
            cmd += ["-f", "lavfi", "-i", "sine=f=440:r=48000,volume=-30dB"]
        cmd += ["-t", str(seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "25"]
        cmd += ["-c:a", "aac"] if audio else []
        subprocess.run([*cmd, str(out)], check=True)
        return out.read_bytes()


def pixel(video: bytes, t: float, x: int, y: int, w: int = 1, h: int = 1) -> tuple[int, ...]:
    """Середній колір області (x, y, w, h) кадру в момент t."""
    with tempfile.NamedTemporaryFile(suffix=".mp4") as f:
        f.write(video)
        f.flush()
        out = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(t), "-i", f.name,
                              "-frames:v", "1", "-vf", (f"format=rgb24,crop={w}:{h}:{x}:{y},"
                              "scale=1:1:flags=area"), "-f", "rawvideo", "-"],
                             capture_output=True, check=True).stdout
    return tuple(out[:3])


@pytest.fixture(scope="module")
def halves() -> bytes:  # ліва половина червона, права — синя
    return lavfi("color=red:s=960x1080:r=25[l];color=blue:s=960x1080:r=25[r];"
                 "[l][r]hstack", 6.0)


def test_keys_and_expression():
    keys = sr.normalize_keys([{"t": 9, "x": 2}, {"t": -1, "x": 0.2}, {"t": 1, "x": 0.4}], 4.0)
    assert keys == [{"t": 0.0, "x": 0.2}, {"t": 1.0, "x": 0.4}, {"t": 4.0, "x": 1.0}]
    assert sr.x_at(keys, 0.5) == pytest.approx(0.3) and sr.x_at(keys, 10) == 1.0
    assert sr.normalize_keys([], 3) == [{"t": 0.0, "x": 0.5}]
    assert sr.crop_width(1920, 1080) == 608
    expr = sr.crop_x_expr(keys, 1920, 608)
    assert expr.startswith("if(lt(t,0.0),80.0,") and "1312" in expr  # 1.0 → правий край


def test_crop_follows_keyframes(halves):  # FR-008-01
    out = sr.render_short(halves, 1.0, 5.0, [{"t": 0, "x": 0.0}, {"t": 4, "x": 1.0}])
    info = probe_video(out.video)
    assert (info["width"], info["height"]) == (1080, 1920) and out.cropped
    assert info["duration_s"] == pytest.approx(4.0, abs=0.06) and out.duration_s == 4.0
    r0, _, b0 = pixel(out.video, 0.1, 540, 960, 2, 2)
    r1, _, b1 = pixel(out.video, 3.8, 540, 960, 2, 2)
    assert r0 > 200 and b0 < 60  # спершу рамка зліва — червоне
    assert b1 > 200 and r1 < 60  # наприкінці — справа, синє
    assert integrated_lufs(out.video) == pytest.approx(TARGET_LUFS, abs=1.5)


def test_subtitles_and_banner_burned_in_safe_zones():  # FR-008-02
    black = lavfi("color=black:s=1920x1080:r=25", 4.0)
    cues = sr.window_cues([Cue(0.5, 1.5, "поза вікном"), Cue(1.5, 3.5, "Ой, вже ранок!")],
                          1.0, 4.0)
    assert [(c.start_s, c.end_s) for c in cues] == [(0.0, 0.5), (0.5, 2.5)]
    ass = sr.ass_document(cues, 3.0, {"color": "#FFFF00"}, "Повна серія на каналі", 1.0)
    assert "PlayResY: 1920" in ass and "&H0000FFFF" in ass and "Banner" in ass
    out = sr.render_short(black, 1.0, 4.0, None, ass)
    bottom = 1920 - sr.SAFE["bottom"] - 140  # смуга субтитрів над нижньою безпечною зоною
    assert sum(pixel(out.video, 1.5, 200, bottom, 680, 120)) > 15  # жовтий текст
    assert sum(pixel(out.video, 1.5, 200, 1920 - 300, 680, 200)) < 6  # зона інтерфейсу чиста
    banner = pixel(out.video, 2.7, 300, sr.SAFE["top"] + 60, 480, 40)
    assert banner[0] > 150 and banner[2] < 140  # червона плашка вгорі
    assert sum(pixel(out.video, 1.5, 300, sr.SAFE["top"] + 60, 480, 40)) < 6  # лише наприкінці


def test_vertical_source_is_not_cropped_and_silent_ok():  # US-008-03
    src = lavfi("color=green:s=1080x1920:r=25", 2.0, audio=False)
    out = sr.render_short(src, 0.0, 2.0)
    assert not out.cropped and probe_video(out.video)["has_audio"]


def test_preview_frame(halves):
    jpg = sr.preview_frame(halves, 1.0, 1.0)
    assert jpg[:2] == b"\xff\xd8"
