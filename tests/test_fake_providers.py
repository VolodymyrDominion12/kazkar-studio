from app.providers.fake import FakeLLM, FakeVideo
from app.schemas import ShotListOut


async def test_fake_llm_shotlist_is_deterministic():  # AC-002-02
    a = await FakeLLM().structured("", "ідея", ShotListOut)
    b = await FakeLLM().structured("", "ідея", ShotListOut)
    assert a.value == b.value and len(a.value.shots) == 3
    assert a.cost_usd == 0


async def test_fake_video_reports_cost():  # FR-010-01
    r = await FakeVideo().image_to_video(b"", "test", duration_s=5)
    assert r.cost_usd == 0.5
    assert r.duration_s == 5
    assert r.commercial_ok
