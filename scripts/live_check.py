"""Live smoke test against MiMo. Requires cookies.json.

    python scripts/live_check.py ["prompt"] [model]
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mimo_api.mimo_client import mimo_client  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


async def main() -> int:
    prompt = sys.argv[1] if len(sys.argv) > 1 else "Merhaba. Tek cumlelik kisa bir cevap ver."
    model = sys.argv[2] if len(sys.argv) > 2 else "mimo-v2.6-flash"

    user = await mimo_client.check_auth(force=True)
    print(f"[auth] {user.get('userName')} (userId {user.get('userId')})")

    content: list[str] = []
    reasoning: list[str] = []
    finish = None
    async for event in mimo_client.stream_chat(prompt, model=model):
        etype = event.get("type")
        if etype == "content":
            content.append(event.get("delta", ""))
        elif etype == "reasoning":
            reasoning.append(event.get("delta", ""))
        elif etype == "finish":
            finish = event
        else:
            print("[event]", json.dumps(event, ensure_ascii=False)[:300])

    print(f"[model] {model}")
    print(f"[reasoning chars] {sum(len(x) for x in reasoning)}")
    print("[content]")
    print("".join(content))
    print("[finish]", json.dumps(finish, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
