"""Upload a tool script to a running agent-service.

    python demo/upload_tool.py <tool_id> <path/to/script.py> [--url ...] [--token ...]
"""
import argparse
import json
import pathlib

import httpx


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("tool_id")
    p.add_argument("script")
    p.add_argument("--url", default="http://localhost:8099")
    p.add_argument("--token")
    args = p.parse_args()

    headers = {"Authorization": args.token} if args.token else {}
    r = httpx.post(f"{args.url}/api/v1/agent/tools", headers=headers, json={
        "id": args.tool_id, "source": pathlib.Path(args.script).read_text(),
    })
    print(r.status_code, json.dumps(r.json(), indent=2))


if __name__ == "__main__":
    main()
