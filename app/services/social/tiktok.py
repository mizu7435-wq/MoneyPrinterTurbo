"""TikTok for Developers v2: Login Kit, Display API and Content Posting API.

Docs: https://developers.tiktok.com/doc/overview

Scopes requested:
``user.info.basic``, ``user.info.profile``, ``user.info.stats``, ``video.list``,
``video.upload`` (send to drafts) and ``video.publish`` (direct post).

Limits that come from TikTok, not from this code:

* The Display API returns like, comment, share and view **counts** for your
  videos, but not the text of comments. TikTok offers comment text only
  through its Research API, which is limited to approved researchers, so
  reading or replying to individual TikTok comments is not possible here.
* Until TikTok audits your app, direct posts are forced to private
  (``SELF_ONLY``). Draft mode (``video.upload``) works before the audit:
  the video lands in your TikTok inbox and you tap post in the app.
"""

from __future__ import annotations

import secrets
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlencode

import requests

from . import credentials
from .http import DEFAULT_TIMEOUT, SocialAPIError, parse_json

PLATFORM = "tiktok"
API = "https://open.tiktokapis.com"
AUTHORIZE_URL = "https://www.tiktok.com/v2/auth/authorize/"
SCOPES = (
    "user.info.basic",
    "user.info.profile",
    "user.info.stats",
    "video.list",
    "video.upload",
    "video.publish",
)
VIDEO_FIELDS = (
    "id,title,video_description,create_time,share_url,duration,"
    "view_count,like_count,comment_count,share_count"
)
USER_FIELDS = (
    "open_id,display_name,username,profile_deep_link,follower_count,"
    "following_count,likes_count,video_count"
)

MIN_CHUNK = 5 * 1024 * 1024
MAX_CHUNK = 64 * 1024 * 1024
DEFAULT_CHUNK = 10 * 1024 * 1024
_STATUS_POLL_SECONDS = 5
_STATUS_TIMEOUT_SECONDS = 15 * 60


def plan_chunks(size: int, chunk_size: int = DEFAULT_CHUNK) -> tuple[int, int]:
    """Return ``(chunk_size, total_chunk_count)`` following TikTok's rules.

    Files up to 64 MB go in one chunk. Larger files use ``chunk_size`` chunks
    and the last chunk absorbs the remainder (it may be up to 128 MB).
    """
    if size <= 0:
        raise ValueError("video file is empty")
    if size <= MAX_CHUNK:
        return size, 1
    chunk_size = max(MIN_CHUNK, min(chunk_size, MAX_CHUNK))
    return chunk_size, max(1, size // chunk_size)


class TikTokClient:
    def __init__(self, settings: dict | None = None, session: requests.Session | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        self.settings = settings if settings is not None else credentials.load(PLATFORM)
        self.session = session or requests.Session()
        self._sleep = sleep

    # ------------------------------------------------------------------ basics
    def _headers(self) -> dict:
        token = self.settings.get("access_token", "")
        if not token:
            raise SocialAPIError(PLATFORM, "not connected: run `auth tiktok` first")
        return {"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8"}

    def _call(self, method: str, path: str, params: dict | None = None, body: dict | None = None,
              retry_auth: bool = True) -> dict:
        response = self.session.request(
            method, f"{API}{path}", params=params, json=body, headers=self._headers(), timeout=DEFAULT_TIMEOUT
        )
        data = parse_json(PLATFORM, response)
        error = data.get("error") or {}
        code = error.get("code", "ok") if isinstance(error, dict) else "ok"
        if code == "access_token_invalid" and retry_auth and self.settings.get("refresh_token"):
            self.refresh_access_token()
            return self._call(method, path, params, body, retry_auth=False)
        if response.status_code >= 400 or code != "ok":
            message = error.get("message") or code if isinstance(error, dict) else str(error)
            raise SocialAPIError(PLATFORM, f"{code}: {message}", response.status_code, data)
        return data.get("data", {})

    # -------------------------------------------------------------------- auth
    def authorize_url(self, state: str | None = None) -> str:
        query = {
            "client_key": self.settings.get("client_key", ""),
            "redirect_uri": self.settings.get("redirect_uri", ""),
            "response_type": "code",
            "scope": ",".join(SCOPES),
            "state": state or secrets.token_urlsafe(16),
        }
        if not query["client_key"] or not query["redirect_uri"]:
            raise SocialAPIError(PLATFORM, "client_key and redirect_uri must be configured first")
        return f"{AUTHORIZE_URL}?{urlencode(query)}"

    def _token_request(self, form: dict) -> dict:
        form = {
            "client_key": self.settings.get("client_key", ""),
            "client_secret": self.settings.get("client_secret", ""),
            **form,
        }
        response = self.session.post(
            f"{API}/v2/oauth/token/",
            data=form,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=DEFAULT_TIMEOUT,
        )
        data = parse_json(PLATFORM, response)
        if response.status_code >= 400 or "access_token" not in data:
            raise SocialAPIError(
                PLATFORM, str(data.get("error_description") or data.get("error") or data), response.status_code
            )
        now = int(time.time())
        updates = {
            "access_token": data["access_token"],
            "refresh_token": data.get("refresh_token", self.settings.get("refresh_token", "")),
            "access_expires_at": now + int(data.get("expires_in", 0)),
            "refresh_expires_at": now + int(data.get("refresh_expires_in", 0)),
            "open_id": data.get("open_id", self.settings.get("open_id", "")),
            "scope": data.get("scope", ""),
        }
        self.settings.update(updates)
        credentials.save(PLATFORM, updates)
        return updates

    def exchange_code(self, code: str) -> dict:
        updates = self._token_request({
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": self.settings.get("redirect_uri", ""),
        })
        return {"open_id": updates["open_id"], "scope": updates["scope"]}

    def refresh_access_token(self) -> None:
        if not self.settings.get("refresh_token"):
            raise SocialAPIError(PLATFORM, "no refresh token: run `auth tiktok` again")
        self._token_request({"grant_type": "refresh_token", "refresh_token": self.settings["refresh_token"]})

    def refresh_token_if_needed(self) -> bool:
        expires_at = int(self.settings.get("access_expires_at") or 0)
        if self.settings.get("refresh_token") and (not expires_at or expires_at - time.time() < 600):
            self.refresh_access_token()
            return True
        return False

    # ------------------------------------------------------------------- reads
    def account(self) -> dict:
        return self._call("GET", "/v2/user/info/", params={"fields": USER_FIELDS}).get("user", {})

    def list_videos(self, limit: int = 50) -> list[dict]:
        videos: list[dict] = []
        cursor = None
        while len(videos) < limit:
            body = {"max_count": min(20, limit - len(videos))}
            if cursor is not None:
                body["cursor"] = cursor
            data = self._call("POST", "/v2/video/list/", params={"fields": VIDEO_FIELDS}, body=body)
            videos.extend(data.get("videos", []))
            if not data.get("has_more"):
                break
            cursor = data.get("cursor")
        return videos[:limit]

    def query_videos(self, video_ids: list[str]) -> list[dict]:
        out = []
        for i in range(0, len(video_ids), 20):
            data = self._call("POST", "/v2/video/query/", params={"fields": VIDEO_FIELDS},
                              body={"filters": {"video_ids": video_ids[i:i + 20]}})
            out.extend(data.get("videos", []))
        return out

    # ---------------------------------------------------------------- publish
    def creator_info(self) -> dict:
        return self._call("POST", "/v2/post/publish/creator_info/query/", body={})

    def publish_video(self, video: str | Path, caption: str = "", mode: str = "draft",
                      privacy_level: str | None = None, disable_comment: bool = False,
                      disable_duet: bool = False, disable_stitch: bool = False,
                      is_ai_generated: bool = True, wait: bool = True) -> dict:
        """Upload a local video.

        ``mode="draft"`` sends it to the TikTok inbox to finish in the app.
        ``mode="direct"`` posts it straight away (private until the app is audited).
        """
        path = Path(video)
        size = path.stat().st_size
        chunk_size, total_chunks = plan_chunks(size)
        source_info = {
            "source": "FILE_UPLOAD",
            "video_size": size,
            "chunk_size": chunk_size,
            "total_chunk_count": total_chunks,
        }
        if mode == "direct":
            info = self.creator_info()
            allowed = info.get("privacy_level_options") or ["SELF_ONLY"]
            level = privacy_level or ("PUBLIC_TO_EVERYONE" if "PUBLIC_TO_EVERYONE" in allowed else allowed[0])
            if level not in allowed:
                raise SocialAPIError(PLATFORM, f"privacy level {level} not allowed; choose one of {allowed}")
            body = {
                "post_info": {
                    "title": caption[:2200],
                    "privacy_level": level,
                    "disable_comment": disable_comment,
                    "disable_duet": disable_duet,
                    "disable_stitch": disable_stitch,
                    "is_aigc": is_ai_generated,
                },
                "source_info": source_info,
            }
            init = self._call("POST", "/v2/post/publish/video/init/", body=body)
        elif mode == "draft":
            init = self._call("POST", "/v2/post/publish/inbox/video/init/", body={"source_info": source_info})
        else:
            raise ValueError("mode must be 'draft' or 'direct'")

        self._upload_chunks(init["upload_url"], path, size, chunk_size, total_chunks)
        result = {"platform": PLATFORM, "publish_id": init["publish_id"], "mode": mode}
        if wait:
            result.update(self.wait_for_publish(init["publish_id"]))
        return result

    def _upload_chunks(self, upload_url: str, path: Path, size: int, chunk_size: int, total: int) -> None:
        with open(path, "rb") as f:
            for index in range(total):
                start = index * chunk_size
                end = size - 1 if index == total - 1 else start + chunk_size - 1
                f.seek(start)
                chunk = f.read(end - start + 1)
                response = self.session.put(
                    upload_url,
                    data=chunk,
                    headers={
                        "Content-Type": "video/mp4",
                        "Content-Length": str(len(chunk)),
                        "Content-Range": f"bytes {start}-{end}/{size}",
                    },
                    timeout=max(DEFAULT_TIMEOUT, 600),
                )
                if response.status_code not in (200, 201, 206):
                    raise SocialAPIError(PLATFORM, f"chunk {index + 1}/{total} upload failed", response.status_code)

    def publish_status(self, publish_id: str) -> dict:
        return self._call("POST", "/v2/post/publish/status/fetch/", body={"publish_id": publish_id})

    def wait_for_publish(self, publish_id: str) -> dict:
        deadline = time.monotonic() + _STATUS_TIMEOUT_SECONDS
        while True:
            status = self.publish_status(publish_id)
            state = status.get("status", "")
            if state in ("PUBLISH_COMPLETE", "SEND_TO_USER_INBOX"):
                ids = status.get("publicaly_available_post_id") or status.get("publicly_available_post_id") or []
                return {"status": state, "post_id": str(ids[0]) if ids else ""}
            if state == "FAILED":
                raise SocialAPIError(PLATFORM, f"publish failed: {status.get('fail_reason', 'unknown')}")
            if time.monotonic() > deadline:
                return {"status": state or "PROCESSING", "post_id": ""}
            self._sleep(_STATUS_POLL_SECONDS)


