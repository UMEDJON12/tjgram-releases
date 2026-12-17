#!/usr/bin/env python3
"""Interactively generate a Telethon StringSession for a trusted local machine."""

import getpass
import os
import sys


def main() -> int:
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
    except ImportError:
        print("Install Telethon first: python -m pip install telethon", file=sys.stderr)
        return 1

    api_id = os.environ.get("TG_API_ID", "").strip() or input("Telegram API ID: ").strip()
    api_hash = os.environ.get("TG_API_HASH", "").strip() or getpass.getpass("Telegram API hash: ").strip()
    if not api_id.isdigit() or not api_hash:
        print("A numeric API ID and API hash are required.", file=sys.stderr)
        return 1

    client = TelegramClient(StringSession(), int(api_id), api_hash)
    try:
        client.start()
        session = client.session.save()
    except Exception:
        print("Could not create the Telegram session. Check the API credentials and login flow.", file=sys.stderr)
        return 1
    finally:
        client.disconnect()

    print("\nStore the following StringSession as the private GitHub Actions secret TG_STRING_SESSION:")
    print(session)
    print("Treat this value like a password. Do not commit it or share it.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
