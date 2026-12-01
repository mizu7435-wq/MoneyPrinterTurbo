"""Command-line interface. Every command prints JSON so an agent can parse it.

    python -m app.services.social status
    python -m app.services.social sync
    python -m app.services.social report --series "My Series" --markdown
    python -m app.services.social post --platform both --video out.mp4 --caption "Ep 4 #myseries" \
        --series "My Series" --episode 4

Run ``python -m app.services.social <command> --help`` for details.
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
import time
from urllib.parse import parse_qs, urlparse

from . import credentials, scoring
from .http import SocialAPIError
from .instagram import InstagramClient
from .store import Store
from .sync import probe_duration, sync_all, sync_instagram, sync_tiktok
from .tiktok import TikTokClient

PLATFORMS = ("instagram", "tiktok")


def _print(data) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False, default=str))


def _code_from(args) -> str:
    if args.code:
        return args.code
    query = parse_qs(urlparse(args.redirect_url).query)
    if "error" in query:
        raise SocialAPIError(args.platform, f"authorization refused: {query.get('error_description', query['error'])}")
    if "code" not in query:
        raise SocialAPIError(args.platform, "no ?code= found in the redirect URL")
    return query["code"][0]


def _client(platform: str):
    return InstagramClient() if platform == "instagram" else TikTokClient()


# ---------------------------------------------------------------- commands
def cmd_setup(args) -> dict:
    if args.platform == "instagram":
        updates = {"app_id": args.app_id, "app_secret": args.app_secret, "redirect_uri": args.redirect_uri}
        secret_key = "app_secret"
    else:
        updates = {"client_key": args.client_key, "client_secret": args.client_secret,
                   "redirect_uri": args.redirect_uri}
        secret_key = "client_secret"
    if not updates[secret_key] and sys.stdin.isatty():
        updates[secret_key] = getpass.getpass(f"{args.platform} {secret_key}: ")
    credentials.save(args.platform, {k: v for k, v in updates.items() if v})
    return {"saved": credentials.masked(args.platform)}


def cmd_auth(args) -> dict:
    client = _client(args.platform)
    if not args.code and not args.redirect_url:
        return {
            "step": "open this URL, approve, then rerun with --redirect-url '<the URL you landed on>'",
            "url": client.authorize_url(),
        }
    return {"connected": args.platform, **client.exchange_code(_code_from(args))}


def cmd_status(args) -> dict:
    out = {}
    now = time.time()
    for platform in PLATFORMS:
        info = credentials.masked(platform)
        for key in ("token_expires_at", "access_expires_at", "refresh_expires_at"):
            if info.get(key):
                info[key.replace("_at", "_in_days")] = round((int(info[key]) - now) / 86400, 1)
        info["connected"] = bool(credentials.load(platform).get("access_token"))
        out[platform] = info
    out["data_dir"] = str(credentials.data_dir())
    return out


def cmd_account(args) -> dict:
    return _client(args.platform).account()


def cmd_sync(args) -> dict:
    store = Store()
    try:
        if args.platform == "instagram":
            results = [sync_instagram(store, limit=args.limit)]
        elif args.platform == "tiktok":
            results = [sync_tiktok(store, limit=args.limit)]
        else:
            results = sync_all(store, limit=args.limit)
        return {"synced": results, "series": store.series_names()}
    finally:
        store.close()


def cmd_report(args) -> dict | str:
    store = Store()
    try:
        weights = credentials.load_all().get("scoring", {})
        report = scoring.build_report(store, series=args.series, weights=weights, age_hours=args.age_hours)
    finally:
        store.close()
    return render_markdown(report) if args.markdown else report


def render_markdown(report: dict) -> str:
    lines = [f"# Series report: {report['series']}",
             f"Scores are 0-100, 50 = series average, measured {report['age_hours']:.0f}h after posting.", "",
             "| Rank | Episode | Score | Platforms | Views | Likes | Comments | Shares |",
             "|---|---|---|---|---|---|---|---|"]
    for rank, ep in enumerate(report["episodes"], 1):
        def total(key, posts=ep["posts"]):
            return sum(p["metrics"].get(key) or 0 for p in posts)
        label = f"Ep {ep['episode']}" if ep["episode"] is not None else ep["posts"][0]["caption"][:30]
        flag = " (early)" if any(p["provisional"] for p in ep["posts"]) else ""
        platforms = ", ".join(sorted({p["platform"] for p in ep["posts"]}))
        lines.append(f"| {rank} | {label}{flag} | {ep['score']} | {platforms} | {total('views')} | "
                     f"{total('likes')} | {total('comments')} | {total('shares')} |")
    if report["patterns"]:
        lines += ["", "## Patterns"] + [f"- {p}" for p in report["patterns"]]
    c = report["comments"]
    if c["count"]:
        lines += ["", "## Comments (Instagram)",
                  f"- {c['count']} comments, {c['positive_share']:.0%} positive, {c['negative_share']:.0%} negative",
                  f"- {c['questions']} questions, {c['asking_for_more']} asking for more",
                  "- Top words: " + ", ".join(w for w, _ in c["top_words"])]
    return "\n".join(lines)


def cmd_comments(args) -> list:
    if args.live:
        if args.platform != "instagram" or not args.post:
            raise SocialAPIError(args.platform or "tiktok", "--live needs --platform instagram and --post")
        return InstagramClient().comments(args.post, limit=args.limit)
    store = Store()
    try:
        return store.comments(platform=args.platform, post_id=args.post, series=args.series)[: args.limit]
    finally:
        store.close()


def cmd_reply(args) -> dict:
    return InstagramClient().reply_to_comment(args.comment, args.message)


def cmd_hide(args) -> dict:
    return InstagramClient().hide_comment(args.comment, hide=not args.unhide)


def cmd_delete_comment(args) -> dict:
    if not args.yes:
        raise SocialAPIError("instagram", "deleting a comment cannot be undone: add --yes to confirm")
    return InstagramClient().delete_comment(args.comment)


def cmd_post(args) -> dict:
    platforms = PLATFORMS if args.platform == "both" else (args.platform,)
    duration = probe_duration(args.video) if args.video else None
    results = []
    store = Store()
    try:
        for platform in platforms:
            try:
                if platform == "instagram":
                    result = InstagramClient().publish_reel(args.video, caption=args.caption,
                                                            video_url=args.video_url or "")
                else:
                    if not args.video:
                        raise SocialAPIError("tiktok", "TikTok needs a local --video file")
                    result = TikTokClient().publish_video(args.video, caption=args.caption, mode=args.tiktok_mode,
                                                          privacy_level=args.privacy)
                if result.get("post_id"):
                    store.upsert_post(platform, result["post_id"], caption=args.caption,
                                      permalink=result.get("permalink", ""), posted_at=int(time.time()),
                                      duration=duration, series=args.series, episode=args.episode,
                                      local_video=args.video or "")
                results.append(result)
            except SocialAPIError as exc:
                results.append({"platform": platform, "error": str(exc)})
    finally:
        store.close()
    return {"results": results}


def cmd_tag(args) -> dict:
    store = Store()
    try:
        return {"updated": store.tag(args.platform, args.post, args.series, args.episode)}
    finally:
        store.close()


def cmd_series_rule(args) -> dict:
    credentials.save("series_rules", {args.name: args.keywords})
    return {"series_rules": credentials.load_all().get("series_rules", {})}


def cmd_weights(args) -> dict:
    weights = {**scoring.DEFAULT_WEIGHTS, **credentials.load_all().get("scoring", {})}
    if args.reset:
        weights = dict(scoring.DEFAULT_WEIGHTS)
    for item in args.set or []:
        name, _, value = item.partition("=")
        if name not in scoring.DEFAULT_WEIGHTS:
            raise SocialAPIError("scoring", f"unknown signal {name}; use one of {list(scoring.DEFAULT_WEIGHTS)}")
        weights[name] = float(value)
    if args.set or args.reset:
        credentials.save("scoring", weights)
    return {"weights": weights}


# ------------------------------------------------------------------ parser
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.services.social",
                                     description="Read and manage your own Instagram and TikTok accounts.")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("setup", help="save developer-app credentials")
    p.add_argument("platform", choices=PLATFORMS)
    p.add_argument("--app-id", default="", help="Instagram app ID")
    p.add_argument("--app-secret", default="", help="Instagram app secret (prompted if omitted)")
    p.add_argument("--client-key", default="", help="TikTok client key")
    p.add_argument("--client-secret", default="", help="TikTok client secret (prompted if omitted)")
    p.add_argument("--redirect-uri", default="", help="redirect URI registered in the app")
    p.set_defaults(func=cmd_setup)

    p = sub.add_parser("auth", help="connect an account with OAuth")
    p.add_argument("platform", choices=PLATFORMS)
    p.add_argument("--code", default="")
    p.add_argument("--redirect-url", default="", help="the full URL you were redirected to after approving")
    p.set_defaults(func=cmd_auth)

    p = sub.add_parser("status", help="which accounts are connected and when tokens expire")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("account", help="profile and follower numbers")
    p.add_argument("platform", choices=PLATFORMS)
    p.set_defaults(func=cmd_account)

    p = sub.add_parser("sync", help="pull posts, metrics and comments into local history")
    p.add_argument("--platform", choices=PLATFORMS)
    p.add_argument("--limit", type=int, default=50, help="most recent posts per platform")
    p.set_defaults(func=cmd_sync)

    p = sub.add_parser("report", help="rank episodes with the scoring algorithm")
    p.add_argument("--series", help="series name (default: every post)")
    p.add_argument("--age-hours", type=float, default=scoring.DEFAULT_AGE_HOURS)
    p.add_argument("--markdown", action="store_true", help="print a readable table instead of JSON")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("comments", help="list stored comments (or --live from Instagram)")
    p.add_argument("--platform", choices=PLATFORMS)
    p.add_argument("--post")
    p.add_argument("--series")
    p.add_argument("--live", action="store_true")
    p.add_argument("--limit", type=int, default=100)
    p.set_defaults(func=cmd_comments)

    p = sub.add_parser("reply", help="reply to an Instagram comment")
    p.add_argument("--comment", required=True)
    p.add_argument("--message", required=True)
    p.set_defaults(func=cmd_reply)

    p = sub.add_parser("hide", help="hide (or --unhide) an Instagram comment")
    p.add_argument("--comment", required=True)
    p.add_argument("--unhide", action="store_true")
    p.set_defaults(func=cmd_hide)

    p = sub.add_parser("delete-comment", help="delete an Instagram comment (permanent)")
    p.add_argument("--comment", required=True)
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=cmd_delete_comment)

    p = sub.add_parser("post", help="publish a video")
    p.add_argument("--platform", choices=(*PLATFORMS, "both"), required=True)
    p.add_argument("--video", help="local MP4 file")
    p.add_argument("--video-url", help="public URL (Instagram only, instead of --video)")
    p.add_argument("--caption", default="")
    p.add_argument("--series")
    p.add_argument("--episode", type=int)
    p.add_argument("--tiktok-mode", choices=("draft", "direct"), default="draft",
                   help="draft = send to your TikTok inbox (default); direct = post now")
    p.add_argument("--privacy", help="TikTok privacy level for direct posts, e.g. PUBLIC_TO_EVERYONE, SELF_ONLY")
    p.set_defaults(func=cmd_post)

    p = sub.add_parser("tag", help="assign a post to a series and episode")
    p.add_argument("--platform", choices=PLATFORMS, required=True)
    p.add_argument("--post", required=True)
    p.add_argument("--series", required=True)
    p.add_argument("--episode", type=int)
    p.set_defaults(func=cmd_tag)

    p = sub.add_parser("series-rule", help="auto-tag posts whose caption contains any keyword")
    p.add_argument("--name", required=True)
    p.add_argument("--keywords", nargs="+", required=True, help="e.g. '#mystory' 'my story'")
    p.set_defaults(func=cmd_series_rule)

    p = sub.add_parser("weights", help="show or change the scoring weights")
    p.add_argument("--set", nargs="*", metavar="SIGNAL=WEIGHT")
    p.add_argument("--reset", action="store_true")
    p.set_defaults(func=cmd_weights)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = args.func(args)
    except (SocialAPIError, ValueError, OSError) as exc:
        _print({"error": str(exc)})
        return 1
    if isinstance(result, str):
        print(result)
    else:
        _print(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
