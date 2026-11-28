"""YouTube Data API v3 через сирий HTTP (spec 009, FR-009-01).

Перевірено за developers.google.com (28.11.2026): resumable upload (шматки кратні 256 КБ,
308 + Range, статус сесії `bytes */TOTAL`), thumbnails.set, playlistItems.insert, videos.list,
OAuth 2.0 для вебсерверів (`access_type=offline`).
"""

import asyncio
import json
import time
from pathlib import Path
from urllib.parse import urlencode

import httpx

from app.config import get_settings
from app.providers.base import PublishError, RemoteStatus, UploadMeta

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3"
SCOPES = ("https://www.googleapis.com/auth/youtube.upload "
          "https://www.googleapis.com/auth/youtube")
CHUNK = 32 * 256 * 1024  # 8 МБ: кратно 256 КБ
RETRY_STATUSES = {500, 502, 503, 504}

# FR-009-06: вартість методів у квоті (одиниці). videos.insert — окремий ліміт викликів.
QUOTA_COST = {"videos.insert": 1, "thumbnails.set": 50, "playlistItems.insert": 50,
              "videos.list": 1, "playlists.list": 1, "channels.list": 1}


def client_credentials() -> tuple[str, str]:
    """Ст. 8: client id/secret — з .env або з JSON-файлу Google Cloud Console."""
    s = get_settings()
    if s.youtube_client_id and s.youtube_client_secret:
        return s.youtube_client_id, s.youtube_client_secret
    if s.youtube_client_secrets_file and Path(s.youtube_client_secrets_file).is_file():
        data = json.loads(Path(s.youtube_client_secrets_file).read_text())
        conf = data.get("web") or data.get("installed") or {}
        return conf.get("client_id", ""), conf.get("client_secret", "")
    return "", ""


def configured(_settings=None) -> bool:
    return all(client_credentials())


def _error(r: httpx.Response) -> PublishError:
    try:
        err = r.json().get("error", {})
        if isinstance(err, str):  # OAuth: {"error": "invalid_grant", ...}
            reason, msg = err, r.json().get("error_description", err)
        else:
            first = (err.get("errors") or [{}])[0]
            reason, msg = first.get("reason", ""), err.get("message", r.text[:200])
    except ValueError:
        reason, msg = "", r.text[:200]
    if reason in ("quotaExceeded", "uploadLimitExceeded", "dailyLimitExceeded"):
        msg = "Квоту YouTube API на сьогодні вичерпано (скидання — опівночі за тихоокеанським часом)"
    elif reason == "invalid_grant":
        msg = "Доступ до каналу відкликано або прострочено — підключіть YouTube знову"
    return PublishError(f"YouTube {r.status_code}: {msg}", reason, r.status_code in RETRY_STATUSES)


class YouTubePublisher:
    name = "youtube"
    transport: httpx.AsyncBaseTransport | None = None  # тести підставляють MockTransport
    backoff_s = 1.0
    max_retries = 5

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=self.transport, timeout=httpx.Timeout(120, connect=20))

    # --- OAuth (US-009-01) ---------------------------------------------------------------

    def auth_url(self, state: str, redirect_uri: str) -> str:
        cid, _ = client_credentials()
        return AUTH_URL + "?" + urlencode({
            "client_id": cid, "redirect_uri": redirect_uri, "response_type": "code",
            "scope": SCOPES, "access_type": "offline", "prompt": "consent",
            "include_granted_scopes": "true", "state": state})

    async def _token(self, data: dict) -> dict:
        cid, secret = client_credentials()
        async with self._client() as c:
            r = await c.post(TOKEN_URL, data={**data, "client_id": cid, "client_secret": secret})
        if r.status_code != 200:
            raise _error(r)
        return r.json()

    async def exchange_code(self, code: str, redirect_uri: str) -> dict:
        t = await self._token({"code": code, "redirect_uri": redirect_uri,
                               "grant_type": "authorization_code"})
        if not t.get("refresh_token"):
            raise PublishError("Google не повернув refresh-токен — відкличте доступ застосунку "
                               "в акаунті Google і підключіть знову")
        return {"refresh_token": t["refresh_token"], "access_token": t["access_token"],
                "expires_at": time.time() + int(t.get("expires_in", 3600)),
                "scope": t.get("scope", "")}

    async def _access(self, creds: dict) -> str:
        """Діючий access-токен; прострочений оновлюється (creds змінюється на місці)."""
        if creds.get("access_token") and creds.get("expires_at", 0) > time.time() + 60:
            return creds["access_token"]
        t = await self._token({"refresh_token": creds["refresh_token"],
                               "grant_type": "refresh_token"})
        creds["access_token"] = t["access_token"]
        creds["expires_at"] = time.time() + int(t.get("expires_in", 3600))
        return creds["access_token"]

    async def _call(self, creds: dict, method: str, url: str, **kw) -> dict:
        for attempt in range(self.max_retries):
            headers = {"Authorization": f"Bearer {await self._access(creds)}",
                       **kw.pop("headers", {})}
            async with self._client() as c:
                r = await c.request(method, url, headers=headers, **kw)
            if r.status_code == 401 and attempt == 0:  # токен відкликали достроково
                creds["expires_at"] = 0
                continue
            if r.status_code in RETRY_STATUSES and attempt < self.max_retries - 1:
                await asyncio.sleep(self.backoff_s * 2 ** attempt)
                continue
            if r.status_code >= 400:
                raise _error(r)
            return r.json() if r.content else {}
        raise PublishError("YouTube не відповідає", retryable=True)

    async def channel(self, creds: dict) -> dict:
        data = await self._call(creds, "GET", f"{API}/channels",
                                params={"part": "snippet", "mine": "true"})
        items = data.get("items") or []
        if not items:
            raise PublishError("В акаунті Google немає YouTube-каналу")
        return {"id": items[0]["id"], "title": items[0]["snippet"]["title"]}

    async def playlists(self, creds: dict) -> list[dict]:
        data = await self._call(creds, "GET", f"{API}/playlists",
                                params={"part": "snippet", "mine": "true", "maxResults": 50})
        return [{"id": p["id"], "title": p["snippet"]["title"]} for p in data.get("items", [])]

    # --- Завантаження (FR-009-01, resumable) -------------------------------------------------

    @staticmethod
    def body(meta: UploadMeta) -> dict:
        status = {"privacyStatus": meta.privacy,
                  "selfDeclaredMadeForKids": meta.made_for_kids,  # FR-009-02
                  "containsSyntheticMedia": meta.synthetic}  # FR-009-03
        if meta.publish_at:  # FR-009-05: лише разом із private
            status.update(privacyStatus="private", publishAt=meta.publish_at)
        return {"snippet": {"title": meta.title, "description": meta.description,
                            "tags": meta.tags, "categoryId": meta.category_id,
                            "defaultLanguage": meta.language,
                            "defaultAudioLanguage": meta.language},
                "status": status}

    async def _start_session(self, creds: dict, size: int, meta: UploadMeta) -> str:
        token = await self._access(creds)
        async with self._client() as c:
            r = await c.post(f"{UPLOAD}/videos",
                             params={"uploadType": "resumable", "part": "snippet,status"},
                             headers={"Authorization": f"Bearer {token}",
                                      "Content-Type": "application/json; charset=UTF-8",
                                      "X-Upload-Content-Length": str(size),
                                      "X-Upload-Content-Type": "video/mp4"},
                             content=json.dumps(self.body(meta)).encode())
        if r.status_code != 200 or "location" not in r.headers:
            raise _error(r)
        return r.headers["location"]

    @staticmethod
    def _next_byte(r: httpx.Response) -> int:
        rng = r.headers.get("range")  # "bytes=0-999999"; немає — нічого не прийнято
        return int(rng.split("-")[-1]) + 1 if rng else 0

    async def _put(self, creds: dict, session: str, headers: dict,
                   content: bytes = b"") -> httpx.Response:
        token = await self._access(creds)
        async with self._client() as c:
            return await c.put(session, headers={"Authorization": f"Bearer {token}", **headers},
                               content=content)

    async def upload(self, creds: dict, video: bytes, meta: UploadMeta, session: str = "",
                     on_session=None, on_progress=None) -> str:
        total = len(video)
        offset = 0
        if session:  # продовження перерваної сесії
            r = await self._put(creds, session, {"Content-Range": f"bytes */{total}",
                                                 "Content-Length": "0"})
            if r.status_code in (200, 201):
                return r.json()["id"]
            if r.status_code == 308:
                offset = self._next_byte(r)
            else:  # 404/410 — сесія прострочена
                session = ""
        if not session:
            session = await self._start_session(creds, total, meta)
            if on_session:
                await on_session(session)
        failures = 0
        while True:
            end = min(offset + CHUNK, total) - 1
            try:
                r = await self._put(creds, session, {
                    "Content-Type": "video/mp4", "Content-Length": str(end - offset + 1),
                    "Content-Range": f"bytes {offset}-{end}/{total}"}, video[offset:end + 1])
            except httpx.TransportError as e:
                r, err = None, e
            if r is not None and r.status_code in (200, 201):
                if on_progress:
                    await on_progress(total, total)
                return r.json()["id"]
            if r is not None and r.status_code == 308:
                offset, failures = self._next_byte(r), 0
                if on_progress:
                    await on_progress(offset, total)
                continue
            if r is not None and r.status_code == 404:
                raise PublishError("Сесія завантаження прострочена — запустіть знову",
                                   "sessionExpired", retryable=True)
            if r is not None and r.status_code not in RETRY_STATUSES:
                raise _error(r)
            failures += 1  # обрив або 5xx: питаємо, що дійшло, і продовжуємо
            if failures >= self.max_retries:
                raise PublishError(f"Завантаження перервано: {r.status_code if r else err}",
                                   retryable=True)
            await asyncio.sleep(self.backoff_s * 2 ** (failures - 1))
            st = await self._put(creds, session, {"Content-Range": f"bytes */{total}",
                                                  "Content-Length": "0"})
            if st.status_code in (200, 201):
                return st.json()["id"]
            if st.status_code == 308:
                offset = self._next_byte(st)

    async def set_thumbnail(self, creds: dict, video_id: str, image: bytes, mime: str) -> None:
        await self._call(creds, "POST", f"{UPLOAD}/thumbnails/set",
                         params={"videoId": video_id, "uploadType": "media"},
                         headers={"Content-Type": mime}, content=image)

    async def add_to_playlist(self, creds: dict, video_id: str, playlist_id: str) -> None:
        await self._call(creds, "POST", f"{API}/playlistItems", params={"part": "snippet"},
                         json={"snippet": {"playlistId": playlist_id, "resourceId": {
                             "kind": "youtube#video", "videoId": video_id}}})

    async def video_status(self, creds: dict, video_id: str) -> RemoteStatus:
        data = await self._call(creds, "GET", f"{API}/videos",
                                params={"part": "status,processingDetails", "id": video_id})
        items = data.get("items") or []
        if not items:
            return RemoteStatus(video_id, upload_status="deleted", raw=data)
        st, pd = items[0].get("status", {}), items[0].get("processingDetails", {})
        return RemoteStatus(video_id, st.get("uploadStatus", ""),
                            pd.get("processingStatus", ""), st.get("privacyStatus", ""),
                            st.get("publishAt"), items[0])
