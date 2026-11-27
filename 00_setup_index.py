"""Create the test index with the Moss Python SDK (needs `pip install "moss>=1.22.0"`).

The index is a small made-up product FAQ with facts a model cannot guess, so a
grounded answer is easy to tell from an ungrounded one.
"""
import asyncio
import json
import os
import sys

from common import ROOT, load_env

INDEX = "worksample-faq"


def documents():
    return json.loads((ROOT / "data" / "faq.json").read_text())


async def main():
    from moss import DocumentInfo, MossClient

    pid, key = load_env()
    client = MossClient(pid, key)
    docs = [DocumentInfo(id=d["id"], text=d["text"], metadata=d.get("metadata", {})) for d in documents()]
    try:
        await client.create_index(INDEX, docs, "moss-minilm")
        print(f"created index {INDEX} with {len(docs)} documents")
    except Exception as e:  # already exists, or a real failure: print it either way
        print(f"create_index raised: {type(e).__name__}: {e}")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
