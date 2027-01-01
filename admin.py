#!/usr/bin/env python3
"""Create a one-time first-user setup link for the local dashboard."""
import hashlib
import os
import secrets
import sys
from datetime import timedelta
from urllib.parse import quote

import db


def create_setup_link(base_url=None, ttl_minutes=15, path=None):
    conn = db.init(path)
    try:
        if conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            raise RuntimeError("An administrator already exists")
        token = secrets.token_urlsafe(32)
        expires = (db.now() + timedelta(minutes=ttl_minutes)).isoformat()
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        db.put(conn, "setup", f"{digest}|{expires}")
        conn.commit()
    finally:
        conn.close()

    if base_url is None:
        port = os.environ.get("PORT", "8080")
        base_url = os.environ.get("PANEL_BASE_URL", f"http://127.0.0.1:{port}")
    return f"{base_url.rstrip('/')}/setup?t={quote(token, safe='')}"


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv != ["create-setup-link"]:
        print("Usage: python admin.py create-setup-link", file=sys.stderr)
        return 2
    try:
        print(create_setup_link())
    except (OSError, RuntimeError) as exc:
        print(f"Setup link not created: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
