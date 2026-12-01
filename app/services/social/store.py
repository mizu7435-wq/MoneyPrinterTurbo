"""Local SQLite history: posts, metric snapshots over time, and comments.

Keeping snapshots (instead of only the latest numbers) is what lets the
scoring compare episodes fairly: an episode posted yesterday is measured at
the same age as an episode posted last month.
"""

from __future__ import annotations

import re
import sqlite3
import time
from pathlib import Path

from . import credentials

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    platform    TEXT NOT NULL,
    post_id     TEXT NOT NULL,
    series      TEXT NOT NULL DEFAULT '',
    episode     INTEGER,
    caption     TEXT NOT NULL DEFAULT '',
    permalink   TEXT NOT NULL DEFAULT '',
    media_type  TEXT NOT NULL DEFAULT '',
    posted_at   INTEGER,
    duration    REAL,
    local_video TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (platform, post_id)
);
CREATE TABLE IF NOT EXISTS snapshots (
    platform       TEXT NOT NULL,
    post_id        TEXT NOT NULL,
    captured_at    INTEGER NOT NULL,
    views          INTEGER,
    reach          INTEGER,
    likes          INTEGER,
    comments       INTEGER,
    shares         INTEGER,
    saves          INTEGER,
    avg_watch_ms   REAL,
    PRIMARY KEY (platform, post_id, captured_at)
);
CREATE TABLE IF NOT EXISTS comments (
    platform    TEXT NOT NULL,
    post_id     TEXT NOT NULL,
    comment_id  TEXT NOT NULL,
    parent_id   TEXT NOT NULL DEFAULT '',
    author      TEXT NOT NULL DEFAULT '',
    text        TEXT NOT NULL DEFAULT '',
    created_at  INTEGER,
    like_count  INTEGER,
    PRIMARY KEY (platform, comment_id)
);
"""

METRICS = ("views", "reach", "likes", "comments", "shares", "saves", "avg_watch_ms")
_EPISODE_RE = re.compile(r"\b(?:ep|episode|part|pt|chapter|ch)\.?\s*#?\s*(\d{1,4})\b", re.IGNORECASE)


def detect_episode(caption: str) -> int | None:
    """Find "Ep 3", "Part 3", "episode #3" style markers in a caption."""
    match = _EPISODE_RE.search(caption or "")
    return int(match.group(1)) if match else None


class Store:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else credentials.data_dir() / "engagement.db"
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    # ------------------------------------------------------------------ posts
    def upsert_post(self, platform: str, post_id: str, *, caption: str = "", permalink: str = "",
                    media_type: str = "", posted_at: int | None = None, duration: float | None = None,
                    series: str | None = None, episode: int | None = None, local_video: str = "",
                    series_rules: dict | None = None) -> None:
        existing = self.db.execute(
            "SELECT series, episode, local_video FROM posts WHERE platform=? AND post_id=?",
            (platform, post_id),
        ).fetchone()
        if series is None:
            series = existing["series"] if existing and existing["series"] else match_series(caption, series_rules)
        if episode is None:
            episode = existing["episode"] if existing and existing["episode"] is not None else detect_episode(caption)
        if not local_video and existing:
            local_video = existing["local_video"]
        self.db.execute(
            """INSERT INTO posts (platform, post_id, series, episode, caption, permalink, media_type,
                                  posted_at, duration, local_video)
               VALUES (?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(platform, post_id) DO UPDATE SET
                 series=excluded.series, episode=excluded.episode, caption=excluded.caption,
                 permalink=excluded.permalink, media_type=excluded.media_type,
                 posted_at=COALESCE(excluded.posted_at, posts.posted_at),
                 duration=COALESCE(excluded.duration, posts.duration), local_video=excluded.local_video""",
            (platform, post_id, series or "", episode, caption or "", permalink or "", media_type or "",
             posted_at, duration, local_video or ""),
        )
        self.db.commit()

    def tag(self, platform: str, post_id: str, series: str, episode: int | None) -> bool:
        cur = self.db.execute(
            "UPDATE posts SET series=?, episode=? WHERE platform=? AND post_id=?",
            (series, episode, platform, post_id),
        )
        self.db.commit()
        return cur.rowcount > 0

    def posts(self, series: str | None = None, platform: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM posts WHERE 1=1", []
        if series is not None:
            sql += " AND lower(series)=lower(?)"
            args.append(series)
        if platform:
            sql += " AND platform=?"
            args.append(platform)
        sql += " ORDER BY posted_at"
        return [dict(r) for r in self.db.execute(sql, args)]

    def series_names(self) -> list[str]:
        return [r[0] for r in self.db.execute("SELECT DISTINCT series FROM posts WHERE series!='' ORDER BY 1")]

    # -------------------------------------------------------------- snapshots
    def add_snapshot(self, platform: str, post_id: str, metrics: dict, captured_at: int | None = None) -> None:
        captured_at = captured_at or int(time.time())
        values = [metrics.get(m) for m in METRICS]
        self.db.execute(
            f"INSERT OR REPLACE INTO snapshots (platform, post_id, captured_at, {', '.join(METRICS)})"
            f" VALUES (?,?,?,{','.join('?' * len(METRICS))})",
            (platform, post_id, captured_at, *values),
        )
        self.db.commit()

    def snapshots(self, platform: str, post_id: str) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM snapshots WHERE platform=? AND post_id=? ORDER BY captured_at",
            (platform, post_id),
        )]

    # --------------------------------------------------------------- comments
    def upsert_comment(self, platform: str, post_id: str, comment: dict, parent_id: str = "") -> None:
        self.db.execute(
            """INSERT OR REPLACE INTO comments (platform, post_id, comment_id, parent_id, author, text,
                                                created_at, like_count) VALUES (?,?,?,?,?,?,?,?)""",
            (platform, post_id, comment["id"], parent_id, comment.get("username", ""), comment.get("text", ""),
             comment.get("created_at"), comment.get("like_count")),
        )

    def commit(self) -> None:
        self.db.commit()

    def comments(self, platform: str | None = None, post_id: str | None = None,
                 series: str | None = None) -> list[dict]:
        sql = ("SELECT c.*, p.series, p.episode FROM comments c "
               "LEFT JOIN posts p ON p.platform=c.platform AND p.post_id=c.post_id WHERE 1=1")
        args: list = []
        if platform:
            sql += " AND c.platform=?"
            args.append(platform)
        if post_id:
            sql += " AND c.post_id=?"
            args.append(post_id)
        if series is not None:
            sql += " AND lower(p.series)=lower(?)"
            args.append(series)
        sql += " ORDER BY c.created_at DESC"
        return [dict(r) for r in self.db.execute(sql, args)]


def match_series(caption: str, rules: dict | None) -> str:
    """``rules`` maps a series name to keywords/hashtags that identify it."""
    text = (caption or "").lower()
    for name, keywords in (rules or {}).items():
        if any(k.lower() in text for k in keywords):
            return name
    return ""
