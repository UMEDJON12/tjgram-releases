import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import publish_to_telegram as publisher


class PublishHelpersTests(unittest.TestCase):
    def test_post_escapes_dynamic_text(self):
        post = publisher.format_post("1<&>2", ["A < B & C > D"], 1024 * 1024, "https://github.com/example/repo/releases/tag/v1")
        self.assertIn("TJ Gram 1&lt;&amp;&gt;2", post)
        self.assertIn("A &lt; B &amp; C &gt; D", post)
        self.assertNotIn("A < B", post)

    def test_post_truncates_long_changelog_and_links_release(self):
        post = publisher.format_post("1.0", [f"Change {i}: " + "x" * 300 for i in range(40)], 1024, "https://github.com/example/repo/releases/tag/v1")
        self.assertLessEqual(len(post), publisher.POST_LIMIT)
        self.assertIn("Полный список изменений:", post)
        self.assertIn("GitHub Releases", post)

    def test_apk_caption_contains_only_version_and_size(self):
        caption = publisher.build_apk_caption("1.0.10", 55_623_849)
        self.assertEqual(caption, "<b>TJ Gram 1.0.10</b> — установочный файл (APK, 53.0 МБ)")
        self.assertNotIn("SHA-256", caption)

    def test_hash_mismatch_stops_before_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            apk = Path(tmp) / "test.apk"
            apk.write_bytes(b"apk-data")
            manifest = {"sha256": "0" * 64, "sizeBytes": len(b"apk-data")}
            with self.assertRaisesRegex(publisher.PublishError, "SHA-256"):
                publisher.verify_apk(manifest, apk)

    def test_duplicate_detection_skips_both_sends(self):
        with tempfile.TemporaryDirectory() as tmp:
            apk = Path(tmp) / "TJ-Gram-1.apk"
            apk.write_bytes(b"apk")
            manifest_path = Path(tmp) / "update.json"
            digest = hashlib.sha256(b"apk").hexdigest()
            manifest_path.write_text(json.dumps({"versionName": "1", "versionCode": 1, "sha256": digest, "sizeBytes": 3}), encoding="utf-8")
            fake = FakeSession()
            with patch.object(publisher, "get_release", return_value=release_fixture()), \
                 patch.object(publisher, "download_assets", return_value=(manifest_path, apk)), \
                 patch.object(publisher, "is_already_published", return_value=True) as duplicate, \
                 patch.object(publisher, "send_announcement") as bot_send, \
                 patch.object(publisher, "upload_apk") as telethon_send:
                code = publisher.run({"GITHUB_TOKEN": "gh-token", "GITHUB_REPOSITORY": "owner/repo", "TG_API_ID": "1", "TG_API_HASH": "hash", "TG_STRING_SESSION": "session", "TG_BOT_TOKEN": "bot-token"}, fake)
            self.assertEqual(code, 0)
            duplicate.assert_called_once()
            bot_send.assert_not_called()
            telethon_send.assert_not_called()

    def test_dry_run_does_not_call_telegram_apis(self):
        with tempfile.TemporaryDirectory() as tmp:
            apk = Path(tmp) / "TJ-Gram-1.apk"
            apk.write_bytes(b"apk")
            digest = hashlib.sha256(b"apk").hexdigest()
            manifest_path = Path(tmp) / "update.json"
            manifest_path.write_text(json.dumps({"versionName": "1", "versionCode": 1, "sha256": digest, "sizeBytes": 3, "changelogs": {"ru": "• Исправления < & >"}}), encoding="utf-8")
            fake = FakeSession()
            with patch.object(publisher, "get_release", return_value=release_fixture()), \
                 patch.object(publisher, "download_assets", return_value=(manifest_path, apk)), \
                 patch.object(publisher, "send_announcement") as bot_send, \
                 patch.object(publisher, "is_already_published") as duplicate, \
                 patch.object(publisher, "upload_apk") as telethon_send:
                code = publisher.run({"GITHUB_TOKEN": "gh-token", "GITHUB_REPOSITORY": "owner/repo", "DRY_RUN": "true"}, fake)
            self.assertEqual(code, 0)
            bot_send.assert_not_called()
            duplicate.assert_not_called()
            telethon_send.assert_not_called()


class FakeSession:
    pass


def release_fixture():
    return {
        "tag_name": "v1",
        "html_url": "https://github.com/owner/repo/releases/tag/v1",
        "body": "Fallback changelog",
        "assets": [{"name": "TJ-Gram-1.apk", "browser_download_url": "https://example.test/app.apk"}],
    }


if __name__ == "__main__":
    unittest.main()
