"""Run the demo prompts against a running agent-service and print the traces.

    python demo/run_demo.py --token "Bearer <admin JWT>" [--only parallel]
"""
import argparse
import json
import pathlib

import httpx

HERE = pathlib.Path(__file__).parent


def show(case: dict, data: dict) -> None:
    print(f"\n=== {case['id']}: {case['shows']}")
    print(f"Q: {case['message']}")
    for d in data["decisions"]:
        calls = ", ".join(c["tool"] for c in d["tool_calls"]) or "(final answer)"
        print(f"  LLM turn {d['llm_turn']}: {calls}")
    for e in data["executions"]:
        print(f"    {e['start_ms']:>6}ms -> {e['end_ms']:>6}ms  {e['tool']}  [{e['status']}]")
    print(f"A: {data['answer']}")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://localhost:8099")
    p.add_argument("--token", required=True)
    p.add_argument("--only")
    args = p.parse_args()

    cases = json.loads((HERE / "prompts.json").read_text())
    with httpx.Client(base_url=args.url, timeout=180) as client:
        for case in cases:
            if args.only and case["id"] != args.only:
                continue
            r = client.post("/api/v1/agent/chat", json={"message": case["message"]},
                            headers={"Authorization": args.token})
            r.raise_for_status()
            show(case, r.json())


if __name__ == "__main__":
    main()
