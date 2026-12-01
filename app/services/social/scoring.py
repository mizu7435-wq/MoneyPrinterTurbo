"""The episode-scoring algorithm.

Each episode is scored on five signals, all measured at the same age
(48 hours after posting by default) so new and old episodes are comparable:

=============  ==========================================================
reach          views (log-scaled, so one viral outlier does not dominate)
velocity       views per hour up to the measurement age
engagement     (likes + 2*comments + 3*shares + 3*saves) / views
watch          average watch time / video length (Instagram Reels only)
conversation   comments / views
=============  ==========================================================

Every signal is turned into a z-score inside its group (same series, same
platform), combined with the weights below, and mapped to 0-100 where 50 is
the series average. Signals a post does not have are skipped and the
remaining weights are rescaled. The weights are yours to tune: pass
``weights=`` or store them under ``"scoring"`` in ``config.json``.
"""

from __future__ import annotations

import math
import re
import statistics
import time
from collections import Counter
from datetime import UTC, datetime

DEFAULT_WEIGHTS = {
    "reach": 0.25,
    "velocity": 0.20,
    "engagement": 0.30,
    "watch": 0.15,
    "conversation": 0.10,
}
DEFAULT_AGE_HOURS = 48.0

_STOPWORDS = {"a", "an", "and", "are", "as", "at", "be", "but", "by", "for", "from", "has", "have", "i", "i'm", "im", "in", "is", "it", "it's", "its", "just", "me", "my", "no", "not", "of", "on", "or", "so", "that", "the", "this", "to", "was", "we", "what", "when", "where", "who", "why", "will", "with", "you", "your", "u", "ur", "lol", "omg", "pls", "please"}
_POSITIVE = {"love", "loved", "amazing", "awesome", "great", "best", "fire", "good", "beautiful", "funny", "lit", "wow", "perfect", "obsessed", "incredible", "cool", "nice", "brilliant", "genius", "hilarious", "legendary"}
_NEGATIVE = {"hate", "boring", "bad", "worst", "cringe", "fake", "trash", "awful", "stupid", "annoying", "lame", "mid", "dislike", "terrible", "slow", "confusing"}
_REQUEST_WORDS = ("part", "next", "more", "when", "continue", "sequel", "episode", "ep ")


def metrics_at_age(post: dict, snapshots: list[dict], age_hours: float, now: float | None = None) -> dict | None:
    """Pick the metrics closest to ``age_hours`` after posting.

    Returns the snapshot plus ``measured_hours`` and ``provisional`` (True when
    the post is younger than ``age_hours`` or was first seen much later).
    """
    if not snapshots:
        return None
    posted = post.get("posted_at") or snapshots[0]["captured_at"]
    target = posted + age_hours * 3600
    before = [s for s in snapshots if s["captured_at"] <= target]
    chosen = before[-1] if before else snapshots[0]
    measured = max((chosen["captured_at"] - posted) / 3600, 0.25)
    now = now or time.time()
    provisional = (now - posted) / 3600 < age_hours or measured > age_hours * 1.5
    return {**chosen, "measured_hours": round(measured, 1), "provisional": provisional}


def signals(post: dict, m: dict) -> dict:
    views = m.get("views") or m.get("reach")
    out: dict = {}
    if views:
        out["reach"] = math.log10(views + 1)
        out["velocity"] = math.log10(views / max(min(m["measured_hours"], DEFAULT_AGE_HOURS * 4), 0.25) + 1)
        interactions = (
            (m.get("likes") or 0) + 2 * (m.get("comments") or 0)
            + 3 * (m.get("shares") or 0) + 3 * (m.get("saves") or 0)
        )
        out["engagement"] = interactions / views
        out["conversation"] = (m.get("comments") or 0) / views
    if m.get("avg_watch_ms") and post.get("duration"):
        out["watch"] = min(m["avg_watch_ms"] / (post["duration"] * 1000), 1.5)
    return out


def _zscores(values: dict) -> dict:
    """values: {key: float}. Returns z-scores (0 when there is no spread)."""
    nums = list(values.values())
    if len(nums) < 2:
        return {k: 0.0 for k in values}
    mean = statistics.fmean(nums)
    sd = statistics.pstdev(nums)
    return {k: ((v - mean) / sd if sd else 0.0) for k, v in values.items()}


def score_group(items: list[dict], weights: dict) -> None:
    """items: dicts with ``signals``; adds ``score`` and ``signal_z`` in place."""
    names = {name for item in items for name in item["signals"]}
    z_by_signal = {
        name: _zscores({i: item["signals"][name] for i, item in enumerate(items) if name in item["signals"]})
        for name in names
    }
    for i, item in enumerate(items):
        total, weight_sum, zs = 0.0, 0.0, {}
        for name, z in ((n, z_by_signal[n].get(i)) for n in names):
            if z is None or not weights.get(name):
                continue
            zs[name] = round(z, 2)
            total += weights[name] * z
            weight_sum += weights[name]
        combined = total / weight_sum if weight_sum else 0.0
        item["signal_z"] = zs
        item["score"] = round(max(0.0, min(100.0, 50 + 15 * combined)), 1)


def comment_insights(comments: list[dict], top_n: int = 15) -> dict:
    words: Counter = Counter()
    positive = negative = questions = requests = 0
    for c in comments:
        text = (c.get("text") or "").lower()
        tokens = re.findall(r"[a-zÀ-￿']{3,}", text)
        words.update(t for t in tokens if t not in _STOPWORDS)
        token_set = set(tokens)
        positive += bool(token_set & _POSITIVE)
        negative += bool(token_set & _NEGATIVE)
        questions += "?" in text
        requests += any(w in text for w in _REQUEST_WORDS)
    total = len(comments)
    return {
        "count": total,
        "positive_share": round(positive / total, 2) if total else None,
        "negative_share": round(negative / total, 2) if total else None,
        "questions": questions,
        "asking_for_more": requests,
        "top_words": words.most_common(top_n),
    }


def _patterns(ranked: list[dict]) -> list[str]:
    """Compare the top third of episodes with the bottom third."""
    if len(ranked) < 6:
        return []
    third = len(ranked) // 3
    top, bottom = ranked[:third], ranked[-third:]
    notes = []

    def avg(group, key):
        vals = [g[key] for g in group if g.get(key) is not None]
        return statistics.fmean(vals) if vals else None

    for key, label, unit in (("duration", "length", "s"), ("caption_length", "caption length", " chars"),
                             ("hashtags", "hashtag count", ""), ("post_hour_utc", "posting hour (UTC)", "h")):
        t, b = avg(top, key), avg(bottom, key)
        if t is None or b is None:
            continue
        if b and abs(t - b) / max(abs(b), 1e-9) >= 0.2:
            notes.append(f"Top episodes average {label} {t:.0f}{unit} vs {b:.0f}{unit} for the weakest.")
    return notes


def build_report(store, series: str | None = None, weights: dict | None = None,
                 age_hours: float = DEFAULT_AGE_HOURS, now: float | None = None) -> dict:
    weights = {**DEFAULT_WEIGHTS, **(weights or {})}
    posts = store.posts(series=series)
    # Instagram does not report video length; borrow it from the same
    # episode on another platform so the watch-time signal still works.
    known_durations = {
        (p["series"], p["episode"]): p["duration"]
        for p in posts if p.get("duration") and p.get("episode") is not None
    }
    for p in posts:
        if not p.get("duration"):
            p["duration"] = known_durations.get((p["series"], p["episode"]))
    by_platform: dict[str, list[dict]] = {}
    for post in posts:
        m = metrics_at_age(post, store.snapshots(post["platform"], post["post_id"]), age_hours, now)
        if not m:
            continue
        posted = post.get("posted_at")
        caption = post.get("caption") or ""
        by_platform.setdefault(post["platform"], []).append({
            "platform": post["platform"],
            "post_id": post["post_id"],
            "series": post["series"],
            "episode": post["episode"],
            "permalink": post["permalink"],
            "caption": caption[:120],
            "posted_at": datetime.fromtimestamp(posted, UTC).isoformat() if posted else None,
            "post_hour_utc": datetime.fromtimestamp(posted, UTC).hour if posted else None,
            "duration": post.get("duration"),
            "caption_length": len(caption),
            "hashtags": caption.count("#"),
            "measured_hours": m["measured_hours"],
            "provisional": m["provisional"],
            "metrics": {k: m.get(k) for k in ("views", "reach", "likes", "comments", "shares", "saves", "avg_watch_ms")
                        if m.get(k) is not None},
            "signals": {k: round(v, 4) for k, v in signals(post, m).items()},
        })

    items: list[dict] = []
    for group in by_platform.values():
        score_group(group, weights)
        items.extend(group)

    # Combine platforms per episode so "Episode 3" gets one number.
    episodes: dict[tuple, dict] = {}
    for item in items:
        key = (item["series"], item["episode"]) if item["episode"] is not None else (item["series"], item["post_id"])
        ep = episodes.setdefault(key, {"series": item["series"], "episode": item["episode"], "posts": []})
        ep["posts"].append(item)
    for ep in episodes.values():
        ep["score"] = round(statistics.fmean(p["score"] for p in ep["posts"]), 1)
        for key in ("duration", "caption_length", "hashtags", "post_hour_utc"):
            vals = [p[key] for p in ep["posts"] if p.get(key) is not None]
            ep[key] = statistics.fmean(vals) if vals else None
    ranked = sorted(episodes.values(), key=lambda e: e["score"], reverse=True)

    comments = store.comments(series=series)
    return {
        "series": series or "(all)",
        "age_hours": age_hours,
        "weights": weights,
        "episodes": ranked,
        "best": ranked[0] if ranked else None,
        "worst": ranked[-1] if len(ranked) > 1 else None,
        "patterns": _patterns(ranked),
        "comments": comment_insights(comments),
    }
