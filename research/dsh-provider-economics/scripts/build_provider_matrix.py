#!/usr/bin/env python3
"""Build the OpenRouter provider comparison matrix for one exact model.

The default input is the committed public snapshot under ``data/sources``.
Pass ``--fetch`` to refresh the public OpenRouter APIs and the model page.
No inference request is made and no API key is required.
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import re
import urllib.request
from pathlib import Path

MODEL = "deepseek/deepseek-v4.1-flash-1214"
ENDPOINT_URL = f"https://openrouter.ai/api/v1/models/{MODEL}/endpoints"
PROVIDERS_URL = "https://openrouter.ai/api/v1/providers"
ALL_PROVIDERS_URL = "https://openrouter.ai/api/frontend/v1/public/catalog/all-providers"
MODEL_PAGE_URL = f"https://openrouter.ai/{MODEL}"


def _get(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "dsh-provider-economics/1.0"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read().decode("utf-8", "replace")


def _normalize(name: str) -> str:
    value = name.lower()
    value = value.replace("inference.net", "inferencenet")
    value = value.replace("together spot", "together")
    value = value.replace("baidu qianfan", "baidu")
    value = value.replace("fireworks spot", "fireworks")
    value = value.replace("reka ai", "reka")
    value = value.replace("modelrun [by modular]", "modelrun")
    value = value.replace("alibaba cloud int.", "alibaba")
    return re.sub(r"[^a-z0-9]", "", value)


def _parse_model_page(text: str) -> list[dict]:
    """Parse the provider table embedded in the public model page."""
    index = text.find("Open Cloudflare details")
    if index < 0:
        raise SystemExit("provider table not found on model page")
    start = text.rfind("<table", 0, index)
    end = text.find("</table>", index) + len("</table>")
    table = text[start:end]
    rows: list[dict] = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", table, flags=re.S):
        match = re.search(r'aria-label="Open ([^"]+) details"', row)
        if not match:
            continue
        provider = html.unescape(match.group(1))
        privacy = re.findall(r'aria-label="Privacy: ([^"]+)"', row)
        cells = []
        for cell_match in re.finditer(r"<td[^>]*>(.*?)</td>", row, flags=re.S):
            cell = re.sub(r"<[^>]+>", " ", cell_match.group(1))
            cell = re.sub(r"\s+", " ", html.unescape(cell)).strip()
            cells.append(cell)
        if len(cells) < 6:
            continue

        def money(value: str) -> float | None:
            amounts = re.findall(r"\$([0-9.]+)", value)
            return float(amounts[-1]) if amounts else None

        def number(value: str) -> float | None:
            match = re.search(r"([0-9.]+)", value)
            return float(match.group(1)) if match else None

        rows.append({
            "provider": provider,
            "privacy": privacy,
            "input_per_m": money(cells[0]),
            "output_per_m": money(cells[1]),
            "cache_read_per_m": money(cells[2]),
            "latency_s": number(cells[3]),
            "throughput_tok_s": number(cells[4]),
            "uptime_pct": number(cells[5]),
        })
    return rows


def _load_snapshot(sources: Path) -> tuple[dict, dict, dict, list[dict]]:
    endpoints = json.loads((sources / "or_endpoints.json").read_text())
    providers = json.loads((sources / "or_providers.json").read_text())
    all_providers = json.loads((sources / "all_providers.json").read_text())
    performance = json.loads((sources / "model_page_rows.json").read_text())
    return endpoints, providers, all_providers, performance


def _build(
    endpoints: dict,
    providers: dict,
    all_providers: dict,
    performance: list[dict],
    snapshot: str,
) -> list[dict]:
    del providers  # provider metadata is joined from the public frontend catalog
    provider_by_name = {}
    for item in all_providers.get("data", []):
        for name in (item.get("name"), item.get("displayName")):
            if name:
                provider_by_name[_normalize(name)] = item
    performance_by_name: dict[str, list[dict]] = {}
    for row in performance:
        performance_by_name.setdefault(_normalize(row["provider"]), []).append(row)
    rows: list[dict] = []
    for index, endpoint in enumerate(endpoints["data"]["endpoints"]):
        pricing = endpoint.get("pricing") or {}
        prompt = float(pricing.get("prompt") or 0) * 1_000_000
        completion = float(pricing.get("completion") or 0) * 1_000_000
        cache = float(pricing.get("input_cache_read") or 0) * 1_000_000
        key = _normalize(endpoint.get("provider_name") or "")
        matches = [
            row for row in performance_by_name.get(key, [])
            if abs((row.get("input_per_m") or 0) - prompt) < 1e-6
            and abs((row.get("output_per_m") or 0) - completion) < 1e-6
            and abs((row.get("cache_read_per_m") or 0) - cache) < 1e-6
        ]
        if not matches:
            matches = performance_by_name.get(key, [])
        latency_values = [row["latency_s"] for row in matches if row.get("latency_s") is not None]
        throughput_values = [row["throughput_tok_s"] for row in matches if row.get("throughput_tok_s") is not None]
        uptime_values = [row["uptime_pct"] for row in matches if row.get("uptime_pct") is not None]
        privacy_tags = sorted({tag for row in matches for tag in row.get("privacy", [])})
        provider = provider_by_name.get(key) or {}
        policy = provider.get("dataPolicy") or {}
        discount = float(pricing.get("discount") or 0)
        original_prompt = prompt / (1 - discount) if 0 < discount < 1 else prompt
        original_completion = completion / (1 - discount) if 0 < discount < 1 else completion
        original_cache = cache / (1 - discount) if 0 < discount < 1 else cache
        parameters = endpoint.get("supported_parameters") or []
        quantization = endpoint.get("quantization")
        row = {
            "endpoint_index": index,
            "provider_name": endpoint.get("provider_name"),
            "provider_slug": provider.get("slug"),
            "tag": endpoint.get("tag"),
            "endpoint_name": endpoint.get("name"),
            "quantization": quantization,
            "context_length": endpoint.get("context_length"),
            "max_completion_tokens": endpoint.get("max_completion_tokens"),
            "max_prompt_tokens": endpoint.get("max_prompt_tokens"),
            "prompt_usd_per_m": round(prompt, 6),
            "completion_usd_per_m": round(completion, 6),
            "cache_read_usd_per_m": round(cache, 6),
            "discount_fraction": discount,
            "original_prompt_usd_per_m": round(original_prompt, 6),
            "original_completion_usd_per_m": round(original_completion, 6),
            "original_cache_read_usd_per_m": round(original_cache, 6),
            "latency_s": min(latency_values) if latency_values else None,
            "latency_max_s": max(latency_values) if latency_values else None,
            "throughput_tok_s": max(throughput_values) if throughput_values else None,
            "throughput_min_tok_s": min(throughput_values) if throughput_values else None,
            "uptime_pct": max(uptime_values) if uptime_values else None,
            "privacy_tags": "|".join(privacy_tags),
            "training": policy.get("training"),
            "training_openrouter": policy.get("trainingOpenRouter"),
            "retains_prompts": policy.get("retainsPrompts"),
            "safety_retention": policy.get("safetyRetention"),
            "verified_zdr": policy.get("verifiedZdr"),
            "requires_user_ids": policy.get("requiresUserIDs"),
            "headquarters": provider.get("headquarters"),
            "datacenters": "|".join(provider.get("datacenters") or []),
            "status_page": provider.get("statusPageUrl"),
            "is_provisional": provider.get("isProvisional"),
            "is_byok_only": provider.get("isByokOnly"),
            "send_client_ip": provider.get("sendClientIp"),
            "moderation_required": provider.get("moderationRequired"),
            "has_chat_completions": provider.get("hasChatCompletions"),
            "is_abortable": provider.get("isAbortable"),
            "adapter_name": provider.get("adapterName"),
            "pricing_strategy": provider.get("pricingStrategy"),
            "supports_implicit_caching": endpoint.get("supports_implicit_caching"),
            "supports_tools": "tools" in parameters,
            "supports_tool_choice": "tool_choice" in parameters,
            "supports_parallel_tool_calls": "parallel_tool_calls" in parameters,
            "supports_reasoning": "reasoning" in parameters,
            "supports_reasoning_effort": "reasoning_effort" in parameters,
            "supports_max_tokens": "max_tokens" in parameters or "max_completion_tokens" in parameters,
            "supports_structured_outputs": "structured_outputs" in parameters,
            "has_time_of_day_pricing": bool(pricing.get("overrides")),
            "pricing_overrides": json.dumps(pricing.get("overrides")) if pricing.get("overrides") else "",
            "supported_parameters": "|".join(parameters),
            "data_snapshot": snapshot,
        }
        row["quant_known"] = quantization not in (None, "unknown")
        row["quant_fp8_or_better"] = quantization in ("fp8", "mxfp8", "fp16", "bf16", "fp32")
        row["quant_fp4_family"] = quantization in ("fp4", "mxfp4", "nvfp4")
        row["context_ok"] = (row["context_length"] or 0) >= 1_000_000
        row["output_ok"] = (row["max_completion_tokens"] or 0) >= 131_072
        row["cache_supported"] = bool(row["supports_implicit_caching"])
        row["cache_discount"] = (
            row["cache_read_usd_per_m"] is not None
            and row["cache_read_usd_per_m"] < row["prompt_usd_per_m"]
        )
        row["privacy_ok"] = row["training"] is False and row["retains_prompts"] is False
        row["zdr_tag"] = "ZDR" in privacy_tags
        row["provisional"] = bool(row["is_provisional"])
        row["byok_only"] = bool(row["is_byok_only"])
        reasons: list[str] = []
        if row["training"] is not False:
            reasons.append("training_not_false")
        if row["retains_prompts"] is not False:
            reasons.append("retains_prompts")
        if row["provisional"]:
            reasons.append("provisional")
        if row["byok_only"]:
            reasons.append("byok_only")
        if not row["context_ok"]:
            reasons.append("context_below_1m")
        if not row["output_ok"]:
            reasons.append("max_output_below_131072")
        if not row["supports_tools"]:
            reasons.append("no_tools")
        if not row["supports_tool_choice"]:
            reasons.append("no_tool_choice")
        if not row["supports_parallel_tool_calls"]:
            reasons.append("no_parallel_tool_calls")
        if not row["supports_reasoning"]:
            reasons.append("no_reasoning")
        if not row["supports_reasoning_effort"]:
            reasons.append("no_reasoning_effort")
        if not row["supports_max_tokens"]:
            reasons.append("no_max_tokens")
        if not row["quant_fp8_or_better"]:
            reasons.append("quantization_not_fp8_or_better")
        if not row["cache_supported"]:
            reasons.append("no_implicit_caching")
        if row["moderation_required"]:
            reasons.append("moderation_required")
        if not row["is_abortable"]:
            reasons.append("not_abortable")
        row["exclusion_reasons"] = "|".join(reasons)
        core_reasons = [
            reason for reason in reasons
            if reason not in ("not_abortable", "moderation_required")
        ]
        row["core_qualified"] = not core_reasons
        row["operational_qualified"] = not reasons
        row["strict_qualified"] = row["operational_qualified"]
        rows.append(row)
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", default="data/sources")
    parser.add_argument("--out", default="data/provider-matrix.csv")
    parser.add_argument("--json-out", default="data/provider-matrix.json")
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--snapshot", default="2026-12-28T17:45:00Z")
    args = parser.parse_args()
    sources = Path(args.sources)
    if args.fetch:
        sources.mkdir(parents=True, exist_ok=True)
        (sources / "or_endpoints.json").write_text(_get(ENDPOINT_URL))
        (sources / "or_providers.json").write_text(_get(PROVIDERS_URL))
        (sources / "all_providers.json").write_text(_get(ALL_PROVIDERS_URL))
        (sources / "model_page_rows.json").write_text(
            json.dumps(_parse_model_page(_get(MODEL_PAGE_URL)), indent=1)
        )
    endpoints, providers, all_providers, performance = _load_snapshot(sources)
    rows = _build(endpoints, providers, all_providers, performance, args.snapshot)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, lineterminator="\n", fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    Path(args.json_out).write_text(json.dumps(rows, indent=1))
    print(f"wrote {len(rows)} endpoints to {out}")


if __name__ == "__main__":
    main()
