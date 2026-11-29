"""List / remove MiMo Studio conversations created by the proxy.

Default is a dry run. Pass --apply to actually delete, optionally --all to
include every conversation (not just the proxy's "API Chat" ones).

    python scripts/cleanup_conversations.py
    python scripts/cleanup_conversations.py --apply
"""
from __future__ import annotations

import asyncio
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mimo_api.config import CONFIG  # noqa: E402
from mimo_api.mimo_client import mimo_client  # noqa: E402


DEFAULT_TITLE = "API Chat"


async def list_conversations(client, fastchat: bool):
    path = ("/fastchat" if fastchat else "") + "/open-apis/chat/conversation/list"
    found = []
    page = 1
    while True:
        resp = await client.post(
            mimo_client._url(path),
            headers=mimo_client._headers("application/json"),
            json={"pageInfo": {"pageNum": page, "pageSize": 20}},
        )
        if resp.status_code != 200:
            print(f"[warn] list page {page} returned HTTP {resp.status_code}")
            break
        body = resp.json()
        data = body.get("data") if isinstance(body.get("data"), dict) else {}
        rows = data.get("dataList") if isinstance(data.get("dataList"), list) else []
        found.extend(row for row in rows if isinstance(row, dict))
        total = int(data.get("total") or 0)
        if not rows or len(found) >= total:
            break
        page += 1
    return found


async def delete_conversations(client, ids, fastchat: bool):
    path = ("/fastchat" if fastchat else "") + "/open-apis/chat/conversation/delete"
    # The site deletes them in small batches; keep the same shape.
    for start in range(0, len(ids), 20):
        batch = ids[start:start + 20]
        resp = await client.post(
            mimo_client._url(path),
            headers=mimo_client._headers("application/json"),
            json=batch,
        )
        print(f"  delete batch {start // 20 + 1}: HTTP {resp.status_code}")


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="actually delete")
    parser.add_argument("--all", action="store_true", help="delete every conversation")
    args = parser.parse_args()

    await mimo_client.check_auth(force=True)
    async with mimo_client._client() as client:
        for fastchat in (False, True):
            label = "UltraSpeed" if fastchat else "MiMo Chat"
            rows = await list_conversations(client, fastchat)
            targets = [
                row for row in rows
                if args.all or (row.get("title") or "") == DEFAULT_TITLE
            ]
            print(f"[{label}] {len(rows)} conversations, {len(targets)} to remove")
            for row in targets[:10]:
                print(f"  {row.get('createTime')}  {row.get('title')}  {row.get('conversationId')}")
            if len(targets) > 10:
                print(f"  ... {len(targets) - 10} more")
            if targets and args.apply:
                ids = [str(row["conversationId"]) for row in targets if row.get("conversationId")]
                await delete_conversations(client, ids, fastchat)

    if not args.apply:
        print("Dry run only. Pass --apply to delete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
