"""T2: адаптери fal для spec 007 (ACE-Step, MMAudio, SeedVR2, RIFE) і локальна постобробка."""

import pytest

from app.assembly.render import media_info
from app.providers import registry
from app.providers.fake import png
from app.providers.fal_post import (
    INTERPOLATE_ENDPOINT,
    MUSIC_ENDPOINT,
    SFX_ENDPOINT,
    UPSCALE_ENDPOINT,
    FalInterpolate,
    FalMusic,
    FalSfx,
    FalUpscale,
    PostError,
)
from app.providers.local_post import LocalInterpolate, LocalUpscale
from app.storyboard.render import Segment, render_animatic
from app.voice.audio import tone_wav
from fal_fakes import FakeFalClient, session


@pytest.fixture(scope="module")
def clip() -> bytes:
    return render_animatic([Segment(2.0, "pan", png(64, 36, 2))], [], None, "16:9", False).video


async def test_ace_step_music():  # US-007-02
    c = FakeFalClient(result={"audio": {"url": "https://v3.fal.media/m.wav",
                                        "content_type": "audio/wav"}, "seed": 9, "tags": "lofi"})
    s, _ = session(c, media=tone_wav(0.5))
    res = await FalMusic(session=s).music("ніжна колискова, дзвіночки", 61.3, seed=4)
    [(endpoint, body)] = c.submits
    assert endpoint == MUSIC_ENDPOINT
    assert body == {"prompt": "ніжна колискова, дзвіночки", "duration": 61.3,
                    "instrumental": True, "seed": 4}
    assert res.mime == "audio/wav" and res.seed == 9 and res.duration_s == 61.3
    assert res.cost_usd == pytest.approx(61.3 * 0.0005, abs=1e-4) and res.commercial_ok


async def test_mmaudio_foley_is_noncommercial(clip):  # ст. 6: ваги CC BY-NC 4.0
    c = FakeFalClient(result={"video": {"url": "https://v3.fal.media/f.mp4"}})
    s, _ = session(c, media=clip)
    res = await FalSfx(session=s).foley(clip, "кроки по листю", 2.0)
    [(endpoint, body)] = c.submits
    assert endpoint == SFX_ENDPOINT and body["video_url"].startswith("https://v3b.fal.media/")
    assert body["prompt"] == "кроки по листю" and body["duration"] == 2.0
    assert c.uploads[0][1] == "video/mp4"
    assert res.mime == "audio/wav" and res.data.startswith(b"RIFF")  # аудіо витягнуто з відео
    assert (res.license, res.commercial_ok) == ("cc-by-nc-4.0", False)


async def test_seedvr_upscale_and_rife(clip):  # FR-007-02
    c = FakeFalClient()
    s, _ = session(c, media=clip)
    up = await FalUpscale(session=s).upscale(clip)
    fi = await FalInterpolate(session=s).interpolate(clip, factor=3)
    (e1, b1), (e2, b2) = c.submits
    assert e1 == UPSCALE_ENDPOINT and b1["upscale_mode"] == "target"
    assert b1["target_resolution"] == "1080p" and b1["output_format"] == "X264 (.mp4)"
    assert e2 == INTERPOLATE_ENDPOINT and b2["num_frames"] == 2 and b2["use_calculated_fps"]
    assert up.cost_usd == pytest.approx(2.0 * 0.05) and fi.cost_usd == pytest.approx(2.0 * 0.01)


async def test_missing_file_is_error():
    s, _ = session(FakeFalClient(result={"audio": {}}))
    with pytest.raises(PostError, match="не повернув"):
        await FalMusic(session=s).music("x", 10)


async def test_local_post_is_real_ffmpeg(clip):
    up = await LocalUpscale().upscale(clip, aspect="16:9")
    assert media_info(up.data)["width"] == 1920 and up.provider == "ffmpeg"
    fi = await LocalInterpolate().interpolate(clip, factor=2)
    assert media_info(fi.data)["fps"] == 50 and fi.commercial_ok


def test_registry_local_without_keys():
    assert registry.available("upscale") == ["ffmpeg"]
    assert registry.get("upscale").name == "ffmpeg" and registry.get("music").name == "fake"
    with pytest.raises(registry.ProviderUnavailable, match="FAL_KEY"):
        registry.get_strict("interpolate", "fal")
