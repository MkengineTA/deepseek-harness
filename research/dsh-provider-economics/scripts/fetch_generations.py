#!/usr/bin/env python3
"""Fetch OpenRouter generation metadata for stored response ids.

This is a read-only metadata lookup. It never performs inference and never
sends prompt or completion content. The output contains provider pricing,
token counts, cache discounts and latency fields and is private analysis
material: keep it out of the repository.

The API key is read from ``OPENROUTER_API_KEY`` or the local DSH credential
store (``~/.dsh/.credentials.yaml``) and is never printed or written.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

FIELDS = (
    "id", "created_at", "model", "provider_name", "usage", "total_cost",
    "tokens_prompt", "tokens_completion", "native_tokens_prompt",
    "native_tokens_completion", "native_tokens_completion_images",
    "native_tokens_reasoning", "native_tokens_cached", "cache_discount",
    "latency", "generation_time", "finish_reason", "native_finish_reason",
    "streamed", "cancelled", "is_byok", "service_tier", "data_region",
    "upstream_inference_cost", "upstream_inference_prompt_cost",
    "upstream_inference_completions_cost", "upstream_inference_request_cost",
    "provider_responses", "model_permaslug",
)


def _load_key() -> str:
    key = os.environ.get("OPENROUTER_API_KEY")
    if key:
        return key
    path = os.path.expanduser("~/.dsh/.credentials.yaml")
    if os.path.exists(path):
        try:
            import yaml  # type: ignore
            data = yaml.safe_load(open(path))
            refs = data.get("refs") or {}
            for name in ("OPENROUTER_CLOUDFLARE_API_KEY", "OPENROUTER_API_KEY"):
                if refs.get(name):
                    return refs[name]
        except Exception:
            # Fall back to the flat credential-ref layout used by DSH.
            import re
            text = open(path).read()
            match = re.search(
                r"^\s*OPENROUTER_(?:CLOUDFLARE_)?API_KEY:\s*(\S+)\s*$",
                text,
                re.MULTILINE,
            )
            if match:
                return match.group(1)
    raise SystemExit("no OpenRouter key found in environment or DSH credentials")


def _fetch(rid: str, key: str, attempts: int = 4) -> dict:
    url = "https://openrouter.ai/api/v1/generation?id=" + rid
    for attempt in range(attempts):
        request = urllib.request.Request(
            url,
            headers={
                "Authorization": "Bearer " + key,
                "User-Agent": "dsh-provider-economics/1.0",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                data = json.loads(response.read().decode())["data"]
                record = {key: data.get(key) for key in FIELDS}
                # Provider response summaries can contain endpoint ids but no prompt content.
                responses = []
                for item in data.get("provider_responses") or []:
                    if isinstance(item, dict):
                        responses.append({
                            "provider_name": item.get("provider_name"),
                            "endpoint_id": item.get("endpoint_id"),
                            "status": item.get("status"),
                            "latency": item.get("latency"),
                            "model_permaslug": item.get("model_permaslug"),
                        })
                record["provider_responses"] = responses
                return record
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return {"error": "404"}
            if exc.code in (429, 500, 502, 503, 504):
                time.sleep(min(30, 2 ** attempt + 0.25))
                continue
            return {"error": f"HTTP {exc.code}"}
        except Exception:
            time.sleep(min(10, 1 + attempt))
    return {"error": "retries-exhausted"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calls", required=True, help="calls.jsonl containing response_id")
    parser.add_argument("--out", required=True, help="private output jsonl")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--delay", type=float, default=0.05, help="seconds to sleep before each request")
    args = parser.parse_args()
    calls = [json.loads(line) for line in open(args.calls)]
    work = []
    seen: set[str] = set()
    for call in calls:
        rid = call.get("response_id")
        if isinstance(rid, str) and rid.startswith("gen-") and rid not in seen:
            seen.add(rid)
            work.append((rid, call.get("session_label")))
    if args.limit:
        work = work[: args.limit]
    if os.path.exists(args.out):
        done = set()
        for line in open(args.out):
            try:
                record = json.loads(line)
                if record.get("response_id"):
                    done.add(record["response_id"])
            except Exception:
                pass
        work = [item for item in work if item[0] not in done]
    print(f"unique generation ids: {len(seen)}, todo: {len(work)}", file=sys.stderr)
    key = _load_key()
    lock = threading.Lock()
    out = open(args.out, "a")
    done_count = 0
    started = time.time()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {
            pool.submit(_fetch, rid, key): (rid, label)
            for rid, label in work
        }
        for future in as_completed(futures):
            rid, label = futures[future]
            record = future.result()
            record["response_id"] = rid
            record["session_label"] = label
            with lock:
                out.write(json.dumps(record, ensure_ascii=False) + "\n")
                out.flush()
                done_count += 1
                if done_count % 500 == 0:
                    elapsed = time.time() - started
                    print(f"{done_count}/{len(work)} elapsed {elapsed:.0f}s", file=sys.stderr)
            if args.delay:
                time.sleep(args.delay)
    out.close()
    print(f"done: {done_count}", file=sys.stderr)


if __name__ == "__main__":
    main()
