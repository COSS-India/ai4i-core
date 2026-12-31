"""Score an OpenAI-compatible model on tool calling (phase 0 gate).

Usage:
  python run.py --base-url http://HOST:8000/v1 --model google/gemma-4-E4B-it
  python run.py --base-url https://GATEWAY/api/v1/inference --model <serviceId> --api-key $KEY
Stdlib only. Each case runs --repeats times; a case passes only if every repeat passes.
"""
import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

TYPE_MAP = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "object": dict, "array": list}


def chat(base_url, model, api_key, messages, tools, timeout):
    body = {"model": model, "messages": messages, "tools": tools, "tool_choice": "auto", "temperature": 0, "max_tokens": 512}
    req = urllib.request.Request(base_url.rstrip("/") + "/chat/completions", data=json.dumps(body).encode(), method="POST")
    req.add_header("Content-Type", "application/json")
    if api_key:
        req.add_header("Authorization", f"Bearer {api_key}")
    for _ in range(10):
        t0 = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.load(r)
            return data["choices"][0]["message"], int((time.monotonic() - t0) * 1000)
        except urllib.error.HTTPError as e:
            if e.code != 429:
                raise
            time.sleep(int(e.headers.get("Retry-After") or 10) + 1)
    raise TimeoutError("still rate-limited after 10 retries")


def schema_errors(args, schema):
    errs = []
    props = schema.get("properties", {})
    for key in schema.get("required", []):
        if key not in args:
            errs.append(f"missing {key}")
    for key, val in args.items():
        if key not in props:
            if schema.get("additionalProperties") is False:
                errs.append(f"extra {key}")
            continue
        p = props[key]
        if "type" in p and not isinstance(val, TYPE_MAP[p["type"]]):
            errs.append(f"{key} type")
        if "enum" in p and val not in p["enum"]:
            errs.append(f"{key}={val!r} not in enum")
    return errs


def parse_calls(message, schemas):
    calls, errs = [], []
    for tc in message.get("tool_calls") or []:
        fn = tc.get("function", {})
        name = fn.get("name")
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except json.JSONDecodeError:
            errs.append(f"{name}: arguments not JSON")
            continue
        if name not in schemas:
            errs.append(f"unknown tool {name}")
            continue
        errs += [f"{name}: {e}" for e in schema_errors(args, schemas[name])]
        calls.append({"id": tc.get("id"), "name": name, "args": args})
    return calls, errs


def matches(call, want):
    return call["name"] == want["name"] and all(str(call["args"].get(k)) == str(v) for k, v in want["args"].items())


def check_expected(calls, expect):
    missing = [w for w in expect if not any(matches(c, w) for c in calls)]
    return [f"expected {w['name']}{w['args']}" for w in missing]


def run_case(case, cfg, tools, schemas, results):
    errs = []
    messages = [{"role": "system", "content": "You are an admin assistant. Use tools for facts. Ask when a required value is missing."},
                {"role": "user", "content": case["prompt"]}]
    msg, ms = chat(cfg.base_url, cfg.model, cfg.api_key, messages, tools, cfg.timeout)
    calls, parse_errs = parse_calls(msg, schemas)
    errs += parse_errs
    names = [c["name"] for c in calls]
    expect = case.get("expect")
    if expect == []:
        if calls:
            errs.append(f"called {names}, expected no tool")
    elif expect:
        errs += check_expected(calls, expect)
        if case.get("parallel") and len(calls) < len(expect):
            errs.append(f"not parallel: {len(calls)} call(s) in turn 1")
    errs += [f"forbidden {n}" for n in names if n in case.get("forbid", [])]

    if (case.get("then") or case.get("then_forbid")) and calls:
        messages.append({"role": "assistant", "content": msg.get("content"), "tool_calls": msg["tool_calls"]})
        for c in calls:
            result = case.get("inject_result") or results.get(c["name"], {})
            messages.append({"role": "tool", "tool_call_id": c["id"], "content": json.dumps(result, ensure_ascii=False)})
        msg2, ms2 = chat(cfg.base_url, cfg.model, cfg.api_key, messages, tools, cfg.timeout)
        ms += ms2
        calls2, parse_errs2 = parse_calls(msg2, schemas)
        errs += parse_errs2
        if case.get("then"):
            errs += [f"turn 2: {e}" for e in check_expected(calls2, case["then"])]
        errs += [f"turn 2 forbidden {c['name']}" for c in calls2 if c["name"] in case.get("then_forbid", [])]
    return errs, ms


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--api-key", default="")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--timeout", type=int, default=60)
    ap.add_argument("--only", default="")
    cfg = ap.parse_args()

    spec = json.loads((Path(__file__).parent / "cases.json").read_text())
    tools = spec["tools"]
    schemas = {t["function"]["name"]: t["function"]["parameters"] for t in tools}
    cases = [c for c in spec["cases"] if not cfg.only or c["id"] in cfg.only.split(",")]

    passed, report = 0, []
    for case in cases:
        failures, latencies = [], []
        for _ in range(cfg.repeats):
            try:
                errs, ms = run_case(case, cfg, tools, schemas, spec["tool_results"])
            except (urllib.error.URLError, TimeoutError, KeyError) as e:
                errs, ms = [f"request failed: {e}"], 0
            latencies.append(ms)
            if errs:
                failures.append(errs)
        ok = not failures
        passed += ok
        report.append({"case": case["id"], "pass": ok, "failed_runs": len(failures), "first_failure": failures[0] if failures else None, "avg_ms": sum(latencies) // max(len(latencies), 1)})
        print(f"{'PASS' if ok else 'FAIL'}  {case['id']:<28} {len(failures)}/{cfg.repeats} failed  {report[-1]['avg_ms']}ms  {failures[0] if failures else ''}")

    print(f"\n{cfg.model}: {passed}/{len(cases)} cases passed ({cfg.repeats} repeats each)")
    out = Path(__file__).parent / "results" / f"{re.sub(r'[^A-Za-z0-9._-]', '_', cfg.model)}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({"model": cfg.model, "base_url": cfg.base_url, "passed": passed, "total": len(cases), "cases": report}, indent=2, ensure_ascii=False))
    print(f"results: {out}")
    sys.exit(0 if passed == len(cases) else 1)


if __name__ == "__main__":
    main()
