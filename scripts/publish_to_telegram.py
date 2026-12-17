#!/usr/bin/env python3
"""Validate a GitHub release and publish its announcement and APK to Telegram."""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests

API_ROOT = "https://api.github.com"
BOT_API_ROOT = "https://api.telegram.org"
DEFAULT_CHANNEL = "@tjgram_official"
POST_LIMIT = 3900


class PublishError(RuntimeError):
    """An expected, safe-to-display publication error."""


def github_headers(token: str) -> dict[str, str]:
    return {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}", "X-GitHub-Api-Version": "2022-11-28"}


def get_release(repository: str, tag: str, token: str, session: Any = requests) -> dict[str, Any]:
    headers = github_headers(token)
    if tag:
        url = f"{API_ROOT}/repos/{repository}/releases/tags/{quote(tag, safe='')}"
    else:
        url = f"{API_ROOT}/repos/{repository}/releases/latest"
    response = session.get(url, headers=headers, timeout=30)
    if response.status_code == 404:
        raise PublishError("GitHub release not found; check the repository and release tag")
    response.raise_for_status()
    release = response.json()
    if release.get("draft") or release.get("prerelease"):
        raise PublishError("Draft and prerelease releases are not published to the channel")
    return release


def download_file(url: str, target: Path, token: str, session: Any = requests) -> None:
    headers = github_headers(token) if "api.github.com" in url else {"User-Agent": "tjgram-release-publisher"}
    with session.get(url, headers=headers, stream=True, timeout=(30, 180)) as response:
        response.raise_for_status()
        with target.open("wb") as output:
            for block in response.iter_content(chunk_size=1024 * 1024):
                if block:
                    output.write(block)


def download_assets(release: dict[str, Any], token: str, directory: Path, session: Any = requests) -> tuple[Path, Path]:
    assets = release.get("assets", [])
    manifest_asset = next((a for a in assets if a.get("name") == "update.json"), None)
    apk_asset = next((a for a in assets if re.fullmatch(r"TJ-Gram-.+\.apk", a.get("name", ""), re.I)), None)
    if not manifest_asset or not apk_asset:
        raise PublishError("Release assets must include update.json and TJ-Gram-*.apk")
    manifest_path, apk_path = directory / "update.json", directory / apk_asset["name"]
    download_file(manifest_asset["browser_download_url"], manifest_path, token, session)
    download_file(apk_asset["browser_download_url"], apk_path, token, session)
    return manifest_path, apk_path


def load_manifest(path: Path) -> dict[str, Any]:
    try:
        with path.open(encoding="utf-8") as handle:
            manifest = json.load(handle)
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise PublishError("Could not read update.json from the release") from None
    for key in ("versionName", "versionCode"):
        if manifest.get(key) in (None, ""):
            raise PublishError(f"update.json is missing {key}")
    return manifest


def verify_apk(manifest: dict[str, Any], apk_path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with apk_path.open("rb") as apk:
        for chunk in iter(lambda: apk.read(1024 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
    actual_hash = digest.hexdigest()
    expected_hash = manifest.get("sha256")
    expected_size = manifest.get("sizeBytes")
    if expected_hash and str(expected_hash).lower() != actual_hash:
        raise PublishError("APK SHA-256 does not match update.json; nothing was published")
    if expected_size not in (None, ""):
        try:
            expected_size = int(expected_size)
        except (TypeError, ValueError):
            raise PublishError("update.json sizeBytes is invalid; nothing was published") from None
        if expected_size != size:
            raise PublishError("APK size does not match update.json; nothing was published")
    return actual_hash, size


def clean_changelog(value: Any) -> list[str]:
    if isinstance(value, dict):
        value = value.get("ru") or value.get("ru-RU") or ""
    if not isinstance(value, str):
        return []
    lines = [re.sub(r"^\s*(?:[-*•‣]+|\d+[.)])\s*", "", line).strip() for line in value.splitlines()]
    return [line for line in lines if line]


def changelog_for(manifest: dict[str, Any], release_body: str) -> list[str]:
    changes = clean_changelog((manifest.get("changelogs") or {}).get("ru"))
    if not changes:
        changes = clean_changelog(manifest.get("changelog"))
    if not changes:
        changes = clean_changelog(release_body)
    return changes


def format_post(version_name: str, changes: list[str], size_bytes: int, release_url: str) -> str:
    size_mb = size_bytes / (1024 * 1024)
    fixed = (
        f"<b>TJ Gram {html.escape(str(version_name), quote=True)}</b>\n\n",
        f"\n\nРазмер APK: {size_mb:.1f} МБ.\n"
        "Если TJ Gram уже установлен, обновление можно загрузить прямо в приложении.",
    )

    def body(items: list[str]) -> str:
        return "\n".join(f"• {html.escape(item, quote=True)}" for item in items)

    current = list(changes)
    text = fixed[0] + body(current) + fixed[1]
    if len(text) <= POST_LIMIT:
        return text
    link_line = f'\n\nПолный список изменений: <a href="{html.escape(release_url, quote=True)}">GitHub Releases</a>'
    while current and len(fixed[0] + body(current) + link_line + fixed[1]) > POST_LIMIT:
        current.pop()
    text = fixed[0] + body(current) + link_line + fixed[1]
    if len(text) > POST_LIMIT:
        raise PublishError("Release metadata leaves no room for a Telegram post within the 4096-character limit")
    return text


def is_already_published(channel: str, version_name: str, api_id: int, api_hash: str, string_session: str) -> bool:
    try:
        from telethon.sync import TelegramClient
        from telethon.sessions import StringSession
    except ImportError:
        raise PublishError("Telethon is required for Telegram duplicate checks") from None
    client = TelegramClient(StringSession(string_session), api_id, api_hash)
    try:
        client.start()
        marker = f"TJ Gram {version_name}"
        return any(marker in (message.message or "") for message in client.get_messages(channel, limit=10))
    except Exception:
        raise PublishError("Could not check recent channel messages using the configured Telegram session") from None
    finally:
        try:
            client.disconnect()
        except Exception:
            pass


def send_announcement(token: str, channel: str, text: str, apk_url: str, session: Any = requests) -> None:
    url = f"{BOT_API_ROOT}/bot{token}/sendMessage"
    payload = {
        "chat_id": channel,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
        "reply_markup": {"inline_keyboard": [
            [{"text": "Скачать с GitHub (APK)", "url": apk_url}],
            [{"text": "Получить или продлить доступ", "url": "https://t.me/tjgram_license_admin_bot"}],
            [{"text": "Группа обсуждения", "url": "https://t.me/tjgram_discussion"}],
        ]},
    }
    for attempt in range(3):
        try:
            response = session.post(url, json=payload, timeout=30)
            response.raise_for_status()
            if response.json().get("ok") is True:
                return
            raise PublishError("Telegram Bot API rejected the announcement")
        except PublishError:
            raise
        except Exception:
            if attempt == 2:
                raise PublishError("Could not send the Telegram announcement after three attempts") from None
            time.sleep(2 * (attempt + 1))


def build_apk_caption(version_name: str, size_bytes: int) -> str:
    return (
        f"<b>TJ Gram {html.escape(str(version_name), quote=True)}</b> — установочный файл "
        f"(APK, {size_bytes / (1024 * 1024):.1f} МБ)"
    )


def upload_apk(channel: str, apk_path: Path, filename: str, version_name: str, size_bytes: int,
               api_id: int, api_hash: str, string_session: str) -> None:
    try:
        from telethon.sync import TelegramClient
        from telethon.sessions import StringSession
    except ImportError:
        raise PublishError("Telethon is required to upload the APK") from None
    client = TelegramClient(StringSession(string_session), api_id, api_hash)
    caption = build_apk_caption(version_name, size_bytes)
    try:
        client.start()
        client.send_file(channel, str(apk_path), force_document=True, silent=True, parse_mode="html", caption=caption, file_name=filename)
    except Exception:
        raise PublishError("Could not upload the APK with the configured Telegram session") from None
    finally:
        try:
            client.disconnect()
        except Exception:
            pass


def _truthy(name: str, env: dict[str, str] | None = None) -> bool:
    source = env if env is not None else os.environ
    return source.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def run(env: dict[str, str] | None = None, session: Any = requests) -> int:
    env = env or os.environ
    token = env.get("GITHUB_TOKEN", "")
    repository = env.get("GITHUB_REPOSITORY", "")
    if not token or not repository:
        raise PublishError("GITHUB_TOKEN and GITHUB_REPOSITORY are required")
    release = get_release(repository, env.get("RELEASE_TAG", "").strip(), token, session)
    tag = release.get("tag_name", "release")
    with tempfile.TemporaryDirectory(prefix="tjgram-release-") as temporary:
        directory = Path(temporary)
        manifest_path, apk_path = download_assets(release, token, directory, session)
        manifest = load_manifest(manifest_path)
        sha256, size_bytes = verify_apk(manifest, apk_path)
        version = str(manifest["versionName"])
        apk_asset = next(a for a in release["assets"] if a["name"] == apk_path.name)
        apk_url = str(manifest.get("apkUrl") or apk_asset["browser_download_url"])
        post = format_post(version, changelog_for(manifest, release.get("body") or ""), size_bytes, release["html_url"])
        print(f"Release: {tag}")
        print(f"Version: {version} (code {manifest['versionCode']})")
        print(f"APK: {size_bytes} bytes; SHA-256 verified ({sha256})")
        print("Telegram post:\n" + post)
        print("Buttons:\n1. Скачать с GitHub (APK) → " + apk_url)
        print("2. Получить или продлить доступ → https://t.me/tjgram_license_admin_bot")
        print("3. Группа обсуждения → https://t.me/tjgram_discussion")
        if _truthy("DRY_RUN", env):
            print("Dry run complete; no Telegram API calls were made.")
            return 0

        channel = env.get("TG_CHANNEL", DEFAULT_CHANNEL).strip() or DEFAULT_CHANNEL
        try:
            api_id = int(env.get("TG_API_ID", ""))
        except ValueError:
            api_id = 0
        api_hash, string_session = env.get("TG_API_HASH", ""), env.get("TG_STRING_SESSION", "")
        bot_token = env.get("TG_BOT_TOKEN", "")
        if not (api_id and api_hash and string_session and bot_token):
            raise PublishError("Telegram secrets are incomplete; set TG_BOT_TOKEN, TG_API_ID, TG_API_HASH, and TG_STRING_SESSION")
        if not _truthy("FORCE", env) and is_already_published(channel, version, api_id, api_hash, string_session):
            print("Already published; duplicate check found this version in the last 10 channel messages.")
            return 0
        send_announcement(bot_token, channel, post, apk_url, session)
        upload_apk(channel, apk_path, f"TJ-Gram-{version}.apk", version, size_bytes, api_id, api_hash, string_session)
        print("Telegram announcement and APK upload completed.")
    return 0


def main() -> int:
    try:
        return run()
    except PublishError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    except Exception as error:
        # Do not print exception text: HTTP libraries may include credential-bearing URLs.
        print(f"Error: unexpected {type(error).__name__}; sensitive values were suppressed", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
