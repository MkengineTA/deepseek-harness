#!/usr/bin/env python3
"""Build the aggregate historical DSH workload profile.

Reads the metadata-only extraction produced by ``extract_sessions.py`` and,
when available, the private OpenRouter generation metadata produced by
``fetch_generations.py``. It writes only aggregate CSV/JSON and SVG files.
"""
from __future__ import annotations

import argparse
import bisect
import collections
import csv
import datetime as dt
import json
import math
from pathlib import Path
from zoneinfo import ZoneInfo

from svg_charts import bar_chart, line_chart

BERLIN = ZoneInfo("Europe/Berlin")
TOKEN_KEYS = ("inputTokens", "outputTokens", "cacheReadTokens", "cacheWriteTokens", "reasoningTokens")


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.open() if line.strip()]


def quantile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = (len(ordered) - 1) * p
    low, high = math.floor(index), math.ceil(index)
    if low == high:
        return ordered[int(index)]
    return ordered[low] * (high - index) + ordered[high] * (index - low)


def quantiles(values: list[float]) -> dict[str, float | None]:
    return {str(p): quantile(values, p) for p in (0, 0.5, 0.9, 0.95, 0.99, 1.0)}


def token_totals(rows: list[dict]) -> dict[str, int]:
    totals = collections.Counter()
    for row in rows:
        usage = row.get("usage") or {}
        for key in TOKEN_KEYS:
            totals[key] += usage.get(key) or 0
    return dict(totals)


def _rates(generation: dict) -> tuple[float | None, float | None, float | None]:
    prompt = generation.get("native_tokens_prompt") or 0
    completion = generation.get("native_tokens_completion") or 0
    cached = generation.get("native_tokens_cached") or 0
    prompt_cost = generation.get("upstream_inference_prompt_cost") or 0
    completion_cost = generation.get("upstream_inference_completions_cost") or 0
    discount = generation.get("cache_discount") or 0
    input_rate = (prompt_cost + discount) / prompt * 1_000_000 if prompt else None
    output_rate = completion_cost / completion * 1_000_000 if completion else None
    cache_rate = input_rate - discount / cached * 1_000_000 if cached and input_rate is not None else None
    return input_rate, cache_rate, output_rate


def derive_price_periods(generations: list[dict]) -> list[dict]:
    """Infer provider price periods from the successful-call metadata.

    A period ends when the input or output rate changes, or when a call with
    cached tokens establishes a different cache-read rate. Calls without cached
    tokens do not carry a cache rate and stay in the current period.
    """
    points: list[tuple[str, float, float, float | None, dict]] = []
    for generation in generations:
        created = generation.get("created_at")
        input_rate, cache_rate, output_rate = _rates(generation)
        if created and input_rate is not None and output_rate is not None:
            points.append((created, round(input_rate, 6), round(output_rate, 6), cache_rate, generation))
    points.sort(key=lambda item: item[0])
    periods: list[dict] = []
    for created, input_rate, output_rate, cache_rate, generation in points:
        current = periods[-1] if periods else None
        new_period = current is None
        if current is not None:
            if current["input"] != input_rate or current["output"] != output_rate:
                new_period = True
            elif cache_rate is not None:
                if current["cache"] is None:
                    current["cache"] = round(cache_rate, 6)
                elif abs(current["cache"] - cache_rate) > 1e-6:
                    new_period = True
        if new_period:
            periods.append({
                "input": input_rate,
                "output": output_rate,
                "cache": round(cache_rate, 6) if cache_rate is not None else None,
                "first": created,
                "last": created,
                "calls": 1,
                "cost": generation.get("usage") or 0,
            })
        else:
            current["last"] = created
            current["calls"] += 1
            current["cost"] += generation.get("usage") or 0
    result = []
    for index, period in enumerate(periods, 1):
        result.append({
            "period": f"P{index}",
            "first_call_utc": period["first"],
            "last_call_utc": period["last"],
            "input_usd_per_m": period["input"],
            "cache_read_usd_per_m": period["cache"] or 0.0,
            "output_usd_per_m": period["output"],
            "calls": period["calls"],
            "actual_cost_usd": round(period["cost"], 6),
        })
    return result

def price_at(periods: list[dict], timestamp_ms: int) -> tuple[float, float, float]:
    iso = dt.datetime.fromtimestamp(timestamp_ms / 1000, dt.timezone.utc).isoformat()
    chosen = periods[0]
    for period in periods:
        if period["first_call_utc"] <= iso:
            chosen = period
    return (
        chosen["input_usd_per_m"],
        chosen["cache_read_usd_per_m"],
        chosen["output_usd_per_m"],
    )


def usage_cost(usage: dict | None, rates: tuple[float, float, float]) -> float:
    if not usage:
        return 0.0
    input_rate, cache_rate, output_rate = rates
    return (
        (usage.get("inputTokens") or 0) * input_rate
        + (usage.get("cacheReadTokens") or 0) * cache_rate
        + (usage.get("outputTokens") or 0) * output_rate
    ) / 1_000_000


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--generations")
    parser.add_argument("--provider-matrix")
    parser.add_argument("--ledger")
    parser.add_argument("--key-usage", type=float)
    parser.add_argument("--out", default="data")
    args = parser.parse_args()
    data_dir = Path(args.data_dir)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    sessions = load_jsonl(data_dir / "sessions.jsonl")
    calls = load_jsonl(data_dir / "calls.jsonl")
    attempts = load_jsonl(data_dir / "attempts.jsonl")
    retries = load_jsonl(data_dir / "retries.jsonl")
    compactions = load_jsonl(data_dir / "compactions.jsonl")
    turn_ends = load_jsonl(data_dir / "turn_ends.jsonl")
    generations = load_jsonl(Path(args.generations)) if args.generations else []
    generation_by_id = {item["id"]: item for item in generations if item.get("id")}
    periods = derive_price_periods(generations) if generations else []
    # Aggregate billed rows.
    billed: list[dict] = []
    for row in calls:
        if row.get("usage"):
            billed.append({"kind": "message", "session": row.get("session_label"), "time": row["time"], "usage": row["usage"], "response_id": row.get("response_id")})
    for row in attempts:
        if row.get("usage"):
            billed.append({"kind": "attempt", "session": row.get("session_label"), "time": row["time"], "usage": row["usage"]})
    for row in compactions:
        if row.get("usage"):
            billed.append({"kind": "compaction", "session": row.get("session_label"), "time": row["time"], "usage": row["usage"]})
    billed.sort(key=lambda item: (item["session"] or "", item["time"]))
    totals = token_totals(billed)
    message_rows = [row for row in billed if row["kind"] == "message"]
    message_totals = token_totals(message_rows)
    # Actual cost: successful calls from generation metadata, attempts/compaction from the observed price periods.
    message_cost = 0.0
    for row in message_rows:
        generation = generation_by_id.get(row.get("response_id"))
        if generation and generation.get("usage") is not None:
            message_cost += generation.get("usage") or 0
        else:
            message_cost += usage_cost(row["usage"], price_at(periods, row["time"]))
    attempt_cost = sum(usage_cost(row["usage"], price_at(periods, row["time"])) for row in billed if row["kind"] == "attempt")
    compaction_cost = sum(usage_cost(row["usage"], price_at(periods, row["time"])) for row in billed if row["kind"] == "compaction")
    actual_cost = message_cost + attempt_cost + compaction_cost
    # Reasoning: true value from generation metadata for successful calls, local value elsewhere.
    true_reasoning = 0
    for row in message_rows:
        generation = generation_by_id.get(row.get("response_id"))
        if generation and generation.get("native_tokens_reasoning") is not None:
            true_reasoning += generation.get("native_tokens_reasoning") or 0
        else:
            true_reasoning += row["usage"].get("reasoningTokens") or 0
    true_reasoning += sum((row["usage"].get("reasoningTokens") or 0) for row in billed if row["kind"] != "message")
    local_reasoning = sum((row["usage"].get("reasoningTokens") or 0) for row in billed)
    # Cache metrics.
    prompt_tokens = totals.get("inputTokens", 0) + totals.get("cacheReadTokens", 0) + totals.get("cacheWriteTokens", 0)
    message_prompt = message_totals.get("inputTokens", 0) + message_totals.get("cacheReadTokens", 0) + message_totals.get("cacheWriteTokens", 0)
    token_cache_hit = totals.get("cacheReadTokens", 0) / prompt_tokens if prompt_tokens else None
    message_cache_hit = message_totals.get("cacheReadTokens", 0) / message_prompt if message_prompt else None
    request_cache_hit = sum(1 for row in billed if (row["usage"].get("cacheReadTokens") or 0) > 0) / len(billed) if billed else None
    # Cloudflare current prices: read from the matrix when supplied.
    cf_prices = (0.15, 0.0038, 0.12)
    if args.provider_matrix:
        matrix_rows = list(csv.DictReader(open(args.provider_matrix)))
        cloudflare_row = next((row for row in matrix_rows if row["provider_name"] == "Cloudflare"), None)
        if cloudflare_row:
            cf_prices = (
                float(cloudflare_row["prompt_usd_per_m"]),
                float(cloudflare_row["cache_read_usd_per_m"]),
                float(cloudflare_row["completion_usd_per_m"]),
            )
    # Session-level cache rates and costs.
    by_session: dict[str, list[dict]] = collections.defaultdict(list)
    for row in billed:
        by_session[row["session"]].append(row)
    session_rates = []
    session_costs = []
    for label, rows in by_session.items():
        tokens = token_totals(rows)
        prompt = tokens.get("inputTokens", 0) + tokens.get("cacheReadTokens", 0)
        session_rates.append(tokens.get("cacheReadTokens", 0) / prompt if prompt else 0)
        current = (
            tokens.get("inputTokens", 0) * cf_prices[0]
            + tokens.get("cacheReadTokens", 0) * cf_prices[1]
            + tokens.get("outputTokens", 0) * cf_prices[2]
        ) / 1_000_000
        session_costs.append((current, label, len(rows)))
    session_costs.sort(reverse=True)
    # Cache read tokens retained under candidate TTLs, and unique-prefix estimate for cache writes.
    cache_by_ttl: dict[str, int] = {}
    for name, ttl_s in (("60m", 3600), ("15m", 900), ("5m", 300)):
        cached = 0
        for rows in by_session.values():
            previous = None
            for row in sorted(rows, key=lambda item: item["time"]):
                gap = (row["time"] - previous) / 1000 if previous is not None else None
                previous = row["time"]
                if gap is None or gap <= ttl_s:
                    cached += row["usage"].get("cacheReadTokens") or 0
        cache_by_ttl[name] = cached
    max_prompt_tokens_sum = 0
    for rows in by_session.values():
        maximum = 0
        for row in rows:
            usage = row["usage"]
            maximum = max(
                maximum,
                (usage.get("inputTokens") or 0)
                + (usage.get("cacheReadTokens") or 0)
                + (usage.get("cacheWriteTokens") or 0),
            )
        max_prompt_tokens_sum += maximum
    # Gap bins: successful messages only; failed attempts have no cache read and would distort the curve.
    gap_bins = [(0, 60), (60, 300), (300, 900), (900, 1800), (1800, 3600), (3600, 7200), (7200, 14400), (14400, 86400), (86400, 10**12)]
    gap_stats = collections.defaultdict(lambda: {"requests": 0, "prompt": 0, "cache": 0})
    message_by_session: dict[str, list[dict]] = collections.defaultdict(list)
    for row in message_rows:
        message_by_session[row["session"]].append(row)
    for label, rows in message_by_session.items():
        previous = None
        for row in sorted(rows, key=lambda item: item["time"]):
            gap = (row["time"] - previous) / 1000 if previous is not None else None
            previous = row["time"]
            if gap is None:
                bucket = "first"
            else:
                bucket = ">86400"
                for low, high in gap_bins:
                    if low <= gap < high:
                        bucket = f"{low}-{high}"
                        break
            usage = row["usage"]
            prompt = (usage.get("inputTokens") or 0) + (usage.get("cacheReadTokens") or 0)
            gap_stats[bucket]["requests"] += 1
            gap_stats[bucket]["prompt"] += prompt
            gap_stats[bucket]["cache"] += usage.get("cacheReadTokens") or 0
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
        first = min(times)
        last = max(times)
        messages = [row for row in group["messages"] if row["time"] >= first]
        success = min((row["time"] for row in messages), default=None)
        stall = ((success - first) / 1000) if success else ((last - first) / 1000)
        rate_steps.append({
            "session": key[0],
            "turn": key[1],
            "step": key[2],
            "first": first,
            "last": last,
            "stall_s": stall,
            "retry_count": len(limited),
            "failed": success is None,
        })
    episodes: dict[tuple[str, int], dict] = collections.defaultdict(lambda: {"retry_events": 0, "steps": set(), "sessions": set(), "delay_ms": 0.0, "stall_s": 0.0, "failed_steps": 0, "first": None, "last": None})
    for row in retries:
        if row.get("failure_code") != "RATE_LIMIT":
            continue
        when = dt.datetime.fromtimestamp(row["time"] / 1000, BERLIN)
        key = (when.date().isoformat(), when.hour)
        item = episodes[key]
        item["retry_events"] += 1
        item["steps"].add((row.get("session_label"), row.get("turn"), row.get("step")))
        item["sessions"].add(row.get("session_label"))
        item["delay_ms"] += row.get("delay_ms") or 0
        item["first"] = row["time"] if item["first"] is None else min(item["first"], row["time"])
        item["last"] = row["time"] if item["last"] is None else max(item["last"], row["time"])
    for step in rate_steps:
        when = dt.datetime.fromtimestamp(step["first"] / 1000, BERLIN)
        key = (when.date().isoformat(), when.hour)
        item = episodes[key]
        item["stall_s"] += step["stall_s"]
        if step["failed"]:
            item["failed_steps"] += 1
    # Error taxonomy.
    taxonomy: dict[tuple, dict] = collections.defaultdict(lambda: {"attempts": 0, "retries": 0, "turn_ends": 0})
    for row in attempts:
        key = (row.get("failure_code"), row.get("http_status"), row.get("error_limit_source"))
        taxonomy[key]["attempts"] += 1
    for row in retries:
        key = (row.get("failure_code"), row.get("http_status"), row.get("error_limit_source"))
        taxonomy[key]["retries"] += 1
    for row in turn_ends:
        key = (row.get("kind"), row.get("http_status"), row.get("error_limit_source"))
        taxonomy[key]["turn_ends"] += 1
    # Performance from generation metadata.
    latency = [item.get("latency") for item in generations if item.get("latency") is not None]
    generation_time = [item.get("generation_time") for item in generations if item.get("generation_time") is not None]
    output_tokens = [item.get("native_tokens_completion") or 0 for item in generations]
    prompt_tokens_gen = [item.get("native_tokens_prompt") or 0 for item in generations]
    throughput = [
        (item.get("native_tokens_completion") or 0) / (item.get("generation_time") / 1000)
        for item in generations
        if item.get("generation_time") and item.get("native_tokens_completion")
    ]
    # Local stream timing validation.
    local_ttft = []
    local_total = []
    for row in calls:
        if row.get("first_chunk_time") and row.get("gen_ts"):
            local_ttft.append(row["first_chunk_time"] - row["gen_ts"])
        if row.get("last_chunk_time") and row.get("gen_ts"):
            local_total.append(row["last_chunk_time"] - row["gen_ts"])
    # Performance by hour.
    hour_values: dict[int, dict[str, list[float]]] = collections.defaultdict(lambda: {"latency": [], "generation": [], "output": []})
    for item in generations:
        created = item.get("created_at")
        if not created:
            continue
        when = dt.datetime.fromisoformat(created.replace("Z", "+00:00")).astimezone(BERLIN)
        hour_values[when.hour]["latency"].append(item.get("latency") or 0)
        hour_values[when.hour]["generation"].append(item.get("generation_time") or 0)
        hour_values[when.hour]["output"].append(item.get("native_tokens_completion") or 0)
    # Concurrency.
    request_times: dict[str, list[int]] = collections.defaultdict(list)
    for row in billed:
        request_times[row["session"]].append(row["time"])
    for values in request_times.values():
        values.sort()
    def active_at(timestamp: int) -> int:
        count = 0
        for values in request_times.values():
            index = bisect.bisect_left(values, timestamp - 5 * 60 * 1000)
            if index < len(values) and values[index] <= timestamp:
                count += 1
        return count
    sample_times = sorted({row["time"] for row in billed})[::10]
    active_distribution = collections.Counter(active_at(timestamp) for timestamp in sample_times)
    intervals = []
    for row in calls + attempts:
        if row.get("step_start_time") and row.get("time"):
            intervals.append((row["step_start_time"], row["time"]))
    events = []
    for start, end in intervals:
        events.append((start, 1))
        events.append((end, -1))
    events.sort(key=lambda item: (item[0], -item[1]))
    concurrent = maximum = 0
    for _, delta in events:
        concurrent += delta
        maximum = max(maximum, concurrent)
    # Cost concentration.
    total_current = sum(cost for cost, _, _ in session_costs)
    concentration = []
    for fraction in (0.05, 0.1, 0.2, 0.5):
        count = max(1, int(len(session_costs) * fraction))
        concentration.append({
            "top_fraction": fraction,
            "top_sessions": count,
            "cost_share": sum(cost for cost, _, _ in session_costs[:count]) / total_current if total_current else None,
        })
    # Role and class metrics.
    role_metrics: dict[str, dict] = collections.defaultdict(lambda: collections.Counter())
    class_metrics: dict[str, dict] = collections.defaultdict(lambda: collections.Counter())
    session_by_label = {item.get("session_label"): item for item in sessions}
    actual_by_session: dict[str, float] = collections.Counter()
    for row in message_rows:
        generation = generation_by_id.get(row.get("response_id"))
        if generation and generation.get("usage") is not None:
            actual_by_session[row["session"]] += generation.get("usage") or 0
        else:
            actual_by_session[row["session"]] += usage_cost(row["usage"], price_at(periods, row["time"]))
    for row in billed:
        if row["kind"] != "message":
            actual_by_session[row["session"]] += usage_cost(row["usage"], price_at(periods, row["time"]))
    for label, rows in by_session.items():
        tokens = token_totals(rows)
        session = session_by_label.get(label, {})
        role = session.get("role") or "solo"
        klass = session.get("workload_class_hint") or "other"
        for bucket, key in ((role_metrics, role), (class_metrics, klass)):
            item = bucket[key]
            item["sessions"] += 1
            item["calls"] += len(rows)
            item["input_tokens"] += tokens.get("inputTokens", 0)
            item["cache_read_tokens"] += tokens.get("cacheReadTokens", 0)
            item["output_tokens"] += tokens.get("outputTokens", 0)
            prompt = tokens.get("inputTokens", 0) + tokens.get("cacheReadTokens", 0)
            item["prompt_tokens"] += prompt
            item["current_cost_usd"] += sum(
                (
                    row["usage"].get("inputTokens", 0) * cf_prices[0]
                    + row["usage"].get("cacheReadTokens", 0) * cf_prices[1]
                    + row["usage"].get("outputTokens", 0) * cf_prices[2]
                ) / 1_000_000
                for row in rows
            )
            item["actual_cost_usd"] += actual_by_session.get(label, 0.0)
    # Provider matrix current Cloudflare price.
    current_cloudflare = (
        totals.get("inputTokens", 0) * cf_prices[0]
        + totals.get("cacheReadTokens", 0) * cf_prices[1]
        + totals.get("outputTokens", 0) * cf_prices[2]
    ) / 1_000_000
    ledger_total = None
    if args.ledger:
        ledger = json.load(open(args.ledger))
        ledger_total = sum(day.get("cost", 0) for day in (ledger.get("days") or {}).values())
    summary = {
        "data_cutoff_utc": dt.datetime.fromtimestamp(
            max(
                [row["time"] for row in billed]
                + [dt.datetime.fromisoformat(item["created_at"].replace("Z", "+00:00")).timestamp() * 1000 for item in generations if item.get("created_at")]
            ) / 1000,
            dt.timezone.utc,
        ).isoformat(),
        "sessions": len(sessions),
        "sessions_with_billed_usage": len(by_session),
        "successful_calls": len(calls),
        "failed_attempts": len(attempts),
        "compactions": len(compactions),
        "retry_events": len(retries),
        "generation_records": len(generations),
        "tokens": totals,
        "message_tokens": message_totals,
        "cache_by_ttl": cache_by_ttl,
        "max_prompt_tokens_sum": max_prompt_tokens_sum,
        "reasoning_tokens_true": true_reasoning,
        "reasoning_tokens_local_reported": local_reasoning,
        "reasoning_share_of_output_true": true_reasoning / totals.get("outputTokens", 1) if totals.get("outputTokens") else None,
        "reasoning_share_of_output_local": local_reasoning / totals.get("outputTokens", 1) if totals.get("outputTokens") else None,
        "cache": {
            "token_weighted_all_billed": token_cache_hit,
            "token_weighted_successful_messages": message_cache_hit,
            "request_share_with_cache_read": request_cache_hit,
            "session_rate_quantiles": quantiles(session_rates),
        },
        "cost": {
            "actual_message_usd": message_cost,
            "actual_failed_attempt_usd": attempt_cost,
            "actual_compaction_usd": compaction_cost,
            "actual_total_usd": actual_cost,
            "ledger_total_usd": ledger_total,
            "key_usage_usd": args.key_usage,
            "current_cloudflare_price_usd": current_cloudflare,
        },
        "performance": {
            "latency_ms": quantiles(latency),
            "generation_time_ms": quantiles(generation_time),
            "output_tokens": quantiles(output_tokens),
            "prompt_tokens": quantiles(prompt_tokens_gen),
            "throughput_tokens_per_s": quantiles(throughput),
            "local_ttft_ms": quantiles(local_ttft),
            "local_total_ms": quantiles(local_total),
        },
        "concurrency": {
            "max_active_sessions_5min": max(active_distribution) if active_distribution else 0,
            "active_session_distribution": dict(sorted(active_distribution.items())),
            "max_concurrent_requests": maximum,
        },
        "cost_concentration": concentration,
        "rate_limits": {
            "retry_events": sum(1 for row in retries if row.get("failure_code") == "RATE_LIMIT"),
            "steps": len(rate_steps),
            "sessions_affected": len({step["session"] for step in rate_steps}),
            "failed_steps": sum(1 for step in rate_steps if step["failed"]),
            "total_stall_s": sum(step["stall_s"] for step in rate_steps),
        },
        "price_history": periods,
    }
    # Write JSON.
    (out / "workload-summary.json").write_text(json.dumps(summary, indent=1))
    # CSV writers.
    def write_csv(name: str, rows: list[dict], fieldnames: list[str] | None = None) -> None:
        if not rows:
            return
        with (out / name).open("w", newline="") as handle:
            writer = csv.DictWriter(handle, lineterminator="\n", fieldnames=fieldnames or list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
    write_csv("price-history.csv", periods)
    write_csv("rate-limit-episodes.csv", [
        {
            "date_berlin": key[0],
            "hour_berlin": key[1],
            "retry_events": item["retry_events"],
            "unique_steps": len(item["steps"]),
            "sessions_affected": len(item["sessions"]),
            "retry_delay_s": round(item["delay_ms"] / 1000, 3),
            "stall_s": round(item["stall_s"], 3),
            "failed_steps": item["failed_steps"],
            "first_utc": dt.datetime.fromtimestamp(item["first"] / 1000, dt.timezone.utc).isoformat() if item["first"] else None,
            "last_utc": dt.datetime.fromtimestamp(item["last"] / 1000, dt.timezone.utc).isoformat() if item["last"] else None,
        }
        for key, item in sorted(episodes.items())
    ])
    write_csv("error-taxonomy.csv", [
        {
            "failure_code": key[0],
            "http_status": key[1],
            "limit_source": key[2],
            "attempts": item["attempts"],
            "retries": item["retries"],
            "turn_ends": item["turn_ends"],
        }
        for key, item in sorted(taxonomy.items(), key=lambda pair: str(pair[0]))
    ])
    write_csv("cache-gap-bins.csv", [
        {
            "gap_s": key,
            "requests": value["requests"],
            "prompt_tokens": value["prompt"],
            "cache_read_tokens": value["cache"],
            "cache_hit_rate": value["cache"] / value["prompt"] if value["prompt"] else None,
        }
        for key, value in gap_stats.items()
    ])
    write_csv("performance-by-hour.csv", [
        {
            "hour_berlin": hour,
            "calls": len(values["latency"]),
            "median_latency_s": (quantile(values["latency"], 0.5) or 0) / 1000,
            "p90_latency_s": (quantile(values["latency"], 0.9) or 0) / 1000,
            "median_generation_s": (quantile(values["generation"], 0.5) or 0) / 1000,
            "p90_generation_s": (quantile(values["generation"], 0.9) or 0) / 1000,
            "median_output_tokens": quantile(values["output"], 0.5),
        }
        for hour, values in sorted(hour_values.items())
    ])
    write_csv("cost-concentration.csv", [
        {
            "top_fraction": item["top_fraction"],
            "top_sessions": item["top_sessions"],
            "cost_share": item["cost_share"],
        }
        for item in concentration
    ])
    write_csv("role-metrics.csv", [
        {
            "role": role,
            "sessions": item["sessions"],
            "billed_calls": item["calls"],
            "input_tokens": item["input_tokens"],
            "cache_read_tokens": item["cache_read_tokens"],
            "output_tokens": item["output_tokens"],
            "cache_hit_rate": item["cache_read_tokens"] / item["prompt_tokens"] if item["prompt_tokens"] else None,
            "actual_cost_usd": item["actual_cost_usd"],
            "current_cost_usd": item["current_cost_usd"],
        }
        for role, item in sorted(role_metrics.items())
    ])
    write_csv("class-metrics.csv", [
        {
            "class": klass,
            "sessions": item["sessions"],
            "billed_calls": item["calls"],
            "input_tokens": item["input_tokens"],
            "cache_read_tokens": item["cache_read_tokens"],
            "output_tokens": item["output_tokens"],
            "cache_hit_rate": item["cache_read_tokens"] / item["prompt_tokens"] if item["prompt_tokens"] else None,
            "actual_cost_usd": item["actual_cost_usd"],
            "current_cost_usd": item["current_cost_usd"],
        }
        for klass, item in sorted(class_metrics.items())
    ])
    # Figures.
    figure_dir = out / "figures"
    figure_dir.mkdir(parents=True, exist_ok=True)
    hourly = [0] * 24
    for row in retries:
        if row.get("failure_code") == "RATE_LIMIT":
            hourly[dt.datetime.fromtimestamp(row["time"] / 1000, BERLIN).hour] += 1
    bar_chart(
        [str(hour) for hour in range(24)], [float(value) for value in hourly],
        title="Rate-limit retries by hour (Europe/Berlin)", ylabel="429 retry events",
        path=str(figure_dir / "rate-limits-by-hour.svg"), highlight={18}, value_format=".0f",
    )
    gap_order = ["first", "0-60", "60-300", "300-900", "900-1800", "1800-3600", "3600-7200", "7200-14400", "14400-86400", ">86400"]
    gap_rows = {row["gap_s"]: row for row in (
        {
            "gap_s": key,
            "requests": value["requests"],
            "prompt_tokens": value["prompt"],
            "cache_read_tokens": value["cache"],
            "cache_hit_rate": value["cache"] / value["prompt"] if value["prompt"] else 0,
        }
        for key, value in gap_stats.items()
    )}
    bar_chart(
        gap_order, [float(gap_rows.get(key, {}).get("cache_hit_rate", 0)) * 100 for key in gap_order],
        title="Token-weighted cache hit rate by inter-request gap", ylabel="cache hit rate (%)",
        path=str(figure_dir / "cache-hit-by-gap.svg"), color="#059669", value_format=".1f",
    )
    hours = sorted(hour_values)
    line_chart(
        [str(hour) for hour in hours],
        {
            "median TTFT (s)": [(quantile(hour_values[hour]["latency"], 0.5) or 0) / 1000 for hour in hours],
            "median generation (s)": [(quantile(hour_values[hour]["generation"], 0.5) or 0) / 1000 for hour in hours],
        },
        title="Cloudflare latency by hour (Europe/Berlin)", ylabel="seconds",
        path=str(figure_dir / "performance-by-hour.svg"),
    )
    bar_chart(
        [f"top {int(item['top_fraction'] * 100)}%" for item in concentration],
        [float(item["cost_share"] or 0) * 100 for item in concentration],
        title="Share of current-price cost in the most expensive sessions", ylabel="cost share (%)",
        path=str(figure_dir / "cost-concentration.svg"), color="#7c3aed", value_format=".1f",
    )
    print(f"wrote aggregate workload profile to {out}")


if __name__ == "__main__":
    main()
