"""Instagram API with Instagram Login (Business / Creator accounts).

Docs: https://developers.facebook.com/docs/instagram-platform/instagram-api-with-instagram-login

Scopes requested:
``instagram_business_basic``, ``instagram_business_content_publish``,
``instagram_business_manage_comments``, ``instagram_business_manage_insights``.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from urllib.parse import urlencode

import requests

from . import credentials
from .http import DEFAULT_TIMEOUT, SocialAPIError, parse_json

PLATFORM = "instagram"
SCOPES = (
    "instagram_business_basic",
    "instagram_business_content_publish",
    "instagram_business_manage_comments",
    "instagram_business_manage_insights",
)
AUTHORIZE_URL = "https://www.instagram.com/oauth/authorize"
SHORT_TOKEN_URL = "https://api.instagram.com/oauth/access_token"

MEDIA_FIELDS = (
    "id,caption,media_type,media_product_type,permalink,timestamp,"
    "like_count,comments_count,thumbnail_url"
)
# Metrics differ by media type; we ask for the richest set and fall back.
REEL_METRICS = (
    "views,reach,likes,comments,shares,saved,total_interactions,"
    "ig_reels_avg_watch_time,ig_reels_video_view_total_time"
)
FEED_METRICS = "views,reach,likes,comments,shares,saved,total_interactions"
BASIC_METRICS = "reach,saved,shares"

_CONTAINER_POLL_SECONDS = 5
_CONTAINER_TIMEOUT_SECONDS = 15 * 60
_REFRESH_WHEN_DAYS_LEFT = 10


def api_version() -> str:
    return os.environ.get("SOCIAL_IG_API_VERSION", "v23.0")


class InstagramClient:
    def __init__(self, settings: dict | None = None, session: requests.Session | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        self.settings = settings if settings is not None else credentials.load(PLATFORM)
        self.session = session or requests.Session()
        self._sleep = sleep

    # ------------------------------------------------------------------ basics
    @property
    def base(self) -> str:
        return f"https://graph.instagram.com/{api_version()}"

    @property
    def token(self) -> str:
        token = self.settings.get("access_token", "")
        if not token:
            raise SocialAPIError(PLATFORM, "not connected: run `auth instagram` first")
        return token

    @property
    def user_id(self) -> str:
        user_id = self.settings.get("user_id", "")
        if not user_id:
            user_id = str(self.account()["user_id"])
            self.settings["user_id"] = user_id
        return user_id

    def _request(self, method: str, url: str, params: dict | None = None, **kwargs) -> dict:
        params = dict(params or {})
        params["access_token"] = self.token
        response = self.session.request(method, url, params=params, timeout=DEFAULT_TIMEOUT, **kwargs)
        data = parse_json(PLATFORM, response)
        if response.status_code >= 400 or "error" in data:
            error = data.get("error", {})
            message = error.get("message", response.text[:200]) if isinstance(error, dict) else str(error)
            raise SocialAPIError(PLATFORM, message, response.status_code, data)
        return data

    def _get(self, path: str, **params) -> dict:
        return self._request("GET", f"{self.base}/{path}", params)

    def _post(self, path: str, **params) -> dict:
        return self._request("POST", f"{self.base}/{path}", params)

    def _paginate(self, path: str, limit: int, **params) -> Iterator[dict]:
        params.setdefault("limit", min(limit, 100))
        data = self._get(path, **params)
        count = 0
        while True:
            for item in data.get("data", []):
                yield item
                count += 1
                if count >= limit:
                    return
            next_url = data.get("paging", {}).get("next")
            if not next_url:
                return
            # ``next`` already carries every query parameter except the token.
            response = self.session.get(next_url, params={"access_token": self.token}, timeout=DEFAULT_TIMEOUT)
            data = parse_json(PLATFORM, response)
            if response.status_code >= 400 or "error" in data:
                raise SocialAPIError(PLATFORM, str(data.get("error")), response.status_code, data)

    # -------------------------------------------------------------------- auth
    def authorize_url(self, state: str = "") -> str:
        query = {
            "client_id": self.settings.get("app_id", ""),
            "redirect_uri": self.settings.get("redirect_uri", ""),
            "response_type": "code",
            "scope": ",".join(SCOPES),
        }
        if state:
            query["state"] = state
        if not query["client_id"] or not query["redirect_uri"]:
            raise SocialAPIError(PLATFORM, "app_id and redirect_uri must be configured first")
        return f"{AUTHORIZE_URL}?{urlencode(query)}"

    def exchange_code(self, code: str) -> dict:
        """Trade an authorization code for a 60-day token and store it."""
        code = code.split("#_")[0]  # Instagram appends "#_" to the code.
        response = self.session.post(
            SHORT_TOKEN_URL,
            data={
                "client_id": self.settings.get("app_id", ""),
                "client_secret": self.settings.get("app_secret", ""),
                "grant_type": "authorization_code",
                "redirect_uri": self.settings.get("redirect_uri", ""),
                "code": code,
            },
            timeout=DEFAULT_TIMEOUT,
        )
        short = parse_json(PLATFORM, response)
        if isinstance(short.get("data"), list) and short["data"]:
            short = short["data"][0]  # newer response shape wraps the token in "data"
        if response.status_code >= 400 or "access_token" not in short:
            raise SocialAPIError(PLATFORM, str(short.get("error_message") or short), response.status_code)
        response = self.session.get(
            "https://graph.instagram.com/access_token",
            params={
                "grant_type": "ig_exchange_token",
                "client_secret": self.settings.get("app_secret", ""),
                "access_token": short["access_token"],
            },
            timeout=DEFAULT_TIMEOUT,
        )
        long_lived = parse_json(PLATFORM, response)
        if response.status_code >= 400 or "access_token" not in long_lived:
            raise SocialAPIError(PLATFORM, str(long_lived.get("error") or long_lived), response.status_code)
        updates = {
            "access_token": long_lived["access_token"],
            "token_expires_at": int(time.time()) + int(long_lived.get("expires_in", 0)),
            "user_id": str(short.get("user_id", "")),
        }
        self.settings.update(updates)
        credentials.save(PLATFORM, updates)
        return {"user_id": updates["user_id"], "token_expires_at": updates["token_expires_at"]}

    def refresh_token_if_needed(self, force: bool = False) -> bool:
        """Long-lived tokens last 60 days; refresh them when 10 days remain."""
        expires_at = int(self.settings.get("token_expires_at") or 0)
        if not force and expires_at and expires_at - time.time() > _REFRESH_WHEN_DAYS_LEFT * 86400:
            return False
        if not force and not expires_at:
            return False  # token supplied by env var; expiry unknown
        response = self.session.get(
            "https://graph.instagram.com/refresh_access_token",
            params={"grant_type": "ig_refresh_token", "access_token": self.token},
            timeout=DEFAULT_TIMEOUT,
        )
        data = parse_json(PLATFORM, response)
        if response.status_code >= 400 or "access_token" not in data:
            raise SocialAPIError(PLATFORM, str(data.get("error") or data), response.status_code)
        updates = {
            "access_token": data["access_token"],
            "token_expires_at": int(time.time()) + int(data.get("expires_in", 0)),
        }
        self.settings.update(updates)
        credentials.save(PLATFORM, updates)
        return True

    # ------------------------------------------------------------------- reads
    def account(self) -> dict:
        return self._get(
            "me",
            fields="user_id,username,name,account_type,followers_count,follows_count,media_count",
        )

    def list_media(self, limit: int = 50) -> list[dict]:
        return list(self._paginate(f"{self.user_id}/media", limit, fields=MEDIA_FIELDS))

    def media_insights(self, media: dict) -> dict:
        """Return ``{metric: value}``; tolerant of metrics a post does not support."""
        is_reel = media.get("media_product_type") == "REELS"
        for metrics in ((REEL_METRICS if is_reel else FEED_METRICS), BASIC_METRICS):
            try:
                data = self._get(f"{media['id']}/insights", metric=metrics)
            except SocialAPIError:
                continue
            return _flatten_insights(data)
        return {}

    def comments(self, media_id: str, limit: int = 200) -> list[dict]:
        return list(self._paginate(
            f"{media_id}/comments",
            limit,
            fields="id,text,username,timestamp,like_count,hidden,replies{id,text,username,timestamp}",
        ))

    # ----------------------------------------------------------------- manage
    def reply_to_comment(self, comment_id: str, message: str) -> dict:
        return self._post(f"{comment_id}/replies", message=message)

    def comment_on_media(self, media_id: str, message: str) -> dict:
        return self._post(f"{media_id}/comments", message=message)

    def hide_comment(self, comment_id: str, hide: bool = True) -> dict:
        return self._post(comment_id, hide="true" if hide else "false")

    def delete_comment(self, comment_id: str) -> dict:
        return self._request("DELETE", f"{self.base}/{comment_id}")

    # ---------------------------------------------------------------- publish
    def publish_reel(self, video: str | Path | None = None, caption: str = "", video_url: str = "",
                     share_to_feed: bool = True, thumb_offset_ms: int | None = None) -> dict:
        """Upload a local file (resumable upload) or a public URL and publish it as a Reel."""
        if not video and not video_url:
            raise ValueError("give a local video path or a public video_url")
        params = {"media_type": "REELS", "caption": caption, "share_to_feed": str(share_to_feed).lower()}
        if thumb_offset_ms is not None:
            params["thumb_offset"] = str(thumb_offset_ms)
        if video_url:
            params["video_url"] = video_url
        else:
            params["upload_type"] = "resumable"
        container = self._post(f"{self.user_id}/media", **params)
        container_id = container["id"]

        if not video_url:
            path = Path(video)
            size = path.stat().st_size
            with open(path, "rb") as f:
                response = self.session.post(
                    f"https://rupload.facebook.com/ig-api-upload/{api_version()}/{container_id}",
                    headers={"Authorization": f"OAuth {self.token}", "offset": "0", "file_size": str(size)},
                    data=f,
                    timeout=max(DEFAULT_TIMEOUT, 600),
                )
            upload = parse_json(PLATFORM, response)
            if response.status_code >= 400 or not upload.get("success", False):
                raise SocialAPIError(PLATFORM, f"upload failed: {upload}", response.status_code, upload)

        self._wait_for_container(container_id)
        published = self._post(f"{self.user_id}/media_publish", creation_id=container_id)
        media_id = published["id"]
        try:
            permalink = self._get(media_id, fields="permalink").get("permalink", "")
        except SocialAPIError:
            permalink = ""
        return {"platform": PLATFORM, "post_id": media_id, "permalink": permalink}

    def _wait_for_container(self, container_id: str) -> None:
        deadline = time.monotonic() + _CONTAINER_TIMEOUT_SECONDS
        while True:
            status = self._get(container_id, fields="status_code,status")
            code = status.get("status_code")
            if code in ("FINISHED", "PUBLISHED"):
                return
            if code in ("ERROR", "EXPIRED"):
                raise SocialAPIError(PLATFORM, f"media processing {code}: {status.get('status', '')}")
            if time.monotonic() > deadline:
                raise SocialAPIError(PLATFORM, "timed out waiting for Instagram to process the video")
            self._sleep(_CONTAINER_POLL_SECONDS)


def _flatten_insights(data: dict) -> dict:
    out = {}
    for entry in data.get("data", []):
        name = entry.get("name")
        if "total_value" in entry:
            value = entry["total_value"].get("value")
        else:
            values = entry.get("values") or [{}]
            value = values[-1].get("value")
        if name and isinstance(value, (int, float)):
            out[name] = value
    return out
