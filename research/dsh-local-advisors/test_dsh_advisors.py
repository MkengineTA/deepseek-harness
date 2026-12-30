from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import unittest
from pathlib import Path

import dsh_advisors as advisor


def at(day: dt.date, offset_ms: int, kind: str, data: dict) -> dict:
    midnight = dt.datetime.combine(day, dt.time(), dt.timezone.utc)
    return {"type": kind, "time": int(midnight.timestamp() * 1000) + offset_ms,
            "data": data}


class AnalyzerTests(unittest.TestCase):
    def test_usage_keeps_zero_distinct_from_missing(self) -> None:
        summary = advisor.analyze_events([
            {"type": "assistant/message", "time": 1,
             "data": {"usage": {"inputTokens": 12, "outputTokens": 0},
                      "message": {"source": {"provider": "synthetic", "model": "synthetic/model"}}}},
            {"type": "assistant/message", "time": 2,
             "data": {"usage": {"inputTokens": 0},
                      "message": {"source": {"provider": "synthetic", "model": "synthetic/model"}}}},
        ], 100)
        usage = next(iter(summary["providerModels"].values()))["usage"]
        self.assertEqual(usage["outputTokens"],
                         {"sum": 0, "reported": 1, "missing": 1, "reportedZero": 1})
        self.assertEqual(usage["inputTokens"],
                         {"sum": 12, "reported": 2, "missing": 0, "reportedZero": 1})
        self.assertIsNone(advisor.utc_day(1e308))

    def test_retries_tools_compaction_and_agent_signals_are_aggregate_only(self) -> None:
        day = dt.date(2026, 12, 1)
        events = [
            at(day, 10, "assistant/attempt", {"stream": [
                {"type": "chunk", "time": 10, "chunk": {"type": "usage", "usage": {"inputTokens": 7, "outputTokens": 0}}},
                {"type": "chunk", "time": 30, "chunk": {"type": "finish"}},
            ]}),
            at(day, 31, "llm/retry", {"failure": {"code": "INVALID_TOOL_ARGUMENTS"}}),
            at(day, 35, "llm/retry", {"failure": {"code": "INVALID_TOOL_ARGUMENTS"}}),
            at(day, 50, "tool/call", {"callId": "one", "name": "read", "arguments": {"path": "SYNTHETIC_PRIVATE_MARKER"}}),
            at(day, 60, "tool/call", {"callId": "two", "name": "read", "arguments": {"path": "SYNTHETIC_PRIVATE_MARKER"}}),
            at(day, 110, "tool/result", {"message": {"source": {"callId": "one"},
                                               "content": [{"type": "text", "text": "synthetic output"}]}}),
            at(day, 260, "tool/result", {"message": {"source": {"callId": "two"},
                                               "content": [{"type": "text", "text": "synthetic output"}]}}),
            at(day, 300, "compaction/summary", {"shadowedTokenCount": 90}),
            at(day, 320, "subagent/catalog", {"mode": "review"}),
            at(day, 330, "subagent/catalog", {"mode": "review"}),
        ]
        result = advisor.analyze_events(events, 5)
        encoded = json.dumps(result)
        self.assertEqual(result["invalidToolArgumentRetries"], 2)
        self.assertEqual(result["retryInputTokens"]["sum"], 7)
        self.assertEqual(result["retryInputTokens"]["missing"], 1)
        self.assertEqual(result["invalidRetryStreamMs"], 20)
        self.assertEqual(result["duplicateToolCalls"], 1)
        self.assertEqual(result["duplicateToolWallMs"], 200)
        self.assertEqual(result["toolResultsOverLimit"], 2)
        self.assertEqual(result["compactedTokens"]["sum"], 90)
        self.assertEqual(result["duplicateSubagentModes"], 1)
        self.assertNotIn("SYNTHETIC_PRIVATE_MARKER", encoded)

    def test_tool_signature_and_timing_tracking_are_bounded(self) -> None:
        events = [at(dt.date(2026, 12, 1), index, "tool/call",
                     {"callId": f"call-{index}", "name": "read", "arguments": {"n": index}})
                  for index in range(advisor.MAX_TOOL_TRACKING + 1)]
        events.append(at(dt.date(2026, 12, 1), advisor.MAX_TOOL_TRACKING + 1, "tool/call",
                         {"callId": "repeated", "name": "read", "arguments": {"n": 0}}))
        result = advisor.analyze_events(events, 8192)
        self.assertEqual(result["duplicateToolCalls"], 1)
        self.assertTrue(result["duplicateToolTrackingCapped"])
        self.assertTrue(result["toolTimingTrackingCapped"])

    def test_local_generation_cost_joins_in_memory_and_preserves_zero(self) -> None:
        event = {"type": "assistant/message", "time": 1,
                 "data": {"usage": {"inputTokens": 3, "outputTokens": 0},
                          "message": {"source": {"provider": "synthetic", "model": "synthetic/model",
                                                   "replayState": {"response": {"responseId": "private-id"}}}}}}
        result = advisor.analyze_events([event], 100, {"private-id": {"total_cost": "0"}})
        model = next(iter(result["providerModels"].values()))
        self.assertEqual(model["actualCostUsd"],
                         {"sum": 0.0, "reported": 1, "missing": 0, "reportedZero": 1})
        self.assertNotIn("private-id", json.dumps(result))

    def test_phase2_cost_observer_joins_actual_provider_cost_in_memory(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / "observer"
            directory.mkdir(mode=0o700)
            log = directory / "usage.jsonl"
            log.write_text(json.dumps({"type": "completed", "generationId": "gen-synthetic",
                "provider": "Actual Provider", "servedModel": "deepseek/synthetic-model",
                "status": 200, "usage": {"cost": "0.025", "prompt_tokens": 20,
                    "completion_tokens": 5,
                    "prompt_tokens_details": {"cached_tokens": 5, "cache_write_tokens": 3}}})
                + "\n" + json.dumps({"type": "completed", "generationId": "gen-failed",
                    "provider": "Actual Provider", "servedModel": "deepseek/synthetic-model",
                    "status": 502, "usage": {"cost": "0.004"}}) + "\n", encoding="utf-8")
            log.chmod(0o600)
            costs, rolling = advisor.read_cost_observer_data(directory)
        session = advisor.analyze_events([{"type": "assistant/message", "time": 1,
            "data": {"usage": {"inputTokens": 20, "outputTokens": 5},
                     "message": {"source": {"provider": "Configured Provider",
                         "model": "deepseek/request-alias", "replayState": {
                             "response": {"responseId": "gen-synthetic"}}}}}}], 8192, costs)
        model = next(iter(session["providerModels"].values()))
        self.assertEqual(model["provider"], "Actual Provider")
        self.assertEqual(model["model"], "deepseek/synthetic-model")
        self.assertEqual(model["actualCostUsd"],
                         {"sum": 0.025, "reported": 1, "missing": 0, "reportedZero": 0})
        rolling_model = rolling["providerModels"][0]
        self.assertEqual(rolling_model["usage"]["inputTokens"]["sum"], 12)
        self.assertEqual(rolling_model["usage"]["cacheReadTokens"]["sum"], 5)
        self.assertEqual(rolling_model["usage"]["cacheWriteTokens"]["sum"], 3)
        self.assertEqual(rolling_model["successfulRows"], 1)
        self.assertEqual(rolling_model["failedRows"], 1)
        self.assertEqual(rolling_model["failedActualCostUsd"]["sum"], 0.004)
        self.assertNotIn("gen-synthetic", json.dumps(session))

    def test_completed_turn_cost_requires_complete_bills_and_no_unmapped_attempts(self) -> None:
        response = {"type": "assistant/message", "time": 1,
                    "data": {"turn": 1, "usage": {"inputTokens": 2, "outputTokens": 0},
                             "message": {"source": {"provider": "Synthetic",
                                 "model": "synthetic/model", "replayState": {"response": {
                                     "responseId": "gen-turn-one"}}}}}}
        completed = {"type": "turn/end", "time": 2,
                     "data": {"turn": 1, "reason": {"kind": "completed"}}}
        safe = advisor.analyze_events([response, completed], 8192,
            {"gen-turn-one": {"total_cost": "0.01"}})["costPerCompletedTurnUsd"]
        self.assertEqual(safe["eligibleTurns"], 1)
        self.assertEqual(safe["sum"], 0.01)
        self.assertEqual(safe["reportedZero"], 0)
        attempted_response = {**response, "data": {**response["data"], "turn": 2}}
        attempted_end = {**completed, "data": {**completed["data"], "turn": 2}}
        attempt = {"type": "assistant/attempt", "time": 1,
                   "data": {"turn": 2, "stream": []}}
        incomplete = advisor.analyze_events([attempt, attempted_response, attempted_end], 8192,
            {"gen-turn-one": {"total_cost": "0.01"}})["costPerCompletedTurnUsd"]
        self.assertEqual(incomplete["eligibleTurns"], 0)
        self.assertEqual(incomplete["incompleteTurns"], 1)

    def test_provider_cost_and_ranking_keep_counterfactual_separate(self) -> None:
        endpoint = {"pricing": {"prompt": "0.000002", "completion": "0.000004",
                                "input_cache_read": "0.0000002", "input_cache_write": "0.000002"}}
        estimate = advisor.cost_estimate(endpoint, 100, 10, 50, 0, 1)
        self.assertEqual(estimate, advisor.Decimal("0.00025"))
        market = {"schema": 1, "capturedAt": "synthetic", "modelId": "synthetic/model",
                  "providers": [{"name": "Synthetic", "dataPolicy": {
                      "hasRecordedPolicy": True, "training": False, "trainingOpenRouter": False,
                      "retainsPrompts": False, "verifiedZdr": True}}],
                  "endpoints": [{"provider_name": "Synthetic", "tag": "synthetic/endpoint",
                                 "quantization": "fp8", "status": 0, "context_length": 1000,
                                 "max_completion_tokens": 500, "supported_parameters": ["tools"],
                                 "latency_last_30m": {"p50": 0.2, "p90": 0.4},
                                 "throughput_last_30m": {"p50": 50, "p90": 25},
                                 "pricing": endpoint["pricing"]}]}
        session = {"providerModels": [{"provider": "Observed", "model": "synthetic/model", "calls": 2,
                                       "usage": {field: {"sum": value, "reported": 2, "missing": 0}
                                                 for field, value in (("inputTokens", 200),
                                                                      ("outputTokens", 20),
                                                                      ("cacheReadTokens", 100),
                                                                      ("cacheWriteTokens", 0))}}]}
        output = advisor.provider_advice(session, {"providerModels": {}}, market, {})
        self.assertEqual(output["empiricallyQualified"], [])
        self.assertEqual(output["counterfactual"][0]["classification"], "counterfactual")
        self.assertIn("rateLimitsStatus", output["counterfactual"][0])
        self.assertEqual(output["allEndpoints"][0]["publicLatencyLast30m"], {"p50": 0.2, "p90": 0.4})
        self.assertEqual(output["allEndpoints"][0]["publicThroughputLast30m"], {"p50": 50, "p90": 25})
        incomplete = {**session, "providerModels": [{**session["providerModels"][0],
            "usage": {**session["providerModels"][0]["usage"],
                      "cacheReadTokens": {"sum": 100, "reported": 1, "missing": 1}}}]}
        incomplete_advice = advisor.provider_advice(incomplete, {"providerModels": {}}, market, {})
        self.assertEqual(incomplete_advice["counterfactual"], [])

    def test_standardized_price_comparison_uses_one_billed_workload_and_keeps_security_blockers(self) -> None:
        rates = {
            "Morph": {"prompt": "0.000000075", "completion": "0.00000027",
                      "input_cache_read": "0.000000004", "input_cache_write": "0.000000075"},
            "Cloud": {"prompt": "0.00000015", "completion": "0.00000012",
                      "input_cache_read": "0.0000000038", "input_cache_write": "0.00000015"},
        }
        row = {"type": "completed", "status": 200, "generationId": "gen-synthetic",
               "provider": "Morph", "servedModel": "synthetic/model",
               "usage": {"cost": "0.00001583", "prompt_tokens": 194,
                         "completion_tokens": 10,
                         "prompt_tokens_details": {"cached_tokens": 20,
                                                   "cache_write_tokens": 100}}}
        day = {"providerModels": {}, "unclassifiedRows": 0}
        advisor.add_billing_row(day, row)
        billing = advisor.billing_ledger_summary({"schema": "dsh.local-advisors.billing/1",
                                                   "days": {"2026-12-29": day}})
        measured = billing["providerModels"][0]["pricingWorkload"]
        self.assertEqual(measured["inputTokens"], 74)
        self.assertEqual(measured["cacheReadTokens"], 20)
        self.assertEqual(measured["cacheWriteTokens"], 100)
        self.assertEqual(measured["completeRows"], 1)
        measured_band = billing["providerModels"][0]["workloadBands"]["small/short"]
        self.assertEqual(measured_band["pricingWorkload"]["completeRows"], 1)
        self.assertEqual(measured_band["pricingWorkload"]["inputTokens"], 74)
        self.assertEqual(measured_band["pricingWorkload"]["cacheReadTokens"], 20)
        self.assertEqual(measured_band["pricingWorkload"]["cacheWriteTokens"], 100)
        self.assertEqual(measured_band["reasoningTokens"]["missing"], 1)
        self.assertIsNone(measured_band["reasoningShareOfOutput"])
        market = {"schema": 1, "capturedAt": "synthetic", "modelId": "synthetic/model",
                  "providers": [{"name": name, "dataPolicy": {
                      "hasRecordedPolicy": True, "training": False,
                      "trainingOpenRouter": False, "retainsPrompts": False,
                      "verifiedZdr": False}} for name in rates],
                  "endpoints": [{"provider_name": name, "tag": f"synthetic/{name.lower()}",
                                 "quantization": "fp8", "status": 0,
                                 "supported_parameters": ["tools"],
                                 "pricing": price} for name, price in rates.items()]}
        output = advisor.provider_advice({"providerModels": []}, {"providerModels": {}},
                                         market, {}, billing)
        self.assertEqual(output["empiricallyQualified"], [])
        self.assertEqual({row["provider"] for row in output["priceComparisons"]}, set(rates))
        self.assertIn("verified ZDR not available", output["priceComparisons"][0]["safetyBlockers"])
        self.assertNotIn("current price or token telemetry is incomplete",
                         output["priceComparisons"][0]["safetyBlockers"])
        self.assertEqual(output["priceComparisons"][0]["sameWorkloadCalls"], 1)
        self.assertLess(output["priceComparisons"][0]["sameWorkloadCostUsd"],
                        output["priceComparisons"][1]["sameWorkloadCostUsd"])
        band_rows = {row["provider"]: row["workloadBandComparisons"]["small/short"]
                     for row in output["priceComparisonsByWorkloadBand"]["small/short"]}
        self.assertEqual(band_rows["Morph"]["sameWorkloadCostUsd"], 0.00001583)
        self.assertEqual(band_rows["Morph"]["observedResponses"], 1)
        self.assertEqual(band_rows["Morph"]["tokenCoverage"], 1.0)
        self.assertEqual(band_rows["Morph"]["observedReferenceBilledCostUsd"], 0.00001583)
        self.assertEqual(band_rows["Morph"]["observedProviders"], ["Morph"])
        self.assertEqual(band_rows["Morph"]["reasoningTokens"], None)
        self.assertAlmostEqual(band_rows["Cloud"]["sameWorkloadCostUsd"], 0.000027376)

    def test_workload_band_keeps_missing_cache_fields_unknown(self) -> None:
        day = {"providerModels": {}, "unclassifiedRows": 0}
        advisor.add_billing_row(day, {"type": "completed", "status": 200,
            "generationId": "gen-missing-cache", "provider": "Synthetic",
            "servedModel": "synthetic/model", "usage": {"cost": "0.01",
                "prompt_tokens": 120, "completion_tokens": 2}})
        billing = advisor.billing_ledger_summary({"schema": "dsh.local-advisors.billing/1",
                                                  "days": {"2026-12-29": day}})
        band = billing["providerModels"][0]["workloadBands"]["small/short"]
        self.assertEqual(band["pricingWorkload"]["completeRows"], 0)
        self.assertEqual(band["reasoningTokens"]["missing"], 1)
        self.assertIsNone(band["reasoningShareOfOutput"])
        market = {"schema": 1, "capturedAt": "synthetic", "modelId": "synthetic/model",
                  "providers": [], "endpoints": [{"provider_name": "Synthetic",
                      "tag": "synthetic/fp8", "quantization": "fp8", "status": 0,
                      "supported_parameters": ["tools"],
                      "pricing": {"prompt": "0.000001", "completion": "0.000001"}}]}
        output = advisor.provider_advice({"providerModels": []}, {"providerModels": {}},
                                         market, {}, billing)
        self.assertEqual(output["priceComparisons"], [])
        self.assertEqual(output["priceComparisonsByWorkloadBand"], {})

    def test_cache_rate_uses_total_prompt_and_requires_complete_fields(self) -> None:
        def bucket(input_tokens: int, read_tokens: int, write_tokens: int | None) -> dict:
            usage = {
                "inputTokens": {"sum": input_tokens, "reported": 1, "missing": 0},
                "cacheReadTokens": {"sum": read_tokens, "reported": 1, "missing": 0},
            }
            if write_tokens is not None:
                usage["cacheWriteTokens"] = {"sum": write_tokens, "reported": 1, "missing": 0}
            return {"calls": 1, "usage": usage, "providerModels": {
                "Synthetic\tsynthetic/model": {"provider": "Synthetic", "model": "synthetic/model",
                    "calls": 1, "usage": usage}}}

        complete = advisor.rolling_windows({"daily": {"2026-12-08": bucket(100, 50, 10)}},
                                           dt.date(2026, 12, 9))
        self.assertEqual(complete["recent7"]["cacheHitRate"], 50 / 160)
        incomplete = advisor.rolling_windows({"daily": {"2026-12-08": bucket(100, 50, None)}},
                                             dt.date(2026, 12, 9))
        self.assertIsNone(incomplete["recent7"]["cacheHitRate"])

    def test_qualified_ranking_changes_are_reported(self) -> None:
        def row(provider: str, cost: float) -> dict:
            return {"provider": provider, "model": "synthetic/model", "endpoint": "synthetic/endpoint",
                    "quantization": "fp8", "actualCostUsd": cost,
                    "actualCostPerObservedCallUsd": cost / 10}

        previous = {"empiricallyQualified": [row("First", 1.0), row("Second", 2.0)]}
        current = {"empiricallyQualified": [row("Second", 0.9), row("First", 1.1)]}
        changes = advisor.compare_qualified_rankings(previous, current)
        self.assertEqual({item["provider"] for item in changes}, {"First", "Second"})
        self.assertTrue(all(item["kind"] == "qualified-ranking-change" for item in changes))

    def test_empirical_ranking_uses_joined_bills_per_call(self) -> None:
        model = "synthetic/model"
        policy = {"hasRecordedPolicy": True, "training": False, "trainingOpenRouter": False,
                  "retainsPrompts": False, "verifiedZdr": True}
        market = {"schema": 1, "capturedAt": "synthetic", "modelId": model,
                  "providers": [{"name": name, "dataPolicy": policy}
                                for name in ("More calls", "Lower per call")],
                  "endpoints": [{"provider_name": name, "tag": f"synthetic/{name.lower().replace(' ', '-')}",
                                 "quantization": "fp8", "status": 0, "supported_parameters": ["tools"],
                                 "rate_limits": {"rpm": 20},
                                 "pricing": {"prompt": "0.000002", "completion": "0.000004"}}
                                for name in ("More calls", "Lower per call")]}
        quality = {f"{name}\t{model}": {"samples": 30, "accepted": 30,
                                              "observedAt": dt.datetime.now(dt.timezone.utc).date().isoformat()}
                   for name in ("More calls", "Lower per call")}

        def usage(calls: int) -> dict:
            return {field: {"sum": calls * value, "reported": calls, "missing": 0}
                    for field, value in (("inputTokens", 10), ("outputTokens", 4),
                                         ("cacheReadTokens", 0), ("cacheWriteTokens", 0))}

        session = {"providerModels": [
            {"provider": "More calls", "model": model, "calls": 30, "usage": usage(30),
             "actualCostUsd": {"sum": 6.0, "reported": 30, "missing": 0}},
            {"provider": "Lower per call", "model": model, "calls": 60, "usage": usage(60),
             "actualCostUsd": {"sum": 9.0, "reported": 60, "missing": 0}},
        ]}
        telemetry_models = {f"{name}\t{model}": {"calls": calls, "latencyP95Ms": 200.0}
                            for name, calls in (("More calls", 30), ("Lower per call", 60))}
        telemetry = {"providerModels": telemetry_models}
        advice = advisor.provider_advice(session, telemetry, market, quality)
        self.assertEqual([row["provider"] for row in advice["empiricallyQualified"]],
                         ["Lower per call", "More calls"])
        self.assertEqual(advice["empiricallyQualified"][0]["actualCostUsd"], 9.0)
        self.assertEqual(advice["empiricallyQualified"][0]["actualCostPerObservedCallUsd"], 0.15)

        no_joined_bills = {"providerModels": [
            {"provider": row["provider"], "model": model, "calls": row["calls"],
             "usage": row["usage"], "actualCostUsd": {"sum": 0, "reported": 0, "missing": row["calls"]}}
            for row in session["providerModels"]
        ]}
        telemetry_with_same_call_counts = {"providerModels": {
            key: {**value, "actualCostUsd": {"sum": 3.0, "reported": value["calls"], "missing": 0}}
            for key, value in telemetry_models.items()}}
        strict_advice = advisor.provider_advice(no_joined_bills, telemetry_with_same_call_counts,
                                                market, quality)
        self.assertEqual(strict_advice["empiricallyQualified"], [])
        self.assertEqual(len(strict_advice["counterfactual"]), 2)

    def test_reasoning_effort_is_reduced_to_known_labels(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            telemetry = Path(temporary) / "telemetry.jsonl"
            telemetry.write_text(json.dumps({"type": "llm-call", "purpose": "subagent",
                "reasoningEffort": "PRIVATE_TEXT", "provider": "Synthetic", "model": "synthetic/model",
                "billing": {"source": "openrouter-response-usage", "actualUsd": "0.02"}}) + "\n",
                encoding="utf-8")
            telemetry.chmod(0o600)
            result = advisor.read_telemetry(telemetry)
        self.assertEqual(result["reasoningEffort"], {"other": 1})
        self.assertEqual(result["subagentCalls"], 1)
        self.assertEqual(result["subagentActualCostUsd"], 0.02)
        self.assertEqual(result["auxiliaryBilledRows"], 0)
        self.assertNotIn("PRIVATE_TEXT", json.dumps(result))

    def test_rc4_reasoning_effort_labels_are_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            telemetry = Path(temporary) / "telemetry.jsonl"
            rows = [{"type": "llm-call", "reasoningEffort": value}
                    for value in ("max", "off", "private-value")]
            telemetry.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            telemetry.chmod(0o600)
            result = advisor.read_telemetry(telemetry)
        self.assertEqual(result["reasoningEffort"], {"max": 1, "off": 1, "other": 1})

    def test_incremental_billing_ledger_is_idempotent_across_rotation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            observer = root / "observer"
            state = root / "state"
            observer.mkdir(mode=0o700)
            state.mkdir(mode=0o700)
            log = observer / "usage.jsonl"

            def row(identifier: str, amount: str) -> dict:
                return {"type": "completed", "generationId": identifier, "status": 200,
                        "finishedAtMs": 1_798_560_000_000, "provider": "Synthetic",
                        "servedModel": "synthetic/model", "finishReason": "stop",
                        "usage": {"cost": amount, "prompt_tokens": 120,
                                  "completion_tokens": 2,
                                  "prompt_tokens_details": {"cached_tokens": 20,
                                                             "cache_write_tokens": 0}},
                        "elapsedMs": 12}

            log.write_text("".join(json.dumps(row(f"gen-synthetic-{index}", "0.01")) + "\n"
                                     for index in (1, 2)), encoding="utf-8")
            log.chmod(0o600)
            ledger = state / "billing-ledger.json"
            first = advisor.capture_cost_ledger(observer, ledger)
            second = advisor.capture_cost_ledger(observer, ledger)
            self.assertEqual(first["providerModels"][0]["actualCostUsd"]["reported"], 2)
            self.assertEqual(second["providerModels"][0]["actualCostUsd"]["sum"], 0.02)
            log.rename(observer / "usage.1.jsonl")
            next_log = observer / "usage.jsonl"
            next_log.write_text(json.dumps(row("gen-synthetic-3", "0.02")) + "\n", encoding="utf-8")
            next_log.chmod(0o600)
            third = advisor.capture_cost_ledger(observer, ledger)
            self.assertEqual(third["providerModels"][0]["actualCostUsd"]["reported"], 3)
            self.assertEqual(third["providerModels"][0]["actualCostUsd"]["sum"], 0.04)
            self.assertEqual(third["providerModels"][0]["workloadBands"]["small/short"][
                "actualCostPerMillionReportedTokensUsd"], 0.04 * 1_000_000 / (3 * 122))
            self.assertNotIn("gen-synthetic", ledger.read_text(encoding="utf-8"))

    def test_failed_response_cost_is_separate_and_included_per_success(self) -> None:
        day = {"providerModels": {}, "unclassifiedRows": 0}
        advisor.add_billing_row(day, {"type": "completed", "status": 200,
            "generationId": "gen-success", "provider": "Synthetic", "servedModel": "synthetic/model",
            "usage": {"cost": "0.01", "prompt_tokens": 10, "completion_tokens": 2,
                      "prompt_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0}}})
        advisor.add_billing_row(day, {"type": "completed", "status": 502,
            "generationId": "gen-failed", "provider": "Synthetic", "servedModel": "synthetic/model",
            "usage": {"cost": "0.004"}})
        summary = advisor.billing_ledger_summary({"schema": "dsh.local-advisors.billing/1",
                                                  "days": {"2026-12-29": day}})
        model = summary["providerModels"][0]
        self.assertEqual(model["successfulRows"], 1)
        self.assertEqual(model["failedRows"], 1)
        self.assertEqual(model["actualCostUsd"]["sum"], 0.01)
        self.assertEqual(model["failedActualCostUsd"]["sum"], 0.004)
        self.assertEqual(model["totalBilledUsd"], 0.014)
        self.assertEqual(model["actualCostPerSuccessfulResponseUsd"], 0.014)

    def test_latency_summary_uses_bounded_deterministic_sampling(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            telemetry = Path(temporary) / "telemetry.jsonl"
            rows = [{"type": "llm-call", "provider": "Synthetic", "model": "synthetic/model",
                     "durationMs": index} for index in range(600)]
            telemetry.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            telemetry.chmod(0o600)
            first = advisor.read_telemetry(telemetry)
            second = advisor.read_telemetry(telemetry)
        model = first["providerModels"]["Synthetic\tsynthetic/model"]
        self.assertEqual(model["latencySampleCount"], 600)
        self.assertTrue(model["latencySampled"])
        self.assertEqual(model["latencyP95Ms"],
                         second["providerModels"]["Synthetic\tsynthetic/model"]["latencyP95Ms"])

    def test_analysis_emits_billing_divergence_once(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            sessions = root / "sessions"
            sessions.mkdir(mode=0o700)
            telemetry = root / "telemetry.jsonl"
            telemetry.write_text(json.dumps({"type": "llm-call", "purpose": "chat",
                "provider": "Synthetic", "model": "synthetic/model",
                "billing": {"source": "openrouter-response-usage", "actualUsd": "0.10",
                            "localEstimateUsd": "0.06"}}) + "\n", encoding="utf-8")
            telemetry.chmod(0o600)
            output = root / "output"
            arguments = ["analyze", "--sessions-root", str(sessions), "--telemetry", str(telemetry),
                         "--output-dir", str(output)]
            self.assertEqual(advisor.main(arguments), 3)
            report = json.loads((output / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["newAlerts"][0]["kind"], "billing-divergence")
            self.assertEqual(advisor.main(arguments), 0)

    def test_analysis_notifies_once_for_cost_observer_capture_gap(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            sessions = root / "sessions"
            sessions.mkdir(mode=0o700)
            ledger = root / "billing-ledger.json"
            ledger.write_text(json.dumps({"schema": "dsh.local-advisors.billing/1",
                "cursors": {}, "days": {}, "captureGaps": 1,
                "unclassifiedRows": 0, "privacy": {}}), encoding="utf-8")
            ledger.chmod(0o600)
            output = root / "output"
            arguments = ["analyze", "--sessions-root", str(sessions),
                         "--telemetry", str(root / "missing-telemetry.jsonl"),
                         "--cost-ledger", str(ledger), "--output-dir", str(output)]
            self.assertEqual(advisor.main(arguments), 3)
            report = json.loads((output / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["newAlerts"], [{"kind": "billing-capture-gap", "captureGaps": 1}])
            self.assertEqual(advisor.main(arguments), 0)

    def test_provider_advisor_module_can_run_without_auditor_output(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            sessions = root / "sessions"
            sessions.mkdir(mode=0o700)
            output = root / "output"
            arguments = ["analyze", "--module", "provider-advisor", "--sessions-root", str(sessions),
                         "--telemetry", str(root / "missing-telemetry.jsonl"),
                         "--output-dir", str(output)]
            self.assertEqual(advisor.main(arguments), 0)
            report = json.loads((output / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["module"], "provider-advisor")
        self.assertIsInstance(report["providerAdvisor"], dict)
        self.assertIsNone(report["efficiencyAuditor"])
        self.assertIsNone(report["efficiencyTelemetry"])
        self.assertEqual(report["recommendations"], [])

    def test_efficiency_auditor_module_ignores_provider_market_files(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            sessions = root / "sessions"
            sessions.mkdir(mode=0o700)
            invalid_market = root / "invalid-market.json"
            invalid_market.write_text("not a market snapshot", encoding="utf-8")
            invalid_market.chmod(0o600)
            output = root / "output"
            arguments = ["analyze", "--module", "efficiency-auditor", "--sessions-root", str(sessions),
                         "--telemetry", str(root / "missing-telemetry.jsonl"),
                         "--market", str(invalid_market), "--previous-market", str(invalid_market),
                         "--output-dir", str(output)]
            self.assertEqual(advisor.main(arguments), 0)
            report = json.loads((output / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["module"], "efficiency-auditor")
        self.assertIsNone(report["providerAdvisor"])
        self.assertIsInstance(report["efficiencyAuditor"], dict)
        self.assertIsInstance(report["rollingWindows"], dict)

    def test_market_change_alert_requires_safe_new_endpoint(self) -> None:
        provider = {"name": "Synthetic", "dataPolicy": {
            "hasRecordedPolicy": True, "training": False, "trainingOpenRouter": False,
            "retainsPrompts": False, "verifiedZdr": True}}
        base = {"modelId": "synthetic/model", "providers": [provider], "endpoints": []}
        new = {"modelId": "synthetic/model", "providers": [provider], "endpoints": [
            {"provider_name": "Synthetic", "tag": "synthetic/endpoint", "quantization": "fp8",
             "status": 0, "supported_parameters": ["tools"], "rate_limits": {"rpm": 20},
             "pricing": {"prompt": "0.000001", "completion": "0.000002"}}]}
        changes = advisor.compare_markets(base, new, 0.05)
        self.assertEqual(changes[0]["kind"], "new-suitable-endpoint")
        previous = {"modelId": "synthetic/model", "providers": [provider], "endpoints": [
            {**new["endpoints"][0], "pricing": {"prompt": "0.000001", "completion": "0.000002"}}]}
        current = {"modelId": "synthetic/model", "providers": [provider], "endpoints": [
            {**new["endpoints"][0], "pricing": {"prompt": "0.000002", "completion": "0.000002"}}]}
        price_change = advisor.compare_markets(previous, current, 0.05)
        self.assertEqual(price_change[0]["oldRateUsd"], "0.000001")

    def test_reads_provider_economics_public_source_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary)
            (source / "or_endpoints.json").write_text(json.dumps({"data": {
                "id": "synthetic/model", "endpoints": [{"provider_name": "Synthetic"}]}}),
                encoding="utf-8")
            (source / "all_providers.json").write_text(json.dumps({"data": [
                {"name": "Synthetic", "dataPolicy": {"hasRecordedPolicy": True}}]}),
                encoding="utf-8")
            market = advisor.load_json(source)
        self.assertEqual(market["modelId"], "synthetic/model")
        self.assertEqual(market["endpoints"][0]["provider_name"], "Synthetic")
        self.assertEqual(market["providers"][0]["name"], "Synthetic")

    def test_unrecorded_provider_policy_is_not_eligible(self) -> None:
        provider = {"name": "Synthetic", "dataPolicy": {
            "training": False, "trainingOpenRouter": False, "retainsPrompts": False,
            "verifiedZdr": True}}
        endpoint = {"provider_name": "Synthetic", "quantization": "fp8",
                    "supported_parameters": ["tools"], "status": 0}
        blockers = advisor.safe_endpoint(endpoint, advisor.provider_index([provider]))
        self.assertIn("provider policy record is not confirmed", blockers)

    def test_quality_evidence_requires_aggregate_date(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            quality = Path(temporary) / "quality.jsonl"
            quality.write_text(json.dumps({"provider": "Synthetic", "model": "synthetic/model",
                "samples": 30, "accepted": 30, "observedAt": dt.date.today().isoformat(),
                "taskText": "SYNTHETIC_PRIVATE_MARKER"}) + "\n", encoding="utf-8")
            quality.chmod(0o600)
            result = advisor.quality_index(quality)
        entry = result["Synthetic\tsynthetic/model"]
        self.assertEqual(entry["samples"], 30)
        self.assertEqual(entry["observedAt"], dt.date.today().isoformat())
        self.assertNotIn("SYNTHETIC_PRIVATE_MARKER", json.dumps(result))

    def test_private_output_and_alert_quiet_period(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / "private"
            output = directory / "report.json"
            advisor.private_write(output, "{}\n")
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)
            self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
            state = directory / "state.json"
            now = dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc)
            alert = [{"kind": "synthetic", "id": "one"}]
            self.assertEqual(len(advisor.deduplicate_alerts(alert, state, 168, now)), 1)
            self.assertEqual(advisor.deduplicate_alerts(alert, state, 168,
                                                        now + dt.timedelta(hours=24)), [])

    def test_cached_generation_file_must_be_private(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            file = Path(temporary) / "generations.jsonl"
            file.write_text('{"id":"synthetic-id","total_cost":"0.1"}\n', encoding="utf-8")
            file.chmod(0o644)
            with self.assertRaises(PermissionError):
                advisor.read_generation_costs(file)

    def test_session_input_must_be_private(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            file = Path(temporary) / "session.v4.jsonl"
            file.write_text("{}\n", encoding="utf-8")
            file.chmod(0o644)
            with self.assertRaises(PermissionError):
                list(advisor.read_session(file))


if __name__ == "__main__":
    unittest.main()
