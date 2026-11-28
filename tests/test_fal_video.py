"""T2–T3: SDK fal (повтори FR-006-06), відеомоделі й ліпсінк — без мережі й витрат."""

import httpx
import pytest

from app.providers.fake import png
from app.providers.fal_common import FalError
from app.providers.fal_video import (
    VIDEO_MODELS,
    FalLipSync,
    FalVideo,
    VideoError,
    billed_duration,
)
from app.voice.audio import probe_duration, tone_wav
from fal_fakes import FakeFalClient, http_error, session

FRAME = png(16, 9, 1)


@pytest.mark.parametrize(("key", "d", "billed"), [
    ("kling-v3-standard", 2.0, 3.0), ("kling-v3-standard", 5.2, 6.0),
    ("kling-v3-standard", 20, 15.0), ("seedance-2", 2.0, 4.0), ("wan-2.2", 5.0, 5.0625),
    ("wan-2.2", 30.0, 161 / 16), ("wan-2.2", 0.5, 17 / 16),
])
def test_billed_duration(key, d, billed):
    assert billed_duration(VIDEO_MODELS[key], d) == pytest.approx(billed)


async def test_kling_request_shape_and_cost():  # FR-006-02, FR-006-05
    c = FakeFalClient()
    s, _ = session(c)
    res = await FalVideo(session=s).image_to_video(FRAME, "Їжачок біжить", 4.4,
                                                   model="kling-v3-standard", seed=5,
                                                   negative_prompt="morphing")
    [(endpoint, body)] = c.submits
    assert endpoint == "fal-ai/kling-video/v3/standard/image-to-video"
    assert body["start_image_url"].startswith("https://v3b.fal.media/") and "image_url" not in body
    assert body["duration"] == "5" and body["generate_audio"] is False
    assert body["negative_prompt"] == "morphing" and "seed" not in body  # у Kling v3 немає seed
    assert c.uploads[0][1] == "image/png"
    assert res.cost_usd == pytest.approx(5 * 0.084) and res.duration_s == 5
    assert res.data.startswith(b"\x00\x00\x00\x18ftyp") and res.commercial_ok


async def test_native_audio_price_and_end_frame():  # FR-006-02, FR-006-01 (last_frame)
    c = FakeFalClient()
    s, _ = session(c)
    res = await FalVideo(session=s).image_to_video(FRAME, "x", 5, last_frame=FRAME,
                                                   native_audio=True, model="kling-v3-pro")
    body = c.submits[0][1]
    assert body["generate_audio"] is True and body["end_image_url"]
    assert res.cost_usd == pytest.approx(5 * 0.168)


async def test_seedance_and_wan_fields():
    c = FakeFalClient()
    s, _ = session(c)
    v = FalVideo(session=s)
    await v.image_to_video(FRAME, "x", 3, model="seedance-2", aspect="9:16", seed=3)
    await v.image_to_video(FRAME, "x", 5, model="wan-2.2", seed=3)
    seed_body, wan_body = c.submits[0][1], c.submits[1][1]
    assert seed_body["image_url"] and seed_body["duration"] == "4"
    assert seed_body["resolution"] == "720p" and seed_body["aspect_ratio"] == "9:16"
    assert "seed" not in seed_body  # seed у Seedance 2.0 не підтверджено
    assert wan_body["num_frames"] == 81 and wan_body["frames_per_second"] == 16
    assert wan_body["seed"] == 3 and "duration" not in wan_body and "generate_audio" not in wan_body


async def test_unknown_model():
    s, _ = session(FakeFalClient())
    with pytest.raises(VideoError, match="Невідома відеомодель"):
        await FalVideo(session=s).image_to_video(FRAME, "x", 3, model="sora")


async def test_network_errors_retry_with_backoff():  # FR-006-06
    c = FakeFalClient(submit_errors=[httpx.ConnectError("down"), http_error(503)])
    s, sleeps = session(c)
    await FalVideo(session=s).image_to_video(FRAME, "x", 3)
    assert len(c.submits) == 1 and sleeps == [1.0, 2.0]


async def test_gives_up_after_three_attempts():
    c = FakeFalClient(submit_errors=[httpx.ConnectError("down")] * 3)
    s, sleeps = session(c)
    with pytest.raises(VideoError, match="після 3 спроб"):
        await FalVideo(session=s).image_to_video(FRAME, "x", 3)
    assert sleeps == [1.0, 2.0]


async def test_client_errors_are_not_retried():
    c = FakeFalClient(submit_errors=[http_error(422)])
    s, sleeps = session(c)
    with pytest.raises(VideoError):
        await FalVideo(session=s).image_to_video(FRAME, "x", 3)
    assert sleeps == []


async def test_result_wait_retried_without_resubmitting():  # без подвійної оплати
    c = FakeFalClient(get_errors=[httpx.ReadTimeout("slow")])
    s, sleeps = session(c)
    await FalVideo(session=s).image_to_video(FRAME, "x", 3)
    assert len(c.submits) == 1 and c.gets == 2 and sleeps == [1.0]


async def test_bad_result_not_retried():
    c = FakeFalClient(result={"video": {}})
    s, sleeps = session(c)
    with pytest.raises(VideoError, match="не повернув відео"):
        await FalVideo(session=s).image_to_video(FRAME, "x", 3)
    assert len(c.submits) == 1 and sleeps == []


async def test_lipsync_pads_short_audio():  # US-006-04
    c = FakeFalClient(result={"video": {"url": "https://v3.fal.media/x.mp4"}, "duration": 4.0})
    s, _ = session(c)
    res = await FalLipSync(session=s).lipsync(FRAME, tone_wav(1.5))
    [(endpoint, body)] = c.submits
    assert endpoint == "bytedance/omnihuman/v2"
    assert set(body) == {"image_url", "audio_url"}
    audio = next(u for u in c.uploads if u[1] == "audio/wav")[0]
    assert probe_duration(audio) == pytest.approx(4.0, abs=0.05)  # доповнено до 4 с
    assert res.cost_usd == pytest.approx(4.0 * 0.105) and res.params["padded"]
    assert FalLipSync(session=s).estimate_cost(10) == pytest.approx(1.05)


def test_fal_error_is_exception():
    assert issubclass(FalError, Exception)
