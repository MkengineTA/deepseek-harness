#!/usr/bin/env python3
"""Counterfactual provider cost model, sensitivity and qualification ranking.

Inputs are the aggregate workload summary and the public provider matrix.
The model keeps the observed historical token volumes fixed and varies the
provider price structure, cache efficiency, cache lifetime, cache writes,
discount expiry and (where published) time-of-day pricing.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
from pathlib import Path

from svg_charts import bar_chart, grouped_bar_chart

TOP_PROVIDERS = ["Cloudflare", "Pareto Inference", "Morph", "Doubleword", "Parasail", "Relace", "DeepInfra", "Krea"]


def _bool(value: object) -> bool:
    return str(value).lower() == "true"


def _num(value: object) -> float | None:
    if value in (None, "", "None"):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_overrides(text: object) -> list[dict]:
    if not text:
        return []
    try:
        data = json.loads(text) if isinstance(text, str) else text
    except Exception:
        return []
    result = []
    for item in data or []:
        def hhmm(value: object) -> tuple[int, int]:
            number = int(value or 0)
            return number // 100, number % 100
        start_h, start_m = hhmm(item.get("utc_start", 0))
        end_h, end_m = hhmm(item.get("utc_end", 0))
        result.append({
            "days": set(item.get("utc_days") or []),
            "start": start_h * 60 + start_m,
            "end": end_h * 60 + end_m,
            "prompt": float(item.get("prompt") or 0) * 1_000_000,
            "completion": float(item.get("completion") or 0) * 1_000_000,
            "cache": float(item.get("input_cache_read") or 0) * 1_000_000,
        })
    return result


def _tod_rates(row: dict, timestamp_ms: int) -> tuple[float, float, float]:
    when = dt.datetime.fromtimestamp(timestamp_ms / 1000, dt.timezone.utc)
    day = when.strftime("%A").lower()
    minutes = when.hour * 60 + when.minute
    for override in row["_overrides"]:
        if day not in override["days"]:
            continue
        start, end = override["start"], override["end"]
        if start == end:
            inside = True
        elif start < end:
            inside = start <= minutes < end
        else:
            inside = minutes >= start or minutes < end
        if inside:
            return override["prompt"], override["cache"], override["completion"]
    return row["_base"]


def _load_rows(data_dir: Path | None) -> list[tuple[int, dict]]:
    if data_dir is None:
        return []
    rows: list[tuple[int, dict]] = []
    for name in ("calls", "attempts", "compactions"):
        for line in (data_dir / f"{name}.jsonl").open():
            item = json.loads(line)
            if item.get("usage"):
                rows.append((item["time"], item["usage"]))
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider-matrix", default="data/provider-matrix.csv")
    parser.add_argument("--workload", default="data/workload-summary.json")
    parser.add_argument("--data-dir", help="optional extracted data for time-of-day pricing")
    parser.add_argument("--out", default="data")
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    summary = json.load(open(args.workload))
    rows = list(csv.DictReader(open(args.provider_matrix)))
    tokens = summary["tokens"]
    message_tokens = summary["message_tokens"]
    cache_by_ttl = summary.get("cache_by_ttl") or {}
    max_prompt_sum = summary.get("max_prompt_tokens_sum") or 0
    billed = _load_rows(Path(args.data_dir)) if args.data_dir else []
    cloudflare = next(row for row in rows if row["provider_name"] == "Cloudflare")
    cf_in = float(cloudflare["prompt_usd_per_m"])
    cf_cache = float(cloudflare["cache_read_usd_per_m"])
    cf_out = float(cloudflare["completion_usd_per_m"])
    prompt = tokens["inputTokens"] + tokens["cacheReadTokens"]
    output = tokens["outputTokens"]
    cache_hit = tokens["cacheReadTokens"] / prompt if prompt else 0.0
    cf_baseline = (tokens["inputTokens"] * cf_in + tokens["cacheReadTokens"] * cf_cache + output * cf_out) / 1_000_000
    for row in rows:
        row["_in"] = float(row["prompt_usd_per_m"])
        row["_cache"] = float(row["cache_read_usd_per_m"])
        row["_out"] = float(row["completion_usd_per_m"])
        row["_base"] = (row["_in"], row["_cache"], row["_out"])
        row["_overrides"] = _parse_overrides(row.get("pricing_overrides"))
    def cost_same(row: dict, source: dict) -> float:
        return (
            source["inputTokens"] * row["_in"]
            + source["cacheReadTokens"] * row["_cache"]
            + source["outputTokens"] * row["_out"]
        ) / 1_000_000
    def cost_no_cache(row: dict) -> float:
        return ((tokens["inputTokens"] + tokens["cacheReadTokens"]) * row["_in"] + output * row["_out"]) / 1_000_000
    def cost_factor(row: dict, factor: float) -> float:
        cached = tokens["cacheReadTokens"] * factor
        uncached = tokens["inputTokens"] + tokens["cacheReadTokens"] - cached
        return (uncached * row["_in"] + cached * row["_cache"] + output * row["_out"]) / 1_000_000
    def cost_ttl(row: dict, ttl: str) -> float:
        cached = cache_by_ttl.get(ttl, tokens["cacheReadTokens"])
        uncached = tokens["inputTokens"] + tokens["cacheReadTokens"] - cached
        return (uncached * row["_in"] + cached * row["_cache"] + output * row["_out"]) / 1_000_000
    def cost_discount_expiry(row: dict) -> float:
        return (
            tokens["inputTokens"] * float(row["original_prompt_usd_per_m"])
            + tokens["cacheReadTokens"] * float(row["original_cache_read_usd_per_m"])
            + output * float(row["original_completion_usd_per_m"])
        ) / 1_000_000
    def cost_tod(row: dict) -> float:
        if not row["_overrides"] or not billed:
            return cost_same(row, tokens)
        total = 0.0
        for timestamp, usage in billed:
            input_rate, cache_rate, output_rate = _tod_rates(row, timestamp)
            total += (
                usage.get("inputTokens", 0) * input_rate
                + usage.get("cacheReadTokens", 0) * cache_rate
                + usage.get("outputTokens", 0) * output_rate
            ) / 1_000_000
        return total
    def required_cache_hit(row: dict) -> float | None:
        denominator = prompt * (row["_cache"] - row["_in"]) / 1_000_000
        if abs(denominator) < 1e-12:
            return None
        value = (cf_baseline - (prompt * row["_in"] + output * row["_out"]) / 1_000_000) / denominator
        return value
    def breakeven_cache_hit(row: dict) -> float | None:
        denominator = prompt * ((row["_cache"] - row["_in"]) - (cf_cache - cf_in))
        if abs(denominator) < 1e-12:
            return None
        numerator = prompt * (cf_in - row["_in"]) + output * (cf_out - row["_out"])
        return numerator / denominator
    def breakeven_output_share(row: dict) -> float | None:
        if abs(row["_out"] - cf_out) < 1e-12:
            return None
        return -((1 - cache_hit) * (row["_in"] - cf_in) + cache_hit * (row["_cache"] - cf_cache)) / (row["_out"] - cf_out)
    for row in rows:
        row["cost_same"] = cost_same(row, tokens)
        row["cost_same_messages"] = cost_same(row, message_tokens)
        row["cost_no_cache"] = cost_no_cache(row)
        row["cost_factor_09"] = cost_factor(row, 0.9)
        row["cost_factor_08"] = cost_factor(row, 0.8)
        row["cost_factor_05"] = cost_factor(row, 0.5)
        row["cost_ttl_60m"] = cost_ttl(row, "60m")
        row["cost_ttl_15m"] = cost_ttl(row, "15m")
        row["cost_ttl_5m"] = cost_ttl(row, "5m")
        row["cost_cache_write"] = row["cost_same"] + max_prompt_sum * row["_in"] / 1_000_000
        row["cost_discount_expiry"] = cost_discount_expiry(row)
        row["cost_tod"] = cost_tod(row)
        row["cost_conservative"] = max(row["cost_same"], row["cost_discount_expiry"])
        row["cost_effective"] = row["cost_conservative"] <= cf_baseline
        row["discount_dependent"] = (
            float(row["discount_fraction"]) > 0
            and row["cost_same"] <= cf_baseline < row["cost_conservative"]
        )
        row["required_cache_hit"] = required_cache_hit(row)
        row["cache_tolerance_pp"] = (cache_hit - row["required_cache_hit"]) * 100 if row["required_cache_hit"] is not None else None
        row["breakeven_cache_hit"] = breakeven_cache_hit(row)
        row["breakeven_output_share"] = breakeven_output_share(row)
        row["core_qualified"] = _bool(row.get("core_qualified"))
        row["operational_qualified"] = _bool(row.get("operational_qualified"))
    # Ranks.
    def rank(rows_subset: list[dict], key: str, reverse: bool = False) -> dict[int, int]:
        ordered = sorted(rows_subset, key=lambda item: item[key] if item[key] is not None else float("inf"), reverse=reverse)
        return {id(item): index + 1 for index, item in enumerate(ordered)}
    economic = [row for row in rows if row["core_qualified"]]
    operational = [row for row in rows if row["operational_qualified"]]
    economic_rank = rank(economic, "cost_same")
    operational_rank = rank(operational, "cost_conservative")
    economic_alt = [row for row in economic if row["provider_name"] != "Cloudflare"]
    operational_alt = [row for row in operational if row["provider_name"] != "Cloudflare"]
    economic_rank_alt = rank(economic_alt, "cost_same")
    operational_rank_alt = rank(operational_alt, "cost_conservative")
    # Composite score among operational-qualified endpoints (Cloudflare included as reference).
    # Cost and cache scores are anchored to Cloudflare and to a 10 percentage-point cache tolerance.
    for row in rows:
        if not row["operational_qualified"]:
            row["composite_score"] = None
            continue
        cost_score = max(0.0, 1.0 - row["cost_conservative"] / cf_baseline)
        tolerance = row["cache_tolerance_pp"]
        cache_score = max(0.0, min(1.0, (tolerance or 0.0) / 10.0))
        availability = float(row.get("uptime_pct") or 0) / 100
        throughput = float(row.get("throughput_tok_s") or 0)
        latency = float(row.get("latency_s") or 0)
        performance = 0.5 * min(1.0, throughput / 200.0) + 0.5 * max(0.0, 1.0 - latency / 2.0)
        row["cost_score"] = cost_score
        row["cache_score"] = cache_score
        row["availability_score"] = availability
        row["performance_score"] = performance
        row["composite_score"] = (
            0.50 * cost_score + 0.20 * cache_score + 0.20 * availability + 0.10 * performance
        )
    composite_rank = rank([row for row in rows if row["operational_qualified"]], "composite_score", reverse=True)
    composite_alt_rank = rank([row for row in rows if row["operational_qualified"] and row["provider_name"] != "Cloudflare"], "composite_score", reverse=True)
    for row in rows:
        row["economic_rank"] = economic_rank.get(id(row))
        row["economic_rank_alt"] = economic_rank_alt.get(id(row))
        row["operational_rank"] = operational_rank.get(id(row))
        row["operational_rank_alt"] = operational_rank_alt.get(id(row))
        row["composite_rank"] = composite_rank.get(id(row))
        row["composite_rank_alt"] = composite_alt_rank.get(id(row))
    # Write cost scenarios.
    fields = [
        "endpoint_index", "provider_name", "tag", "quantization", "core_qualified", "operational_qualified",
        "is_abortable", "moderation_required", "is_provisional", "training", "retains_prompts", "zdr_tag",
        "prompt_usd_per_m", "cache_read_usd_per_m", "completion_usd_per_m",
        "original_prompt_usd_per_m", "original_cache_read_usd_per_m", "original_completion_usd_per_m",
        "discount_fraction", "cost_same", "cost_same_messages", "cost_no_cache", "cost_factor_09",
        "cost_factor_08", "cost_factor_05", "cost_ttl_60m", "cost_ttl_15m", "cost_ttl_5m",
        "cost_cache_write", "cost_discount_expiry", "cost_conservative", "cost_effective", "discount_dependent", "cost_tod",
        "required_cache_hit", "cache_tolerance_pp", "breakeven_cache_hit", "breakeven_output_share",
        "economic_rank", "economic_rank_alt", "operational_rank", "operational_rank_alt",
        "cost_score", "cache_score", "availability_score", "performance_score",
        "composite_score", "composite_rank", "composite_rank_alt", "exclusion_reasons",
    ]
    with (out / "cost-scenarios.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, lineterminator="\n", fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    # Long-format sensitivity table.
    scenarios = {
        "baseline": "cost_same",
        "messages_only": "cost_same_messages",
        "no_cache": "cost_no_cache",
        "cache_factor_0.9": "cost_factor_09",
        "cache_factor_0.8": "cost_factor_08",
        "cache_factor_0.5": "cost_factor_05",
        "ttl_60m": "cost_ttl_60m",
        "ttl_15m": "cost_ttl_15m",
        "ttl_5m": "cost_ttl_5m",
        "cache_write": "cost_cache_write",
        "discount_expiry": "cost_discount_expiry",
        "time_of_day": "cost_tod",
    }
    with (out / "sensitivity.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, lineterminator="\n", fieldnames=["scenario", "provider_name", "tag", "cost_usd"])
        writer.writeheader()
        for name, key in scenarios.items():
            for row in rows:
                writer.writerow({"scenario": name, "provider_name": row["provider_name"], "tag": row["tag"], "cost_usd": row[key]})
    # Figures.
    figure_dir = out / "figures"
    figure_dir.mkdir(parents=True, exist_ok=True)
    selected = []
    for name in TOP_PROVIDERS:
        candidates = [row for row in rows if row["provider_name"] == name and row["operational_qualified"]]
        if not candidates:
            candidates = [row for row in rows if row["provider_name"] == name]
        if candidates:
            selected.append(sorted(candidates, key=lambda item: item["cost_same"])[0])
    grouped_bar_chart(
        [row["provider_name"] for row in selected],
        {
            "baseline cache": [row["cost_same"] for row in selected],
            "cache loss 10%": [row["cost_factor_09"] for row in selected],
        },
        title="Current-price cost for the historical workload", ylabel="USD",
        path=str(figure_dir / "provider-costs-baseline-vs-cache-loss.svg"),
    )
    tolerance_rows = [row for row in selected if row["required_cache_hit"] is not None]
    bar_chart(
        [row["provider_name"] for row in tolerance_rows],
        [row["required_cache_hit"] * 100 for row in tolerance_rows],
        title="Minimum cache hit rate to match Cloudflare's baseline cost", ylabel="required cache hit rate (%)",
        path=str(figure_dir / "provider-cache-tolerance.svg"), color="#059669", value_format=".1f",
    )
    # Ranking tables for the report: cost-effective operational alternatives and the full set.
    ranking_fields = [
        "composite_rank_alt", "operational_rank_alt", "economic_rank_alt", "provider_name", "tag",
        "cost_same", "cost_conservative", "required_cache_hit", "cache_tolerance_pp",
        "is_abortable", "moderation_required", "quantization", "composite_score", "cost_effective", "discount_dependent",
    ]
    all_operational = sorted(
        [row for row in rows if row["operational_qualified"] and row["provider_name"] != "Cloudflare"],
        key=lambda item: item["composite_rank_alt"] or 999,
    )
    cost_effective = [row for row in all_operational if row["cost_effective"]]
    with (out / "provider-ranking.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, lineterminator="\n", fieldnames=ranking_fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(cost_effective)
    with (out / "provider-ranking-all.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, lineterminator="\n", fieldnames=ranking_fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(all_operational)
    weight_sets = {
        "balanced_50_20_20_10": (0.50, 0.20, 0.20, 0.10),
        "cost_heavy_70_10_10_10": (0.70, 0.10, 0.10, 0.10),
        "availability_heavy_40_20_30_10": (0.40, 0.20, 0.30, 0.10),
        "equal_25_each": (0.25, 0.25, 0.25, 0.25),
    }
    with (out / "ranking-sensitivity.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, lineterminator="\n", fieldnames=["weights", "rank", "provider_name", "tag", "composite_score"])
        writer.writeheader()
        for name, weights in weight_sets.items():
            scored = []
            for row in rows:
                if not row["operational_qualified"] or row["provider_name"] == "Cloudflare":
                    continue
                score = (
                    weights[0] * row.get("cost_score", 0.0)
                    + weights[1] * row.get("cache_score", 0.0)
                    + weights[2] * row.get("availability_score", 0.0)
                    + weights[3] * row.get("performance_score", 0.0)
                )
                scored.append((score, row))
            scored.sort(key=lambda item: item[0], reverse=True)
            for index, (score, row) in enumerate(scored[:10], 1):
                writer.writerow({
                    "weights": name,
                    "rank": index,
                    "provider_name": row["provider_name"],
                    "tag": row["tag"],
                    "composite_score": score,
                })
    print(f"wrote cost scenarios for {len(rows)} endpoints to {out}")


if __name__ == "__main__":
    main()
