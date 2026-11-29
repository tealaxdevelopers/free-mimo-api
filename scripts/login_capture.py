"""Capture MiMo Studio cookies with a real browser.

Run once, from the project root:
    python scripts/login_capture.py

A Chromium window opens on https://aistudio.xiaomimimo.com. Log in with the
Xiaomi account you want the proxy to use. The script waits until
/open-apis/user/mi/get answers with code 0, then writes cookies.json and a
ready-to-paste Cookie header to cookies.txt.

The profile is persistent (.mimo_profile), so the next run usually skips login.
"""
from __future__ import annotations

import json
import os
import sys
import time

BASE = "https://aistudio.xiaomimimo.com"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # project root, one level above scripts/
PROFILE = os.path.join(ROOT, ".mimo_profile")
COOKIE_JSON = os.path.join(ROOT, "cookies.json")
COOKIE_TXT = os.path.join(ROOT, "cookies.txt")


def main() -> int:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("playwright is not installed. Run: pip install playwright && playwright install chromium")
        return 2

    deadline = time.time() + 300
    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            PROFILE,
            headless=False,
            viewport={"width": 1280, "height": 900},
            args=["--disable-blink-features=AutomationControlled"],
        )
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(f"{BASE}/#/c", wait_until="domcontentloaded")

        print("[login] Log in to MiMo Studio in the opened browser window.")
        print("[login] Waiting up to 5 minutes for a valid session...")

        user = None
        while time.time() < deadline:
            try:
                result = page.evaluate(
                    """async () => {
                        const r = await fetch('/open-apis/user/mi/get', { credentials: 'same-origin' });
                        return { status: r.status, body: await r.json().catch(() => null) };
                    }"""
                )
            except Exception:
                result = None
            if result and result.get("status") == 200 and (result.get("body") or {}).get("code") == 0:
                user = (result["body"].get("data") or {})
                break
            page.wait_for_timeout(2000)

        if not user:
            print("[login] No valid session captured. Nothing written.")
            context.close()
            return 1

        cookies = context.cookies()
        with open(COOKIE_JSON, "w", encoding="utf-8") as f:
            json.dump(cookies, f, ensure_ascii=False, indent=2)

        header = "; ".join(f"{c['name']}={c['value']}" for c in cookies if c.get("name"))
        with open(COOKIE_TXT, "w", encoding="utf-8") as f:
            f.write(header)

        print(f"[login] session OK: {user.get('userName', '?')} (userId {user.get('userId', '?')})")
        print(f"[login] wrote {COOKIE_JSON} ({len(cookies)} cookies)")
        print(f"[login] wrote {COOKIE_TXT}")
        context.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
