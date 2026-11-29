"""Live check of the context-file path (needs cookies.json).

    python scripts/live_upload_check.py [model]

Step 1 uploads a small text file and prints what MiMo answered at each stage.
Step 2 sends a prompt that can only be answered from the uploaded file.
"""
import asyncio
import json
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mimo_api.config import CONFIG  # noqa: E402
from mimo_api.mimo_client import mimo_client  # noqa: E402
from mimo_api.prompt import Prompt  # noqa: E402

SECRET = "PINEAPPLE-42"


async def main() -> int:
    model = sys.argv[1] if len(sys.argv) > 1 else CONFIG.default_model
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    await mimo_client.check_auth(force=True)

    print(f"[1/2] uploading a test file ({model})")
    media = await mimo_client._upload_text("check.txt", f"The secret word is {SECRET}.\n", model)
    print(json.dumps(media, ensure_ascii=False, indent=2))

    print("[2/2] asking about the file through the normal path")
    question = f"The secret word is {SECRET}. What is the secret word?"
    prompt = Prompt(
        message=question,
        context=f"[CONVERSATION]\n{question}\n\n[INSTRUCTION]\nAnswer the user's message sent with this request.",
        tail="[INSTRUCTION]\nAnswer the user's message sent with this request.",
        needs_file=True,
    )
    answer = ""
    async for event in mimo_client.stream_chat(prompt, model=model):
        if event["type"] == "content":
            answer += event["delta"]
    print("answer:", answer.strip())
    print("OK" if SECRET in answer else "the answer does not contain the secret word")
    return 0 if SECRET in answer else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
