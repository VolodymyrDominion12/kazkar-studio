"""T4: фінальний рендер FFmpeg (FR-007-03) — 1080p, LUT, зерно, loudnorm −14 LUFS."""

import pytest

from app.assembly import render as ff
from app.providers.fake import png
from app.storyboard.render import Segment, probe_video, render_animatic
from app.voice.audio import tone_wav


@pytest.fixture(scope="module")
def clip() -> bytes:
    return render_animatic([Segment(4.0, "pan", png(64, 36, 5))], [], None, "16:9", False).video


def test_default_lut_is_valid_cube():
    cube = ff.default_lut(5)
    assert ff.valid_cube(cube) and len(cube.strip().splitlines()) == 2 + 5 ** 3
    assert not ff.valid_cube("hello")


def test_final_render_1080p_and_loudness(clip):  # US-007-03, FR-007-03
    video = [ff.FinalVideo(png(64, 36, 1), 1.0, still=True, grade=False),
             ff.FinalVideo(clip, 3.0, source_in=0.5),
             ff.FinalVideo(None, 1.0)]
    audio = [ff.FinalAudio(tone_wav(2.5), 1.3, 2.5),
             ff.FinalAudio(tone_wav(1.0, freq=330), 1.0, 4.0, volume=0.3, loop=True,
                           fade_out=1.0)]
    out = ff.render_final(video, audio, "16:9", grain=6, lut_text=ff.default_lut(9))
    info = probe_video(out.video)
    assert (info["width"], info["height"]) == (1920, 1080) and info["has_audio"]
    assert info["duration_s"] == pytest.approx(5.0, abs=0.05) and out.duration_s == 5.0
    assert ff.integrated_lufs(out.video) == pytest.approx(ff.TARGET_LUFS, abs=1.5)
    assert out.loudness["measured"]["input_i"]


def test_vertical_and_silent(clip):
    out = ff.render_final([ff.FinalVideo(clip, 2.0)], [], "9:16", grain=0)
    info = probe_video(out.video)
    assert (info["width"], info["height"]) == (1080, 1920)
    assert out.loudness["measured"] is None  # тиша — нічого нормалізувати


def test_postprocess_helpers(clip):  # FR-007-02
    assert ff.media_info(ff.deflicker(clip))["duration_s"] == pytest.approx(4.0, abs=0.1)
    wav = ff.extract_audio(clip)
    assert wav.startswith(b"RIFF")


def test_empty_timeline():
    with pytest.raises(ff.RenderError):
        ff.render_final([], [])
