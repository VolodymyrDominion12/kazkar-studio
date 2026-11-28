"""T3: справжній FFmpeg-рендер аніматика (FR-005-02) на Fake-кадрах і Fake-голосі."""

import time

import pytest

from app.providers.fake import png
from app.storyboard.render import (
    Segment,
    Voice,
    motion,
    probe_video,
    render_animatic,
    zoompan_expr,
)
from app.voice.audio import probe_duration, tone_wav


@pytest.mark.parametrize(("camera", "kind"), [
    ("slow push-in", "push_in"), ("slow pull-out", "pull_out"), ("gentle pan", "pan"),
    ("tracking", "pan"), ("tilt", "tilt"), ("locked-off", "subtle"), ("", "subtle"),
])
def test_motion_from_camera(camera, kind):
    assert motion(camera) == kind


def test_zoompan_expr():
    e = zoompan_expr("push_in", 101, 1280, 720)
    assert "z='1+0.10*on/100'" in e and "d=101" in e and "s=1280x720" in e and "fps=25" in e


def test_render_animatic_with_voice_and_music():
    segs = [Segment(2.0, "slow push-in", png(640, 360, 1)),
            Segment(1.5, "gentle pan", png(640, 360, 2)),
            Segment(1.0, "locked-off", None)]  # шот без кадру → плейсхолдер
    voices = [Voice(2.3, tone_wav(0.8, freq=300))]
    res = render_animatic(segs, voices, music=tone_wav(1.0, freq=110))
    info = probe_video(res.video)
    assert (info["width"], info["height"]) == (1280, 720)
    assert info["has_audio"]
    assert info["duration_s"] == pytest.approx(4.5, abs=0.15)
    assert res.duration_s == pytest.approx(4.5, abs=0.05)
    assert len(res.segments) == 3
    assert probe_video(res.segments[1])["duration_s"] == pytest.approx(1.5, abs=0.1)


def test_vertical_aspect():
    res = render_animatic([Segment(1.0, "locked-off", png(360, 640, 3))], [], aspect="9:16",
                          keep_segments=False)
    info = probe_video(res.video)
    assert (info["width"], info["height"]) == (720, 1280) and res.segments == []


def test_audio_track_length_matches_video_without_voice():
    res = render_animatic([Segment(2.0, "locked-off", png(64, 36, 4))], [])
    assert probe_video(res.video)["has_audio"]
    assert probe_duration(res.video) == pytest.approx(2.0, abs=0.15)


def test_render_speed_budget():  # FR-005-02: ≤ 30 с рендеру на хвилину матеріалу
    segs = [Segment(5.0, cam, png(640, 360, i)) for i, cam in
            enumerate(["slow push-in", "gentle pan", "locked-off", "slow pull-out"])]
    t = time.perf_counter()
    res = render_animatic(segs, [], keep_segments=False)
    elapsed = time.perf_counter() - t
    per_minute = elapsed / res.duration_s * 60
    assert per_minute <= 30, f"{per_minute:.1f} с рендеру на хвилину"
