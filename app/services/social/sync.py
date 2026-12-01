"""Pull posts, metrics and comments from the platforms into the local store."""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import datetime

from . import credentials
from .http import SocialAPIError
from .instagram import InstagramClient
from .store import Store
from .tiktok import TikTokClient


def parse_ig_time(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return int(datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z").timestamp())
    except ValueError:
        return None


def probe_duration(path: str) -> float | None:
    """Video length in seconds via ffprobe, or None if ffprobe is unavailable."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe or not path:
        return None
    try:
        out = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "json", path],
            capture_output=True, text=True, timeout=60, check=True,
        ).stdout
        return float(json.loads(out)["format"]["duration"])
    except (subprocess.SubprocessError, KeyError, ValueError, OSError):
        return None


def series_rules() -> dict:
    return credentials.load_all().get("series_rules", {})


def sync_instagram(store: Store, client: InstagramClient | None = None, limit: int = 50,
                   comment_posts: int = 25) -> dict:
    client = client or InstagramClient()
    client.refresh_token_if_needed()
    rules = series_rules()
    media = client.list_media(limit=limit)
    comment_count = 0
    for index, item in enumerate(media):
        caption = item.get("caption") or ""
        store.upsert_post(
            "instagram", item["id"], caption=caption, permalink=item.get("permalink", ""),
            media_type=item.get("media_product_type") or item.get("media_type", ""),
            posted_at=parse_ig_time(item.get("timestamp")), series_rules=rules,
        )
        insights = client.media_insights(item)
        store.add_snapshot("instagram", item["id"], {
            "views": insights.get("views"),
            "reach": insights.get("reach"),
            "likes": insights.get("likes", item.get("like_count")),
            "comments": insights.get("comments", item.get("comments_count")),
            "shares": insights.get("shares"),
            "saves": insights.get("saved"),
            "avg_watch_ms": insights.get("ig_reels_avg_watch_time"),
        })
        if index < comment_posts and item.get("comments_count"):
            for comment in client.comments(item["id"]):
                store.upsert_comment("instagram", item["id"], _ig_comment(comment))
                comment_count += 1
                for reply in (comment.get("replies") or {}).get("data", []):
                    store.upsert_comment("instagram", item["id"], _ig_comment(reply), parent_id=comment["id"])
                    comment_count += 1
    store.commit()
    return {"platform": "instagram", "posts": len(media), "comments": comment_count}


def _ig_comment(comment: dict) -> dict:
    return {**comment, "created_at": parse_ig_time(comment.get("timestamp"))}


def sync_tiktok(store: Store, client: TikTokClient | None = None, limit: int = 50) -> dict:
    client = client or TikTokClient()
    client.refresh_token_if_needed()
    rules = series_rules()
    videos = client.list_videos(limit=limit)
    for video in videos:
        caption = video.get("video_description") or video.get("title") or ""
        store.upsert_post(
            "tiktok", str(video["id"]), caption=caption, permalink=video.get("share_url", ""),
            media_type="VIDEO", posted_at=video.get("create_time"), duration=video.get("duration"),
            series_rules=rules,
        )
        store.add_snapshot("tiktok", str(video["id"]), {
            "views": video.get("view_count"),
            "likes": video.get("like_count"),
            "comments": video.get("comment_count"),
            "shares": video.get("share_count"),
        })
    return {"platform": "tiktok", "posts": len(videos), "comments": 0,
            "note": "TikTok's API gives comment counts only, not comment text."}


def connected_platforms() -> list[str]:
    return [p for p in ("instagram", "tiktok") if credentials.load(p).get("access_token")]


def sync_all(store: Store, limit: int = 50) -> list[dict]:
    results = []
    for platform in connected_platforms():
        try:
            if platform == "instagram":
                results.append(sync_instagram(store, limit=limit))
            else:
                results.append(sync_tiktok(store, limit=limit))
        except SocialAPIError as exc:
            results.append({"platform": platform, "error": str(exc)})
    return results
