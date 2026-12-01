import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from app.services.social import credentials, scoring
from app.services.social.__main__ import main as cli_main
from app.services.social.http import SocialAPIError, redact
from app.services.social.instagram import InstagramClient, _flatten_insights
from app.services.social.store import Store, detect_episode, match_series
from app.services.social.sync import sync_instagram, sync_tiktok
from app.services.social.tiktok import MAX_CHUNK, TikTokClient, plan_chunks


def _resp(payload, status=200):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = payload
    r.text = json.dumps(payload)
    return r


class _TempDataDir(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._env = patch.dict(os.environ, {"SOCIAL_DATA_DIR": self._tmp.name}, clear=False)
        self._env.start()
        for name in list(os.environ):
            if name.startswith(("SOCIAL_IG_", "SOCIAL_TIKTOK_")):
                os.environ.pop(name)

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()


class CredentialsTests(_TempDataDir):
    def test_save_is_private_and_env_overrides(self):
        credentials.save("instagram", {"app_id": "1", "app_secret": "s3cret"})
        path = Path(self._tmp.name) / "config.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        with patch.dict(os.environ, {"SOCIAL_IG_APP_ID": "env-id"}):
            self.assertEqual(credentials.load("instagram")["app_id"], "env-id")
        self.assertEqual(credentials.masked("instagram")["app_secret"], "set")

    def test_redact_hides_tokens(self):
        text = redact("https://x?access_token=abc123&client_secret=zzz Bearer tok.en")
        self.assertNotIn("abc123", text)
        self.assertNotIn("zzz", text)
        self.assertNotIn("tok.en", text)


class HelpersTests(unittest.TestCase):
    def test_detect_episode(self):
        self.assertEqual(detect_episode("The Lost Key - Ep 3 #mystery"), 3)
        self.assertEqual(detect_episode("part 12 of the saga"), 12)
        self.assertEqual(detect_episode("Episode #7"), 7)
        self.assertIsNone(detect_episode("no number here, step 4"))

    def test_match_series(self):
        rules = {"Lost Key": ["#lostkey"]}
        self.assertEqual(match_series("Ep 2 #LostKey", rules), "Lost Key")
        self.assertEqual(match_series("other", rules), "")

    def test_plan_chunks(self):
        self.assertEqual(plan_chunks(1000), (1000, 1))
        self.assertEqual(plan_chunks(MAX_CHUNK), (MAX_CHUNK, 1))
        size = MAX_CHUNK + 5 * 1024 * 1024 + 7
        chunk, count = plan_chunks(size)
        self.assertEqual(chunk, 10 * 1024 * 1024)
        self.assertEqual(count, size // chunk)
        # The last chunk absorbs the remainder and stays under TikTok's 128 MB cap.
        self.assertLess(size - chunk * (count - 1), 128 * 1024 * 1024)
        with self.assertRaises(ValueError):
            plan_chunks(0)

    def test_flatten_insights(self):
        data = {"data": [
            {"name": "views", "values": [{"value": 120}]},
            {"name": "reach", "total_value": {"value": 90}},
            {"name": "broken", "values": []},
        ]}
        self.assertEqual(_flatten_insights(data), {"views": 120, "reach": 90})


class InstagramTests(_TempDataDir):
    def _client(self, session):
        return InstagramClient({"access_token": "tok", "user_id": "17841"}, session=session, sleep=lambda s: None)

    def test_publish_reel_resumable_flow(self):
        session = MagicMock()
        session.request.side_effect = [
            _resp({"id": "container1"}),                 # create container
            _resp({"status_code": "IN_PROGRESS"}),       # poll
            _resp({"status_code": "FINISHED"}),          # poll
            _resp({"id": "media9"}),                     # publish
            _resp({"permalink": "https://instagr.am/p/x"}),
        ]
        session.post.return_value = _resp({"success": True})
        with tempfile.NamedTemporaryFile(suffix=".mp4") as f:
            f.write(b"0" * 1234)
            f.flush()
            result = self._client(session).publish_reel(f.name, caption="Ep 1")
        self.assertEqual(result, {"platform": "instagram", "post_id": "media9",
                                  "permalink": "https://instagr.am/p/x"})
        create_params = session.request.call_args_list[0].kwargs["params"]
        self.assertEqual(create_params["media_type"], "REELS")
        self.assertEqual(create_params["upload_type"], "resumable")
        upload = session.post.call_args
        self.assertIn("rupload.facebook.com/ig-api-upload/", upload.args[0])
        self.assertEqual(upload.kwargs["headers"]["file_size"], "1234")

    def test_container_error_raises(self):
        session = MagicMock()
        session.request.side_effect = [_resp({"id": "c"}), _resp({"status_code": "ERROR", "status": "bad codec"})]
        with self.assertRaises(SocialAPIError):
            self._client(session).publish_reel(video_url="https://example.com/v.mp4")

    def test_api_error_surfaces_message(self):
        session = MagicMock()
        session.request.return_value = _resp({"error": {"message": "Invalid OAuth access token"}}, 400)
        with self.assertRaises(SocialAPIError) as ctx:
            self._client(session).account()
        self.assertIn("Invalid OAuth", str(ctx.exception))

    def test_exchange_code_stores_long_lived_token(self):
        session = MagicMock()
        session.post.return_value = _resp({"access_token": "short", "user_id": 42})
        session.get.return_value = _resp({"access_token": "long", "expires_in": 5184000})
        client = InstagramClient({"app_id": "1", "app_secret": "s", "redirect_uri": "https://x/"}, session=session)
        out = client.exchange_code("abc#_")
        self.assertEqual(session.post.call_args.kwargs["data"]["code"], "abc")
        self.assertEqual(out["user_id"], "42")
        self.assertEqual(credentials.load("instagram")["access_token"], "long")


class TikTokTests(_TempDataDir):
    def test_draft_upload_single_chunk(self):
        session = MagicMock()
        session.request.side_effect = [
            _resp({"data": {"publish_id": "p1", "upload_url": "https://upload/1"}, "error": {"code": "ok"}}),
            _resp({"data": {"status": "SEND_TO_USER_INBOX"}, "error": {"code": "ok"}}),
        ]
        session.put.return_value = _resp({}, 201)
        client = TikTokClient({"access_token": "tok"}, session=session, sleep=lambda s: None)
        with tempfile.NamedTemporaryFile(suffix=".mp4") as f:
            f.write(b"1" * 500)
            f.flush()
            result = client.publish_video(f.name, caption="Ep 2", mode="draft")
        self.assertEqual(result["status"], "SEND_TO_USER_INBOX")
        init = session.request.call_args_list[0]
        self.assertTrue(init.args[1].endswith("/v2/post/publish/inbox/video/init/"))
        self.assertEqual(init.kwargs["json"]["source_info"]["total_chunk_count"], 1)
        self.assertEqual(session.put.call_args.kwargs["headers"]["Content-Range"], "bytes 0-499/500")

    def test_direct_post_respects_allowed_privacy(self):
        session = MagicMock()
        session.request.side_effect = [
            _resp({"data": {"privacy_level_options": ["SELF_ONLY"]}, "error": {"code": "ok"}}),
        ]
        client = TikTokClient({"access_token": "tok"}, session=session)
        with tempfile.NamedTemporaryFile(suffix=".mp4") as f:
            f.write(b"1" * 10)
            f.flush()
            with self.assertRaises(SocialAPIError):
                client.publish_video(f.name, mode="direct", privacy_level="PUBLIC_TO_EVERYONE")

    def test_invalid_token_triggers_refresh_and_retry(self):
        session = MagicMock()
        session.request.side_effect = [
            _resp({"data": {}, "error": {"code": "access_token_invalid", "message": "expired"}}, 401),
            _resp({"data": {"user": {"display_name": "me"}}, "error": {"code": "ok"}}),
        ]
        session.post.return_value = _resp({"access_token": "new", "refresh_token": "r2", "expires_in": 86400,
                                           "refresh_expires_in": 100, "open_id": "o"})
        client = TikTokClient({"access_token": "old", "refresh_token": "r1", "client_key": "k",
                               "client_secret": "s"}, session=session)
        self.assertEqual(client.account()["display_name"], "me")
        self.assertEqual(session.request.call_args.kwargs["headers"]["Authorization"], "Bearer new")


class SyncAndScoringTests(_TempDataDir):
    def test_end_to_end_ranking(self):
        store = Store(Path(self._tmp.name) / "e.db")
        now = int(time.time())
        day = 86400

        tiktok = MagicMock()
        tiktok.list_videos.return_value = [
            {"id": 1, "video_description": "Lost Key ep 1", "create_time": now - 10 * day, "duration": 40,
             "view_count": 1000, "like_count": 50, "comment_count": 5, "share_count": 2, "share_url": "u1"},
            {"id": 2, "video_description": "Lost Key ep 2", "create_time": now - 8 * day, "duration": 40,
             "view_count": 9000, "like_count": 900, "comment_count": 120, "share_count": 80, "share_url": "u2"},
        ]
        tiktok.refresh_token_if_needed.return_value = False
        credentials.save("series_rules", {"Lost Key": ["lost key"]})
        sync_tiktok(store, client=tiktok)

        ig = MagicMock()
        ig.list_media.return_value = [
            {"id": "a", "caption": "Lost Key ep 1", "media_product_type": "REELS", "like_count": 10,
             "comments_count": 1, "timestamp": "2026-11-20T10:00:00+0000", "permalink": "p"},
        ]
        ig.media_insights.return_value = {"views": 500, "reach": 400, "likes": 10, "comments": 1,
                                          "shares": 0, "saved": 1, "ig_reels_avg_watch_time": 12000}
        ig.comments.return_value = [{"id": "c1", "text": "Love this! When is part 2?", "username": "fan",
                                     "timestamp": "2026-11-20T11:00:00+0000",
                                     "replies": {"data": [{"id": "c2", "text": "soon", "username": "me"}]}}]
        result = sync_instagram(store, client=ig)
        self.assertEqual(result["comments"], 2)

        report = scoring.build_report(store, series="Lost Key")
        self.assertEqual([e["episode"] for e in report["episodes"]], [2, 1])
        self.assertGreater(report["episodes"][0]["score"], report["episodes"][1]["score"])
        ep1 = report["episodes"][1]
        self.assertEqual({p["platform"] for p in ep1["posts"]}, {"instagram", "tiktok"})
        ig_post = next(p for p in ep1["posts"] if p["platform"] == "instagram")
        # Duration borrowed from the TikTok copy makes the watch signal available.
        self.assertAlmostEqual(ig_post["signals"]["watch"], 0.3)
        self.assertEqual(report["comments"]["asking_for_more"], 1)
        self.assertEqual(report["comments"]["positive_share"], 0.5)
        store.close()

    def test_manual_tag_survives_resync(self):
        store = Store(Path(self._tmp.name) / "e.db")
        store.upsert_post("tiktok", "9", caption="random clip")
        store.tag("tiktok", "9", "Side Quest", 4)
        store.upsert_post("tiktok", "9", caption="random clip edited")
        post = store.posts()[0]
        self.assertEqual((post["series"], post["episode"]), ("Side Quest", 4))
        store.close()


class CliTests(_TempDataDir):
    def test_auth_prints_url_and_status_hides_secrets(self):
        credentials.save("tiktok", {"client_key": "ck", "client_secret": "cs", "redirect_uri": "https://x/cb"})
        with patch("builtins.print") as printed:
            self.assertEqual(cli_main(["auth", "tiktok"]), 0)
        out = json.loads(printed.call_args.args[0])
        self.assertIn("client_key=ck", out["url"])
        self.assertIn("video.publish", out["url"])
        with patch("builtins.print") as printed:
            cli_main(["status"])
        self.assertNotIn("cs", json.loads(printed.call_args.args[0])["tiktok"]["client_secret"].replace("set", ""))

    def test_delete_requires_confirmation(self):
        with patch("builtins.print") as printed:
            self.assertEqual(cli_main(["delete-comment", "--comment", "1"]), 1)
        self.assertIn("--yes", printed.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
