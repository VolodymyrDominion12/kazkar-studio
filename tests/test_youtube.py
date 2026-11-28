"""T2: адаптер YouTube Data API v3 (сирий HTTP) на httpx.MockTransport — без мережі."""

import json
import time
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from app.config import get_settings
from app.providers import youtube
from app.providers.base import PublishError, UploadMeta
from app.providers.youtube import YouTubePublisher

SESSION = "https://www.googleapis.com/upload/youtube/v3/videos?upload_id=abc"
KB256 = 256 * 1024


@pytest.fixture(autouse=True)
def creds_env(monkeypatch):
    monkeypatch.setenv("YOUTUBE_CLIENT_ID", "cid")
    monkeypatch.setenv("YOUTUBE_CLIENT_SECRET", "secret")
    monkeypatch.setattr(youtube, "CHUNK", KB256)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


class Fake:
    """Мінімальний «Google»: токени, resumable-сесія, решта методів."""

    def __init__(self, total: int, fail_once_at: int | None = None):
        self.total, self.received, self.calls = total, 0, []
        self.fail_once_at, self.start_body = fail_once_at, None

    def __call__(self, req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        self.calls.append((req.method, url.split("?")[0], dict(req.headers)))
        if url.startswith(youtube.TOKEN_URL):
            form = parse_qs(req.content.decode())
            assert form["client_id"] == ["cid"] and form["client_secret"] == ["secret"]
            if form["grant_type"] == ["authorization_code"]:
                return httpx.Response(200, json={"access_token": "a1", "refresh_token": "r1",
                                                 "expires_in": 3600})
            return httpx.Response(200, json={"access_token": "a2", "expires_in": 3600})
        if req.method == "POST" and "/upload/youtube/v3/videos" in url:
            assert parse_qs(urlparse(url).query)["uploadType"] == ["resumable"]
            assert req.headers["x-upload-content-length"] == str(self.total)
            self.start_body = json.loads(req.content)
            return httpx.Response(200, headers={"Location": SESSION})
        if req.method == "PUT" and url == SESSION:
            rng = req.headers["content-range"]
            if rng.startswith("bytes */"):  # запит стану сесії
                if self.received >= self.total:
                    return httpx.Response(201, json={"id": "vid123"})
                return httpx.Response(308, headers={"Range": f"bytes=0-{self.received - 1}"}
                                      if self.received else {})
            first, last = (int(x) for x in rng.split(" ")[1].split("/")[0].split("-"))
            assert first == self.received, "байти мають іти без пропусків і перекриттів"
            assert len(req.content) == last - first + 1
            if self.fail_once_at == first:
                self.fail_once_at = None
                return httpx.Response(503)
            self.received = last + 1
            if self.received >= self.total:
                return httpx.Response(201, json={"id": "vid123"})
            return httpx.Response(308, headers={"Range": f"bytes=0-{last}"})
        if "/thumbnails/set" in url:
            assert req.headers["content-type"] == "image/jpeg"
            return httpx.Response(200, json={"items": [{"default": {}}]})
        if "/playlistItems" in url:
            body = json.loads(req.content)
            assert body["snippet"]["resourceId"] == {"kind": "youtube#video", "videoId": "vid123"}
            return httpx.Response(200, json={"id": "pli"})
        if "/videos" in url and req.method == "GET":
            return httpx.Response(200, json={"items": [{"id": "vid123", "status": {
                "uploadStatus": "processed", "privacyStatus": "private",
                "publishAt": "2026-12-01T10:00:00Z"},
                "processingDetails": {"processingStatus": "succeeded"}}]})
        if "/channels" in url:
            return httpx.Response(200, json={"items": [{"id": "UC1", "snippet": {"title": "Казкар"}}]})
        return httpx.Response(404, json={"error": {"message": "not found"}})


def publisher(fake: Fake) -> YouTubePublisher:
    p = YouTubePublisher()
    p.transport = httpx.MockTransport(fake)
    p.backoff_s = 0
    return p


def creds() -> dict:
    return {"refresh_token": "r1", "access_token": "a1", "expires_at": time.time() + 3600}


def test_auth_url_and_exchange():  # US-009-01
    url = YouTubePublisher().auth_url("st4te", "http://localhost:8000/publish/youtube/callback")
    q = parse_qs(urlparse(url).query)
    assert url.startswith(youtube.AUTH_URL) and q["access_type"] == ["offline"]
    assert q["state"] == ["st4te"] and "youtube.upload" in q["scope"][0]
    c = pytest.importorskip("asyncio").run(publisher(Fake(0)).exchange_code("code", "http://x"))
    assert c["refresh_token"] == "r1" and c["expires_at"] > time.time()


async def test_resumable_upload_with_meta():  # FR-009-01..03, FR-009-05
    video = bytes(range(256)) * 2600  # 665 600 байт → 3 шматки по 256 КБ
    fake = Fake(len(video))
    progress, sessions = [], []

    async def on_progress(done, total):
        progress.append(done)

    async def on_session(uri):
        sessions.append(uri)

    meta = UploadMeta("Ранок Їжачка", "опис", ["казка"], made_for_kids=True, synthetic=False,
                      privacy="public", publish_at="2026-12-01T10:00:00Z")
    vid = await publisher(fake).upload(creds(), video, meta, on_session=on_session,
                                       on_progress=on_progress)
    assert vid == "vid123" and sessions == [SESSION]
    assert progress == [KB256, 2 * KB256, len(video)]
    st = fake.start_body["status"]
    assert st == {"privacyStatus": "private", "selfDeclaredMadeForKids": True,
                  "containsSyntheticMedia": False, "publishAt": "2026-12-01T10:00:00Z"}
    assert fake.start_body["snippet"]["defaultLanguage"] == "uk"


async def test_resume_and_retry_after_5xx():
    video = b"x" * (3 * KB256 + 10)
    fake = Fake(len(video), fail_once_at=2 * KB256)
    fake.received = KB256  # попередня спроба встигла передати перший шматок
    vid = await publisher(fake).upload(creds(), video, UploadMeta("t"), session=SESSION)
    assert vid == "vid123"
    assert not any(m == "POST" and "videos" in u for m, u, _ in fake.calls)  # нова сесія не потрібна
    puts = [h["content-range"] for m, u, h in fake.calls if m == "PUT"]
    assert puts[0] == f"bytes */{len(video)}" and puts[1].startswith(f"bytes {KB256}-")
    assert f"bytes */{len(video)}" in puts[2:]  # після 503 — запит стану, потім продовження


async def test_token_refresh_thumbnail_playlist_status():
    fake = Fake(0)
    p = publisher(fake)
    c = {"refresh_token": "r1", "access_token": "old", "expires_at": 0}
    st = await p.video_status(c, "vid123")
    assert c["access_token"] == "a2"  # оновлено на місці → сервіс збереже
    assert (st.upload_status, st.processing_status, st.privacy) == ("processed", "succeeded",
                                                                    "private")
    await p.set_thumbnail(c, "vid123", b"\xff\xd8jpg", "image/jpeg")
    await p.add_to_playlist(c, "vid123", "PL1")
    assert (await p.channel(c))["title"] == "Казкар"


async def test_quota_error_is_readable():
    def handler(req):
        return httpx.Response(403, json={"error": {"message": "quota", "errors": [
            {"reason": "quotaExceeded"}]}})
    p = YouTubePublisher()
    p.transport = httpx.MockTransport(handler)
    with pytest.raises(PublishError) as e:
        await p.playlists(creds())
    assert e.value.reason == "quotaExceeded" and "Квоту" in str(e.value)
