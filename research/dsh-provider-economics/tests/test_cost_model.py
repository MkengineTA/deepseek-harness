"""Unit tests for the aggregate cost-model artifacts and formulas."""
from __future__ import annotations

import csv
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from analyze_workload import derive_price_periods  # noqa: E402


class CostModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.summary = json.loads((ROOT / "data/workload-summary.json").read_text())
        with (ROOT / "data/cost-scenarios.csv").open() as handle:
            cls.costs = {row["provider_name"] + "|" + row["tag"]: row for row in csv.DictReader(handle)}
        cls.rows = list(cls.costs.values())
        cls.tokens = cls.summary["tokens"]

    def test_cloudflare_baseline_matches_summary(self) -> None:
        cloudflare = self.costs["Cloudflare|cloudflare/fp8"]
        self.assertAlmostEqual(
            float(cloudflare["cost_same"]),
            float(self.summary["cost"]["current_cloudflare_price_usd"]),
            places=5,
        )

    def test_cost_formula(self) -> None:
        for key in ("Morph|morph/fp8", "Pareto Inference|pareto-inference/fp8", "DeepInfra|deepinfra/fp8"):
            row = self.costs[key]
            expected = (
                self.tokens["inputTokens"] * float(row["prompt_usd_per_m"])
                + self.tokens["cacheReadTokens"] * float(row["cache_read_usd_per_m"])
                + self.tokens["outputTokens"] * float(row["completion_usd_per_m"])
            ) / 1_000_000
            self.assertAlmostEqual(float(row["cost_same"]), expected, places=5)

    def test_required_cache_hit(self) -> None:
        cloudflare = self.costs["Cloudflare|cloudflare/fp8"]
        prompt = self.tokens["inputTokens"] + self.tokens["cacheReadTokens"]
        output = self.tokens["outputTokens"]
        cf_baseline = float(cloudflare["cost_same"])
        for key in ("Morph|morph/fp8", "Pareto Inference|pareto-inference/fp8"):
            row = self.costs[key]
            input_rate = float(row["prompt_usd_per_m"])
            cache_rate = float(row["cache_read_usd_per_m"])
            output_rate = float(row["completion_usd_per_m"])
            expected = (
                cf_baseline - (prompt * input_rate + output * output_rate) / 1_000_000
            ) / (prompt * (cache_rate - input_rate) / 1_000_000)
            self.assertAlmostEqual(float(row["required_cache_hit"]), expected, places=5)

    def test_economic_top_is_pareto(self) -> None:
        qualified = [row for row in self.rows if row["core_qualified"] == "True"]
        top = min(qualified, key=lambda row: float(row["cost_same"]))
        self.assertEqual(top["provider_name"], "Pareto Inference")

    def test_operational_top_is_morph(self) -> None:
        qualified = [
            row for row in self.rows
            if row["operational_qualified"] == "True" and row["provider_name"] != "Cloudflare"
        ]
        top = min(qualified, key=lambda row: float(row["composite_rank_alt"]))
        self.assertEqual(top["provider_name"], "Morph")

    def test_price_periods_split_on_cache_rate_change(self) -> None:
        def generation(cached: int, cache_rate: float) -> dict:
            prompt = 1000
            completion = 100
            input_rate = 0.075
            output_rate = 0.3
            prompt_cost = (prompt - cached) * input_rate / 1_000_000 + cached * cache_rate / 1_000_000
            discount = cached * (input_rate - cache_rate) / 1_000_000
            completion_cost = completion * output_rate / 1_000_000
            return {
                "created_at": "2026-01-01T00:00:00Z",
                "native_tokens_prompt": prompt,
                "native_tokens_cached": cached,
                "native_tokens_completion": completion,
                "upstream_inference_prompt_cost": prompt_cost,
                "upstream_inference_completions_cost": completion_cost,
                "cache_discount": discount,
                "usage": prompt_cost + completion_cost,
            }
        generations = [generation(500, 0.0001), generation(500, 0.0)]
        generations[1]["created_at"] = "2026-01-02T00:00:00Z"
        periods = derive_price_periods(generations)
        self.assertEqual(len(periods), 2)
        self.assertAlmostEqual(periods[0]["cache_read_usd_per_m"], 0.0001)
        self.assertAlmostEqual(periods[1]["cache_read_usd_per_m"], 0.0)

    def test_routing_direction(self) -> None:
        with (ROOT / "data/routing-strategies.csv").open() as handle:
            routing = {row["strategy"] + "|" + row["provider"]: row for row in csv.DictReader(handle)}
        baseline = float(routing["cloudflare_only|Cloudflare"]["total_cost_usd"])
        per_request = float(routing["per_request_fallback|Morph"]["total_cost_usd"])
        persistent = float(routing["session_persistent_failover|Morph"]["total_cost_usd"])
        self.assertGreater(per_request, baseline)
        self.assertLess(persistent, baseline)

    def test_cache_tolerance_sign(self) -> None:
        for key in ("Morph|morph/fp8", "Pareto Inference|pareto-inference/fp8"):
            row = self.costs[key]
            self.assertGreater(float(row["cache_tolerance_pp"]), 0)
        self.assertAlmostEqual(
            float(self.costs["Cloudflare|cloudflare/fp8"]["cache_tolerance_pp"]),
            0.0,
            places=6,
        )


if __name__ == "__main__":
    unittest.main()
