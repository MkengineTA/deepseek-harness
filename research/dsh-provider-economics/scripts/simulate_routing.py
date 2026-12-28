#!/usr/bin/env python3
"""Historical failover and routing simulation for the DSH workload.

The simulation replays the observed request sequence and the observed
Cloudflare 429 episodes. Alternative-provider availability is not observed:
every strategy result is therefore a scenario, not a prediction. The output
contains only aggregate strategy rows.
"""
from __future__ import annotations

import argparse
import bisect
import collections
import csv
import datetime as dt
import json
from pathlib import Path
from zoneinfo import ZoneInfo

BERLIN = ZoneInfo("Europe/Berlin")
NORMAL_REQUEST_SECONDS = 5.0


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.open() if line.strip()]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--provider-matrix", default="data/provider-matrix.csv")
    parser.add_argument("--out", default="data/routing-strategies.csv")
    parser.add_argument("--sensitivity-out", default="data/routing-sensitivity.csv")
    args = parser.parse_args()
    data_dir = Path(args.data_dir)
    calls = load_jsonl(data_dir / "calls.jsonl")
    attempts = load_jsonl(data_dir / "attempts.jsonl")
    retries = load_jsonl(data_dir / "retries.jsonl")
    compactions = load_jsonl(data_dir / "compactions.jsonl")
    matrix = list(csv.DictReader(open(args.provider_matrix)))
    def provider(name: str, tag: str) -> dict:
        row = next(row for row in matrix if row["provider_name"] == name and row["tag"] == tag)
        return {
            "name": name,
            "tag": tag,
            "input": float(row["prompt_usd_per_m"]),
            "cache": float(row["cache_read_usd_per_m"]),
            "output": float(row["completion_usd_per_m"]),
        }
    cloudflare = provider("Cloudflare", "cloudflare/fp8")
    providers = {
        "Morph": provider("Morph", "morph/fp8"),
        "Pareto": provider("Pareto Inference", "pareto-inference/fp8"),
        "Parasail": provider("Parasail", "parasail/fp8"),
        "DeepInfra": provider("DeepInfra", "deepinfra/fp8"),
        "Relace": provider("Relace", "relace/fp8"),
    }
    # Billed requests.
    rows: list[dict] = []
    for row in calls:
        if row.get("usage"):
            rows.append({"session": row.get("session_label"), "turn": row.get("turn"), "step": row.get("step"), "time": row["time"], "kind": "message", "usage": row["usage"]})
    for row in attempts:
        if row.get("usage"):
            rows.append({"session": row.get("session_label"), "turn": row.get("turn"), "step": row.get("step"), "time": row["time"], "kind": "attempt", "usage": row["usage"]})
    for row in compactions:
        if row.get("usage"):
            rows.append({"session": row.get("session_label"), "turn": None, "step": None, "time": row["time"], "kind": "compaction", "usage": row["usage"]})
    rows.sort(key=lambda item: (item["session"] or "", item["time"]))
    by_session: dict[str, list[dict]] = collections.defaultdict(list)
    for row in rows:
        by_session[row["session"]].append(row)
    def cost(provider_row: dict, usage: dict, cold: bool = False, cache_factor: float = 1.0) -> float:
        input_tokens = usage.get("inputTokens") or 0
        cache_tokens = usage.get("cacheReadTokens") or 0
        output_tokens = usage.get("outputTokens") or 0
        if cold:
            input_tokens += cache_tokens
            cache_tokens = 0
        else:
            input_tokens += cache_tokens * (1 - cache_factor)
            cache_tokens *= cache_factor
        return (
            input_tokens * provider_row["input"]
            + cache_tokens * provider_row["cache"]
            + output_tokens * provider_row["output"]
        ) / 1_000_000
    baseline = sum(cost(cloudflare, row["usage"]) for row in rows)
    # Rate-limit steps.
    step_groups: dict[tuple, dict] = collections.defaultdict(lambda: {"attempts": [], "retries": [], "messages": []})
    for row in attempts:
        step_groups[(row.get("session_label"), row.get("turn"), row.get("step"))]["attempts"].append(row)
    for row in retries:
        step_groups[(row.get("session_label"), row.get("turn"), row.get("step"))]["retries"].append(row)
    for row in calls:
        step_groups[(row.get("session_label"), row.get("turn"), row.get("step"))]["messages"].append(row)
    rate_steps = []
    for key, group in step_groups.items():
        limited = [row for row in group["retries"] if row.get("failure_code") == "RATE_LIMIT"]
        limited_attempts = [row for row in group["attempts"] if row.get("failure_code") == "RATE_LIMIT"]
        if not limited and not limited_attempts:
            continue
        times = [row["time"] for row in limited] + [row["time"] for row in limited_attempts]
        first, last = min(times), max(times)
        messages = [row for row in group["messages"] if row["time"] >= first]
        success = min((row["time"] for row in messages), default=None)
        stall = ((success - first) / 1000) if success else ((last - first) / 1000)
        usage = messages[0]["usage"] if messages else None
        rate_steps.append({
            "session": key[0], "turn": key[1], "step": key[2], "first": first,
            "stall_s": stall, "usage": usage, "failed": success is None,
        })
    # Fill missing usage for the nine failed steps from the previous successful message in the same session.
    for step in rate_steps:
        if step["usage"] is None:
            previous = [row for row in by_session.get(step["session"], []) if row["kind"] == "message" and row["time"] < step["first"]]
            step["usage"] = previous[-1]["usage"] if previous else {"inputTokens": 0, "outputTokens": 0, "cacheReadTokens": 0}
    total_stall = sum(step["stall_s"] for step in rate_steps)
    avoided_stall_total = sum(max(0.0, step["stall_s"] - NORMAL_REQUEST_SECONDS) for step in rate_steps)
    def row(strategy: str, provider_name: str, total_cost: float, switches: int, avoided: float, fallback_sessions: int, fallback_requests: int, notes: str) -> dict:
        return {
            "strategy": strategy,
            "provider": provider_name,
            "total_cost_usd": round(total_cost, 4),
            "delta_vs_cloudflare_usd": round(total_cost - baseline, 4),
            "provider_switches": switches,
            "avoided_stall_s": round(avoided, 1),
            "fallback_sessions": fallback_sessions,
            "fallback_requests": fallback_requests,
            "notes": notes,
        }
    output = [
        row("cloudflare_only", "Cloudflare", baseline, 0, 0.0, 0, 0,
            "Observed reference; no fallback."),
    ]
    # Per-request fallback.
    for name, provider_row in providers.items():
        total = baseline
        fallback_requests = 0
        for step in rate_steps:
            if step["usage"] is None:
                continue
            message = next((item for item in by_session.get(step["session"], []) if item["kind"] == "message" and item["turn"] == step["turn"] and item["step"] == step["step"] and item["time"] >= step["first"]), None)
            if message is None:
                continue
            total += cost(provider_row, message["usage"], cold=True) - cost(cloudflare, message["usage"])
            fallback_requests += 1
        fallback_session_count = len({step["session"] for step in rate_steps if step["usage"] is not None})
        output.append(row("per_request_fallback", name, total, fallback_requests * 2, avoided_stall_total, fallback_session_count, fallback_requests,
                          "Each 429 step uses the fallback with a cold cache; the next request returns to Cloudflare."))
    # Session-persistent failover.
    def session_persistent(provider_row: dict, cache_factor: float = 1.0) -> tuple[float, int, int, int, float]:
        total = baseline
        switches = 0
        fallback_sessions = 0
        fallback_requests = 0
        avoided = 0.0
        bys: dict[str, list[dict]] = collections.defaultdict(list)
        for step in rate_steps:
            bys[step["session"]].append(step)
        for session, steps in bys.items():
            steps.sort(key=lambda item: item["first"])
            switch_time = steps[0]["first"]
            switches += 1
            fallback_sessions += 1
            session_rows = sorted(
                [item for item in by_session.get(session, []) if item["time"] >= switch_time],
                key=lambda item: item["time"],
            )
            first = True
            for item in session_rows:
                total += cost(provider_row, item["usage"], cold=first, cache_factor=cache_factor) - cost(cloudflare, item["usage"])
                first = False
                fallback_requests += 1
            avoided += sum(max(0.0, step["stall_s"] - NORMAL_REQUEST_SECONDS) for step in steps)
        return total, switches, fallback_sessions, fallback_requests, avoided
    for name, provider_row in providers.items():
        total, switches, fallback_sessions, fallback_requests, avoided = session_persistent(provider_row)
        output.append(row("session_persistent_failover", name, total, switches, avoided, fallback_sessions, fallback_requests,
                          "First 429 in a session switches that session to the fallback; subsequent requests stay there."))
    # All-sessions provider (economic lower bound).
    def all_sessions(provider_row: dict) -> float:
        total = 0.0
        for session, session_rows in by_session.items():
            first = True
            for item in sorted(session_rows, key=lambda row: row["time"]):
                total += cost(provider_row, item["usage"], cold=first)
                first = False
        return total
    for name, provider_row in providers.items():
        total = all_sessions(provider_row)
        output.append(row("all_sessions_provider", name, total, 0, avoided_stall_total, len(by_session), len(rows),
                          "Lower-bound scenario; assumes the provider is available for every request."))
    # Automatic allowlist bounds.
    pareto_total = all_sessions(providers["Pareto"])
    morph_session_total, morph_switches, morph_sessions, morph_requests, morph_avoided = session_persistent(providers["Morph"])
    output.append(row("automatic_allowlist_lower_bound", "Pareto", pareto_total, 0, avoided_stall_total, len(by_session), len(rows),
                      "All sessions on the cheapest qualified provider; optimistic bound."))
    output.append(row("automatic_allowlist_upper_bound", "Morph", morph_session_total, morph_switches, morph_avoided, morph_sessions, morph_requests,
                      "Cloudflare first with session-persistent fallback; conservative bound."))
    # Concurrency spillover.
    request_times = {session: sorted(item["time"] for item in session_rows) for session, session_rows in by_session.items()}
    def active_at(timestamp: int) -> int:
        count = 0
        for values in request_times.values():
            index = bisect.bisect_left(values, timestamp - 5 * 60 * 1000)
            if index < len(values) and values[index] <= timestamp:
                count += 1
        return count
    for threshold in (2, 3, 4, 5):
        total = 0.0
        fallback_sessions = 0
        fallback_requests = 0
        avoided = 0.0
        for session, session_rows in by_session.items():
            start = min(item["time"] for item in session_rows)
            if active_at(start) >= threshold:
                fallback_sessions += 1
                fallback_requests += len(session_rows)
                first = True
                for item in sorted(session_rows, key=lambda row: row["time"]):
                    total += cost(providers["Morph"], item["usage"], cold=first)
                    first = False
                avoided += sum(max(0.0, step["stall_s"] - NORMAL_REQUEST_SECONDS) for step in rate_steps if step["session"] == session)
            else:
                total += sum(cost(cloudflare, item["usage"]) for item in session_rows)
        output.append(row(f"concurrency_spillover_ge_{threshold}", "Morph", total, 0, avoided, fallback_sessions, fallback_requests,
                          "Sessions starting while at least N sessions were active in the previous 5 minutes use the fallback."))
    # Time-of-day spillover.
    for start_hour, end_hour in ((17, 19), (18, 19), (17, 23), (15, 23), (22, 24)):
        total = 0.0
        fallback_sessions = 0
        fallback_requests = 0
        avoided = 0.0
        for session, session_rows in by_session.items():
            start = min(item["time"] for item in session_rows)
            hour = dt.datetime.fromtimestamp(start / 1000, BERLIN).hour
            inside = (start_hour <= hour < end_hour) if start_hour < end_hour else (hour >= start_hour or hour < end_hour)
            if inside:
                fallback_sessions += 1
                fallback_requests += len(session_rows)
                first = True
                for item in sorted(session_rows, key=lambda row: row["time"]):
                    total += cost(providers["Morph"], item["usage"], cold=first)
                    first = False
                avoided += sum(max(0.0, step["stall_s"] - NORMAL_REQUEST_SECONDS) for step in rate_steps if step["session"] == session)
            else:
                total += sum(cost(cloudflare, item["usage"]) for item in session_rows)
        output.append(row(f"time_spillover_{start_hour:02d}_{end_hour:02d}", "Morph", total, 0, avoided, fallback_sessions, fallback_requests,
                          "Sessions starting in the Berlin-time window use the fallback for their whole lifetime."))
    with open(args.out, "w", newline="") as handle:
        writer = csv.DictWriter(handle, lineterminator="\n", fieldnames=list(output[0].keys()))
        writer.writeheader()
        writer.writerows(output)
    # Sensitivity: fallback cache efficiency and fallback success probability.
    sensitivity = []
    for name in ("Morph", "Pareto"):
        for factor in (1.0, 0.95, 0.9, 0.85):
            total, switches, fallback_sessions, fallback_requests, avoided = session_persistent(providers[name], cache_factor=factor)
            sensitivity.append({
                "strategy": "session_persistent_failover",
                "provider": name,
                "parameter": "cache_factor",
                "value": factor,
                "total_cost_usd": round(total, 4),
                "delta_vs_cloudflare_usd": round(total - baseline, 4),
                "avoided_stall_s": round(avoided, 1),
            })
    for name in ("Morph", "Pareto"):
        for probability in (1.0, 0.99, 0.95):
            total, switches, fallback_sessions, fallback_requests, avoided = session_persistent(providers[name])
            sensitivity.append({
                "strategy": "session_persistent_failover",
                "provider": name,
                "parameter": "fallback_success_probability",
                "value": probability,
                "total_cost_usd": round(baseline + probability * (total - baseline), 4),
                "delta_vs_cloudflare_usd": round(probability * (total - baseline), 4),
                "avoided_stall_s": round(probability * avoided, 1),
            })
    with open(args.sensitivity_out, "w", newline="") as handle:
        writer = csv.DictWriter(handle, lineterminator="\n", fieldnames=list(sensitivity[0].keys()))
        writer.writeheader()
        writer.writerows(sensitivity)
    print(f"wrote routing strategies to {args.out}")


if __name__ == "__main__":
    main()
