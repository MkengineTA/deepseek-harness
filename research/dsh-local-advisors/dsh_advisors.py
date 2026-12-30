#!/usr/bin/env python3
"""Local, read-only Provider Advisor and Efficiency Auditor for DSH."""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, BinaryIO, Iterable, TextIO

SCHEMA = "dsh.local-advisors/2"
DEFAULT_STATE = Path.home() / ".local/state/dsh-local-advisors"
TOKEN_FIELDS = ("inputTokens", "outputTokens", "totalTokens", "cacheReadTokens",
                "cacheWriteTokens", "reasoningTokens", "reasoningTokensReported")
FP8_OR_BETTER = {"fp8", "mxfp8", "fp16", "bf16", "fp32"}
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_LINE_BYTES = 32 * 1024 * 1024
MAX_LATENCY_SAMPLES = 512
MAX_TOOL_TRACKING = 10_000
REASONING_EFFORTS = {"off", "none", "minimal", "low", "medium", "high", "max", "xhigh"}


def number(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value < 0 or value != value or value == float("inf"):
        return None
    return value


def decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return result if result.is_finite() and result >= 0 else None


def usage_values(value: Any) -> dict[str, int | float | None]:
    source = value if isinstance(value, dict) else {}
    return {key: number(source.get(key)) for key in TOKEN_FIELDS}


def utc_day(stamp: int | float | None) -> str | None:
    if stamp is None:
        return None
    try:
        return dt.datetime.fromtimestamp(stamp / 1000, dt.timezone.utc).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def update_metric(metric: dict[str, Any], value: int | float | None) -> None:
    if value is None:
        metric["missing"] += 1
    else:
        metric["sum"] += value
        metric["reported"] += 1
        metric["reportedZero"] += value == 0


def add_metric(metrics: dict[str, Any], key: str, value: int | float | None) -> None:
    metric = metrics.setdefault(key, {"sum": 0, "reported": 0, "missing": 0,
                                      "reportedZero": 0})
    update_metric(metric, value)


def finish_metrics(metrics: dict[str, Any], calls: int) -> dict[str, Any]:
    return {key: {**value, "reportedZero": value.get("reportedZero", 0),
                  "missing": max(value["missing"], calls - value["reported"])}
            for key, value in metrics.items()}


def source_model(data: dict[str, Any]) -> tuple[str | None, str | None]:
    message = data.get("message") if isinstance(data.get("message"), dict) else {}
    source = message.get("source") if isinstance(message.get("source"), dict) else {}
    replay = source.get("replayState") if isinstance(source.get("replayState"), dict) else {}
    response = replay.get("response") if isinstance(replay.get("response"), dict) else {}
    provider = source.get("provider") or response.get("provider")
    model = source.get("model") or response.get("model") or response.get("responseModel")
    return (provider if isinstance(provider, str) else None,
            model if isinstance(model, str) else None)


def provider_label(value: Any) -> str | None:
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9 _.-]{1,80}", value) else None


def model_label(value: Any) -> str | None:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_@./:-]{1,160}", value):
        return None
    return None if value.startswith("sk-") else value


def stream_usage(stream: Any) -> tuple[dict[str, int | float | None], int | None]:
    usage = usage_values(None)
    times: list[int] = []
    if isinstance(stream, list):
        for item in stream:
            if not isinstance(item, dict) or item.get("type") != "chunk":
                continue
            stamp = number(item.get("time"))
            if stamp is not None:
                times.append(int(stamp))
            chunk = item.get("chunk") if isinstance(item.get("chunk"), dict) else {}
            if chunk.get("type") == "usage":
                usage = usage_values(chunk.get("usage"))
    return usage, max(times) - min(times) if len(times) > 1 else None


def canonical_digest(value: Any) -> str | None:
    try:
        raw = json.dumps(value, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError):
        return None
    return hashlib.sha256(raw).hexdigest()


def bounded_lines(source: Any) -> Iterable[Any]:
    while True:
        line = source.readline(MAX_LINE_BYTES + 1)
        if not line:
            return
        if len(line) > MAX_LINE_BYTES:
            raise ValueError("local analysis line exceeds the input limit")
        yield line


def file_signature(info: os.stat_result) -> tuple[int, int, int, int, int]:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


class UnstableSessionFile(RuntimeError):
    """A session file changed while the local analyzer was reading it."""


def analyze_events(events: Iterable[dict[str, Any]], result_limit: int,
                   generation_costs: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    cost_index = generation_costs or {}
    result: dict[str, Any] = {
        "calls": 0, "attempts": 0, "retries": 0, "invalidToolArgumentRetries": 0,
        "retryInputTokens": {"sum": 0, "reported": 0, "missing": 0, "reportedZero": 0},
        "retryOutputTokens": {"sum": 0, "reported": 0, "missing": 0, "reportedZero": 0},
        "invalidRetryStreamMs": 0, "invalidRetryTimedAttempts": 0,
        "compactions": 0, "compactedTokens": {"sum": 0, "reported": 0, "missing": 0,
                                                 "reportedZero": 0},
        "toolCalls": 0, "toolResults": 0, "toolErrors": 0, "toolResultChars": 0,
        "toolResultsOverLimit": 0, "toolWallMs": 0, "toolWallPairs": 0,
        "duplicateToolCalls": 0, "duplicateToolWallMs": 0,
        "duplicateToolTrackingCapped": False, "toolTimingTrackingCapped": False,
        "subagentChildren": 0, "duplicateSubagentModes": 0,
        "completedTurns": 0, "failedTurns": 0,
        "costPerCompletedTurnUsd": {"sum": 0.0, "reported": 0, "missing": 0,
                                     "reportedZero": 0, "eligibleTurns": 0,
                                     "incompleteTurns": 0, "unassignedAssistantCalls": 0,
                                     "values": []},
        "usage": {}, "providerModels": {}, "daily": {},
    }
    pending: dict[str, tuple[int, bool]] = {}
    seen: set[tuple[str, str]] = set()
    last_attempt = usage_values(None)
    last_attempt_ms: int | None = None
    modes: set[str] = set()
    turn_costs: dict[int, dict[str, Any]] = {}
    session_has_unattributed_compaction = False
    for event in events:
        if not isinstance(event, dict):
            continue
        event_type = event.get("type")
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        stamp = number(event.get("time"))
        day = utc_day(stamp)
        if event_type == "assistant/message":
            result["calls"] += 1
            provider, model = source_model(data)
            message = data.get("message") if isinstance(data.get("message"), dict) else {}
            source = message.get("source") if isinstance(message.get("source"), dict) else {}
            replay = source.get("replayState") if isinstance(source.get("replayState"), dict) else {}
            response = replay.get("response") if isinstance(replay.get("response"), dict) else {}
            response_id = response.get("responseId")
            generation = cost_index.get(response_id) if isinstance(response_id, str) else None
            if isinstance(generation, dict):
                billed_provider, billed_model = generation.get("provider"), generation.get("model")
                if isinstance(billed_provider, str):
                    provider = billed_provider
                if isinstance(billed_model, str):
                    model = billed_model
            usage = usage_values(data.get("usage"))
            turn = data.get("turn")
            if isinstance(turn, int) and not isinstance(turn, bool):
                turn_bucket = turn_costs.setdefault(turn, {"calls": 0, "sum": 0.0,
                                                             "reported": 0, "missing": 0,
                                                             "reportedZero": 0, "attempts": 0})
                turn_bucket["calls"] += 1
                billed_cost = decimal(generation.get("total_cost")) \
                    if isinstance(generation, dict) else None
                if billed_cost is None:
                    turn_bucket["missing"] += 1
                else:
                    turn_bucket["sum"] += float(billed_cost)
                    turn_bucket["reported"] += 1
                    turn_bucket["reportedZero"] += billed_cost == 0
            else:
                result["costPerCompletedTurnUsd"]["unassignedAssistantCalls"] += 1
            for field, value in usage.items():
                add_metric(result["usage"], field, value)
            if day:
                daily = result["daily"].setdefault(day, {"calls": 0, "usage": {}, "providerModels": {}})
                daily["calls"] += 1
                for field, value in usage.items():
                    add_metric(daily["usage"], field, value)
            if provider and model:
                key = f"{provider}\t{model}"
                bucket = result["providerModels"].setdefault(
                    key, {"provider": provider, "model": model, "calls": 0, "usage": {},
                          "actualCostUsd": {"sum": 0.0, "reported": 0, "missing": 0,
                                            "reportedZero": 0}})
                bucket["calls"] += 1
                for field, value in usage.items():
                    add_metric(bucket["usage"], field, value)
                billed = decimal(generation.get("total_cost")) if isinstance(generation, dict) else None
                cost_metric = bucket["actualCostUsd"]
                if billed is None:
                    cost_metric["missing"] += 1
                else:
                    cost_metric["reported"] += 1
                    cost_metric["sum"] += float(billed)
                    cost_metric["reportedZero"] += billed == 0
                if day:
                    daily_key = f"{provider}\t{model}"
                    daily_bucket = daily["providerModels"].setdefault(
                        daily_key, {"provider": provider, "model": model, "calls": 0, "usage": {}})
                    daily_bucket["calls"] += 1
                    for field, value in usage.items():
                        add_metric(daily_bucket["usage"], field, value)
        elif event_type == "assistant/attempt":
            result["attempts"] += 1
            attempt_turn = data.get("turn")
            if isinstance(attempt_turn, int) and not isinstance(attempt_turn, bool):
                turn_bucket = turn_costs.setdefault(attempt_turn, {"calls": 0, "sum": 0.0,
                                                                    "reported": 0, "missing": 0,
                                                                    "reportedZero": 0, "attempts": 0})
                turn_bucket["attempts"] += 1
            last_attempt, last_attempt_ms = stream_usage(data.get("stream"))
        elif event_type == "llm/retry":
            result["retries"] += 1
            failure = data.get("failure") if isinstance(data.get("failure"), dict) else {}
            if failure.get("code") == "INVALID_TOOL_ARGUMENTS":
                result["invalidToolArgumentRetries"] += 1
                for target, field in (("retryInputTokens", "inputTokens"),
                                      ("retryOutputTokens", "outputTokens")):
                    value = last_attempt[field]
                    result[target]["missing"] += value is None
                    if value is not None:
                        result[target]["reported"] += 1
                        result[target]["sum"] += value
                        result[target]["reportedZero"] += value == 0
                if last_attempt_ms is not None:
                    result["invalidRetryStreamMs"] += last_attempt_ms
                    result["invalidRetryTimedAttempts"] += 1
            last_attempt, last_attempt_ms = usage_values(None), None
        elif event_type == "tool/call":
            result["toolCalls"] += 1
            name = data.get("name") if isinstance(data.get("name"), str) else "unknown"
            digest = canonical_digest(data.get("arguments"))
            duplicate = False
            if digest is not None:
                signature = (name, digest)
                if signature in seen:
                    duplicate = True
                    result["duplicateToolCalls"] += 1
                elif len(seen) < MAX_TOOL_TRACKING:
                    seen.add(signature)
                else:
                    result["duplicateToolTrackingCapped"] = True
            call_id = data.get("callId")
            if isinstance(call_id, str) and stamp is not None:
                if len(pending) < MAX_TOOL_TRACKING:
                    pending[call_id] = (int(stamp), duplicate)
                else:
                    result["toolTimingTrackingCapped"] = True
        elif event_type == "tool/result":
            result["toolResults"] += 1
            message = data.get("message") if isinstance(data.get("message"), dict) else {}
            source = message.get("source") if isinstance(message.get("source"), dict) else {}
            call_id = source.get("callId")
            if isinstance(call_id, str) and stamp is not None:
                started = pending.pop(call_id, None)
                if started is not None and stamp >= started[0]:
                    elapsed = int(stamp) - started[0]
                    result["toolWallMs"] += elapsed
                    result["toolWallPairs"] += 1
                    result["duplicateToolWallMs"] += elapsed * started[1]
            result["toolErrors"] += source.get("isError") is True or data.get("isError") is True
            content = message.get("content")
            chars = (sum(len(block.get("text", "")) for block in content
                         if isinstance(block, dict) and isinstance(block.get("text"), str))
                     if isinstance(content, list) else (len(content) if isinstance(content, str) else 0))
            result["toolResultChars"] += chars
            result["toolResultsOverLimit"] += chars > result_limit
        elif event_type == "compaction/summary":
            result["compactions"] += 1
            session_has_unattributed_compaction = True
            value = number(data.get("shadowedTokenCount"))
            result["compactedTokens"]["missing"] += value is None
            if value is not None:
                result["compactedTokens"]["reported"] += 1
                result["compactedTokens"]["sum"] += value
                result["compactedTokens"]["reportedZero"] += value == 0
        elif event_type == "subagent/catalog":
            result["subagentChildren"] += 1
            mode = data.get("mode")
            if isinstance(mode, str):
                result["duplicateSubagentModes"] += mode in modes
                modes.add(mode)
        elif event_type == "turn/end":
            reason = data.get("reason") if isinstance(data.get("reason"), dict) else {}
            completed = reason.get("kind") == "completed"
            result["completedTurns"] += completed
            result["failedTurns"] += reason.get("kind") in {"error", "cancelled", "aborted"}
            if completed:
                turn = data.get("turn")
                turn_bucket = (turn_costs.get(turn) if isinstance(turn, int)
                               and not isinstance(turn, bool) else None)
                summary = result["costPerCompletedTurnUsd"]
                summary["missing"] += 1
                if (turn_bucket and turn_bucket["calls"] > 0
                        and turn_bucket["reported"] == turn_bucket["calls"]
                        and turn_bucket["attempts"] == 0
                        and not session_has_unattributed_compaction):
                    summary["sum"] += turn_bucket["sum"]
                    summary["reported"] += 1
                    summary["missing"] -= 1
                    summary["reportedZero"] += turn_bucket["sum"] == 0
                    summary["eligibleTurns"] += 1
                    summary["values"].append(turn_bucket["sum"])
                else:
                    summary["incompleteTurns"] += 1
    result["usage"] = finish_metrics(result["usage"], result["calls"])
    for bucket in result["providerModels"].values():
        bucket["usage"] = finish_metrics(bucket["usage"], bucket["calls"])
        bucket["actualCostUsd"]["missing"] = max(
            bucket["actualCostUsd"]["missing"], bucket["calls"] - bucket["actualCostUsd"]["reported"])
    for daily in result["daily"].values():
        daily["usage"] = finish_metrics(daily["usage"], daily["calls"])
        for bucket in daily["providerModels"].values():
            bucket["usage"] = finish_metrics(bucket["usage"], bucket["calls"])
    return result


def open_private_binary(path: Path, description: str) -> BinaryIO:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    info = os.fstat(descriptor)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        os.close(descriptor)
        raise PermissionError(f"{description} must be a private user-owned regular file")
    return os.fdopen(descriptor, "rb")


def open_private_text(path: Path, description: str) -> TextIO:
    return io.TextIOWrapper(open_private_binary(path, description), encoding="utf-8")


def read_session(path: Path) -> Iterable[dict[str, Any]]:
    session_file = open_private_binary(path, "session input")
    initial_signature = file_signature(os.fstat(session_file.fileno()))
    if path.suffix == ".jsonl":
        source = session_file
        process = None
    else:
        executable = shutil.which("zstd")
        if executable is None:
            session_file.close()
            raise RuntimeError("zstd is required to read compressed DSH sessions")
        try:
            process = subprocess.Popen([executable, "-dc", "-"], stdin=session_file,
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                       env={"LC_ALL": "C"})
        except OSError as error:
            session_file.close()
            raise RuntimeError("zstd is required to read compressed DSH sessions") from error
        if process.stdout is None:
            process.kill()
            session_file.close()
            raise RuntimeError("compressed DSH session reader did not start")
        source = process.stdout
    try:
        for line in bounded_lines(source):
            try:
                row = json.loads(line)
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if isinstance(row, dict):
                yield row
    finally:
        if process is not None:
            source.close()
            status = process.wait()
            final_signature = file_signature(os.fstat(session_file.fileno()))
            session_file.close()
            if status != 0:
                raise RuntimeError("a compressed DSH session could not be read")
            if initial_signature != final_signature:
                raise UnstableSessionFile("a DSH session changed during read")
        else:
            final_signature = file_signature(os.fstat(session_file.fileno()))
            session_file.close()
            if initial_signature != final_signature:
                raise UnstableSessionFile("a DSH session changed during read")


def read_jsonl_snapshot(path: Path, description: str, maximum_bytes: int = 64 * 1024 * 1024) -> list[bytes]:
    with open_private_binary(path, description) as source:
        before = os.fstat(source.fileno())
        if before.st_size > maximum_bytes:
            raise ValueError(f"{description} exceeds the local input limit")
        data = source.read(before.st_size)
        after = os.fstat(source.fileno())
    if len(data) != before.st_size or after.st_size < before.st_size:
        raise RuntimeError(f"{description} changed while the local snapshot was read")
    if after.st_size == before.st_size and (after.st_mtime_ns, after.st_ctime_ns) != (
            before.st_mtime_ns, before.st_ctime_ns):
        raise RuntimeError(f"{description} changed while the local snapshot was read")
    if data and not data.endswith(b"\n"):
        data = data[:data.rfind(b"\n") + 1]
    return data.splitlines()


def read_generation_costs(path: Path | None) -> dict[str, dict[str, Any]]:
    costs: dict[str, dict[str, Any]] = {}
    if path is None or not path.exists():
        return costs
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("cached generation metadata must be a private user-owned file")
    for line in read_jsonl_snapshot(path, "cached generation metadata"):
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            continue
        amount = decimal(row.get("total_cost"))
        if amount is not None:
            provider = provider_label(row.get("provider_name") or row.get("provider"))
            model = model_label(row.get("model") or row.get("servedModel"))
            record = {
                "total_cost": str(amount),
                **({"provider": provider} if provider is not None else {}),
                **({"model": model} if model is not None else {}),
            }
            costs = combine_generation_costs(costs, {row["id"]: record})
    return costs


def observer_files(path: Path | None) -> list[Path]:
    if path is None or not path.exists():
        return []
    info = path.lstat()
    if stat.S_ISDIR(info.st_mode):
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError("cost observer directory must be private and user-owned")
        return [path / name for name in ("usage.jsonl", "usage.1.jsonl", "usage.2.jsonl", "usage.3.jsonl")
                if (path / name).exists()]
    return [path]


def read_cost_observer_data(path: Path | None) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    costs: dict[str, dict[str, Any]] = {}
    files = observer_files(path)
    summary: dict[str, Any] = {
        "available": bool(files), "filesRead": 0, "completedRows": 0, "successfulRows": 0,
        "failedRows": 0,
        "unclassifiedRows": 0, "providerModels": {},
    }
    for file in files:
        summary["filesRead"] += 1
        for line in read_jsonl_snapshot(file, "cost observer log"):
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(row, dict) or row.get("type") != "completed":
                continue
            summary["completedRows"] += 1
            status = row.get("status")
            successful = (isinstance(status, int) and not isinstance(status, bool)
                          and 200 <= status < 300)
            if successful:
                summary["successfulRows"] += 1
            else:
                summary["failedRows"] += 1
            provider = provider_label(row.get("provider"))
            model = model_label(row.get("servedModel"))
            if provider is None or model is None:
                summary["unclassifiedRows"] += 1
                continue
            key = f"{provider}\t{model}"
            bucket = summary["providerModels"].setdefault(key, {
                "provider": provider, "model": model, "successfulRows": 0, "failedRows": 0,
                "completedNormally": 0, "generationIdValidRows": 0,
                "actualCostUsd": {"sum": 0.0, "reported": 0, "missing": 0,
                                  "reportedZero": 0},
                "failedActualCostUsd": {"sum": 0.0, "reported": 0, "missing": 0,
                                         "reportedZero": 0},
                "usage": {}, "costDetails": {}, "finishReasons": {},
                "workloadBands": {}, "elapsedMs": [], "elapsedCount": 0,
            })
            bucket["completedNormally"] += row.get("completedNormally") is True
            finish = row.get("finishReason")
            finish_key = (finish if isinstance(finish, str) and finish in {
                "stop", "length", "tool_calls", "content_filter", "error", "function_call"
            } else "missing")
            bucket["finishReasons"][finish_key] = bucket["finishReasons"].get(finish_key, 0) + 1
            identifier = row.get("generationId")
            identifier_valid = (isinstance(identifier, str)
                                and re.fullmatch(r"gen-[A-Za-z0-9_-]{1,160}", identifier) is not None)
            bucket["generationIdValidRows"] += identifier_valid
            raw_usage = row.get("usage") if isinstance(row.get("usage"), dict) else {}
            amount = decimal(raw_usage.get("cost")) if identifier_valid else None
            if not successful:
                bucket["failedRows"] += 1
                update_metric(bucket["failedActualCostUsd"],
                              float(amount) if amount is not None else None)
                if amount is not None:
                    costs = combine_generation_costs(costs, {identifier: {
                        "total_cost": str(amount), "provider": provider, "model": model}})
                continue
            bucket["successfulRows"] += 1
            update_metric(bucket["actualCostUsd"], float(amount) if amount is not None else None)
            if amount is not None:
                record = {
                    "total_cost": str(amount), "provider": provider, "model": model,
                }
                costs = combine_generation_costs(costs, {identifier: record})
            details = raw_usage.get("cost_details") if isinstance(raw_usage.get("cost_details"), dict) else {}
            for name in ("upstream_inference_cost", "upstream_inference_prompt_cost",
                         "upstream_inference_completions_cost", "server_tool_cost"):
                value = decimal(details.get(name))
                add_metric(bucket["costDetails"], name, float(value) if value is not None else None)
            prompt_details = raw_usage.get("prompt_tokens_details") \
                if isinstance(raw_usage.get("prompt_tokens_details"), dict) else {}
            completion_details = raw_usage.get("completion_tokens_details") \
                if isinstance(raw_usage.get("completion_tokens_details"), dict) else {}
            prompt = number(raw_usage.get("prompt_tokens"))
            output = number(raw_usage.get("completion_tokens"))
            cached = number(prompt_details.get("cached_tokens"))
            cache_write = number(prompt_details.get("cache_write_tokens"))
            uncached = (prompt - cached - cache_write
                        if prompt is not None and cached is not None and cache_write is not None
                        and 0 <= cached + cache_write <= prompt else None)
            observed_usage = {
                "inputTokens": uncached, "promptTokens": prompt, "outputTokens": output,
                "cacheReadTokens": cached,
                "cacheWriteTokens": cache_write,
                "reasoningTokens": number(completion_details.get("reasoning_tokens")),
                "totalTokens": prompt + output if prompt is not None and output is not None else None,
            }
            for name, value in observed_usage.items():
                add_metric(bucket["usage"], name, value)
            elapsed = number(row.get("elapsedMs"))
            if elapsed is not None:
                bucket["elapsedCount"] += 1
                if len(bucket["elapsedMs"]) < MAX_LATENCY_SAMPLES:
                    bucket["elapsedMs"].append(float(elapsed))
                else:
                    digest = hashlib.sha256(f"{key}\t{bucket['elapsedCount']}".encode()).digest()
                    slot = int.from_bytes(digest[:8], "big") % bucket["elapsedCount"]
                    if slot < MAX_LATENCY_SAMPLES:
                        bucket["elapsedMs"][slot] = float(elapsed)
            if prompt is not None and output is not None:
                prompt_band = "small" if prompt < 131_072 else "medium" if prompt < 524_288 else "large"
                output_band = "short" if output < 1_024 else "medium" if output < 4_096 else "long"
                band = bucket["workloadBands"].setdefault(f"{prompt_band}/{output_band}", {
                    **new_workload_band(),
                })
                band["responses"] += 1
                band["promptTokens"] += prompt
                band["outputTokens"] += output
                update_metric(band["actualCostUsd"], float(amount) if amount is not None else None)
                update_metric(band["reasoningTokens"], observed_usage["reasoningTokens"])
                if amount is not None and all(value is not None for value in
                                              (uncached, output, cached, cache_write)):
                    priced = band["pricingWorkload"]
                    priced["completeRows"] += 1
                    priced["inputTokens"] += int(uncached)
                    priced["outputTokens"] += int(output)
                    priced["cacheReadTokens"] += int(cached)
                    priced["cacheWriteTokens"] += int(cache_write)
                    priced["actualCostUsd"] += float(amount)
                    reasoning = observed_usage["reasoningTokens"]
                    if reasoning is not None:
                        priced["reasoningTokenRows"] += 1
                        priced["reasoningTokens"] += int(reasoning)
    for bucket in summary["providerModels"].values():
        bucket["actualCostCoverage"] = (
            bucket["actualCostUsd"]["reported"] / bucket["successfulRows"]
            if bucket["successfulRows"] else 0.0)
        bucket["actualCostPerBilledCallUsd"] = (
            bucket["actualCostUsd"]["sum"] / bucket["actualCostUsd"]["reported"]
            if bucket["actualCostUsd"]["reported"] else None)
        for band in bucket["workloadBands"].values():
            metric = band["actualCostUsd"]
            band["actualCostPerMillionReportedTokensUsd"] = (
                metric["sum"] * 1_000_000 / (band["promptTokens"] + band["outputTokens"])
                if metric["reported"] and band["promptTokens"] + band["outputTokens"] else None)
        elapsed = bucket.pop("elapsedMs")
        bucket["observerElapsedP50Ms"] = quantile(elapsed, 0.5)
        bucket["observerElapsedP95Ms"] = quantile(elapsed, 0.95)
        bucket.pop("elapsedCount")
        bucket["usage"] = finish_metrics(bucket["usage"], bucket["successfulRows"])
    summary["providerModels"] = list(summary["providerModels"].values())
    return costs, summary


def read_cost_observer(path: Path | None) -> dict[str, dict[str, Any]]:
    return read_cost_observer_data(path)[0]


def new_billing_bucket(provider: str, model: str) -> dict[str, Any]:
    return {
        "provider": provider, "model": model, "successfulRows": 0, "failedRows": 0,
        "generationIdValidRows": 0,
        "actualCostUsd": {"sum": 0.0, "reported": 0, "missing": 0, "reportedZero": 0},
        "failedActualCostUsd": {"sum": 0.0, "reported": 0, "missing": 0, "reportedZero": 0},
        "usage": {}, "finishReasons": {}, "workloadBands": {},
        "pricingWorkload": {"completeRows": 0, "inputTokens": 0, "outputTokens": 0,
                            "cacheReadTokens": 0, "cacheWriteTokens": 0,
                            "actualCostUsd": 0.0},
    }


def new_workload_band() -> dict[str, Any]:
    """Return an aggregate request-size band without per-request identifiers."""
    return {
        "responses": 0,
        "actualCostUsd": {"sum": 0.0, "reported": 0, "missing": 0, "reportedZero": 0},
        "promptTokens": 0,
        "outputTokens": 0,
        "reasoningTokens": {"sum": 0, "reported": 0, "missing": 0, "reportedZero": 0},
        "pricingWorkload": {"completeRows": 0, "inputTokens": 0, "outputTokens": 0,
                            "cacheReadTokens": 0, "cacheWriteTokens": 0, "actualCostUsd": 0.0,
                            "reasoningTokenRows": 0, "reasoningTokens": 0},
    }


def add_billing_row(day_bucket: dict[str, Any], row: dict[str, Any]) -> None:
    status = row.get("status")
    if not isinstance(status, int) or isinstance(status, bool):
        return
    provider = provider_label(row.get("provider"))
    model = model_label(row.get("servedModel"))
    if provider is None or model is None:
        day_bucket["unclassifiedRows"] = day_bucket.get("unclassifiedRows", 0) + 1
        return
    key = f"{provider}\t{model}"
    bucket = day_bucket["providerModels"].setdefault(key, new_billing_bucket(provider, model))
    identifier = row.get("generationId")
    valid_id = (isinstance(identifier, str)
                and re.fullmatch(r"gen-[A-Za-z0-9_-]{1,160}", identifier) is not None)
    bucket["generationIdValidRows"] += valid_id
    usage = row.get("usage") if isinstance(row.get("usage"), dict) else {}
    amount = decimal(usage.get("cost")) if valid_id else None
    if not 200 <= status < 300:
        bucket["failedRows"] += 1
        update_metric(bucket["failedActualCostUsd"], float(amount) if amount is not None else None)
        return
    bucket["successfulRows"] += 1
    update_metric(bucket["actualCostUsd"], float(amount) if amount is not None else None)
    finish = row.get("finishReason")
    finish_key = (finish if isinstance(finish, str) and finish in {
        "stop", "length", "tool_calls", "content_filter", "error", "function_call"
    } else "missing")
    bucket["finishReasons"][finish_key] = bucket["finishReasons"].get(finish_key, 0) + 1
    prompt_details = usage.get("prompt_tokens_details") \
        if isinstance(usage.get("prompt_tokens_details"), dict) else {}
    completion_details = usage.get("completion_tokens_details") \
        if isinstance(usage.get("completion_tokens_details"), dict) else {}
    prompt = number(usage.get("prompt_tokens"))
    output = number(usage.get("completion_tokens"))
    cached = number(prompt_details.get("cached_tokens"))
    cache_write = number(prompt_details.get("cache_write_tokens"))
    uncached = (prompt - cached - cache_write
                if prompt is not None and cached is not None and cache_write is not None
                and 0 <= cached + cache_write <= prompt else None)
    values = {
        "inputTokens": uncached, "promptTokens": prompt, "outputTokens": output,
        "cacheReadTokens": cached,
        "cacheWriteTokens": cache_write,
        "reasoningTokens": number(completion_details.get("reasoning_tokens")),
        "totalTokens": prompt + output if prompt is not None and output is not None else None,
    }
    for name, value in values.items():
        add_metric(bucket["usage"], name, value)
    if amount is not None and all(number(value) is not None for value in
                                  (uncached, output, cached, cache_write)):
        workload = bucket["pricingWorkload"]
        workload["completeRows"] += 1
        workload["inputTokens"] += int(uncached)
        workload["outputTokens"] += int(output)
        workload["cacheReadTokens"] += int(cached)
        workload["cacheWriteTokens"] += int(cache_write)
        workload["actualCostUsd"] += float(amount)
    if prompt is None or output is None:
        return
    prompt_band = "small" if prompt < 131_072 else "medium" if prompt < 524_288 else "large"
    output_band = "short" if output < 1_024 else "medium" if output < 4_096 else "long"
    band = bucket["workloadBands"].setdefault(f"{prompt_band}/{output_band}", {
        **new_workload_band(),
    })
    band["responses"] += 1
    band["promptTokens"] += prompt
    band["outputTokens"] += output
    update_metric(band["actualCostUsd"], float(amount) if amount is not None else None)
    reasoning = number(completion_details.get("reasoning_tokens"))
    update_metric(band["reasoningTokens"], reasoning)
    if amount is not None and all(number(value) is not None
                                  for value in (uncached, output, cached, cache_write)):
        priced = band["pricingWorkload"]
        priced["completeRows"] += 1
        priced["inputTokens"] += int(uncached)
        priced["outputTokens"] += int(output)
        priced["cacheReadTokens"] += int(cached)
        priced["cacheWriteTokens"] += int(cache_write)
        priced["actualCostUsd"] += float(amount)
        if reasoning is not None:
            priced["reasoningTokenRows"] += 1
            priced["reasoningTokens"] += int(reasoning)


def capture_cost_ledger(observer_path: Path | None, ledger_path: Path) -> dict[str, Any]:
    """Append aggregate cost data from rotating local observer files without retaining response IDs."""
    private_directory(ledger_path.parent)
    prior: dict[str, Any] = {"schema": "dsh.local-advisors.billing/1", "cursors": {},
                             "days": {}, "captureGaps": 0, "unclassifiedRows": 0}
    if ledger_path.exists():
        info = ledger_path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError("billing ledger must be a private user-owned file")
        try:
            loaded = json.loads(ledger_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as error:
            raise ValueError("billing ledger is not valid JSON") from error
        if not isinstance(loaded, dict) or loaded.get("schema") != prior["schema"]:
            raise ValueError("billing ledger schema is unsupported")
        prior = loaded
    cursors = prior.get("cursors") if isinstance(prior.get("cursors"), dict) else {}
    days = prior.get("days") if isinstance(prior.get("days"), dict) else {}
    seen: set[str] = set()
    gaps = int(prior.get("captureGaps", 0))
    unclassified = int(prior.get("unclassifiedRows", 0))
    for file in observer_files(observer_path):
        with open_private_binary(file, "cost observer log") as source:
            before = os.fstat(source.fileno())
            identity = f"{before.st_dev}:{before.st_ino}"
            seen.add(identity)
            source.seek(0)
            prefix = hashlib.sha256(source.read(256)).hexdigest()
            cursor = cursors.get(identity) if isinstance(cursors.get(identity), dict) else None
            offset = int(cursor.get("offset", 0)) if cursor else 0
            if cursor and cursor.get("prefixSha256") != prefix:
                gaps += 1
                offset = before.st_size
            elif offset > before.st_size:
                gaps += 1
                offset = before.st_size
            source.seek(offset)
            data = source.read(before.st_size - offset)
            after = os.fstat(source.fileno())
            if (len(data) != before.st_size - offset or after.st_size < before.st_size
                    or (after.st_size == before.st_size and
                        (after.st_mtime_ns, after.st_ctime_ns) !=
                        (before.st_mtime_ns, before.st_ctime_ns))):
                gaps += 1
                continue
        final_newline = data.rfind(b"\n")
        complete = data[:final_newline + 1] if final_newline >= 0 else b""
        offset += len(complete)
        for line in complete.splitlines():
            if len(line) > MAX_LINE_BYTES:
                raise ValueError("cost observer line exceeds the input limit")
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(row, dict) or row.get("type") != "completed":
                continue
            if not isinstance(row.get("status"), int) or isinstance(row.get("status"), bool):
                continue
            day = utc_day(number(row.get("finishedAtMs"))) or "unknown-day"
            day_bucket = days.setdefault(day, {"providerModels": {}, "unclassifiedRows": 0})
            before_count = day_bucket.get("unclassifiedRows", 0)
            add_billing_row(day_bucket, row)
            unclassified += day_bucket.get("unclassifiedRows", 0) - before_count
        cursors[identity] = {"offset": offset, "size": before.st_size,
                             "prefixSha256": prefix}
    for identity, cursor in list(cursors.items()):
        if identity in seen:
            continue
        if isinstance(cursor, dict) and cursor.get("offset") != cursor.get("size"):
            gaps += 1
        cursors.pop(identity, None)
    cutoff = dt.datetime.now(dt.timezone.utc).date() - dt.timedelta(days=400)
    days = {day: bucket for day, bucket in days.items()
            if day == "unknown-day" or dt.date.fromisoformat(day) >= cutoff}
    state = {
        "schema": "dsh.local-advisors.billing/1",
        "updatedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
        "cursors": cursors, "days": days, "captureGaps": gaps,
        "unclassifiedRows": unclassified,
        "privacy": {"rawPrompts": False, "reasoningText": False, "toolArguments": False,
                    "sessionIds": False, "generationIds": False},
    }
    private_write(ledger_path, json.dumps(state, sort_keys=True, indent=2) + "\n")
    return billing_ledger_summary(state)


def billing_ledger_summary(state: dict[str, Any]) -> dict[str, Any]:
    models: dict[str, dict[str, Any]] = {}
    for day, day_bucket in state.get("days", {}).items():
        for source in day_bucket.get("providerModels", {}).values():
            key = f"{source['provider']}\t{source['model']}"
            target = models.setdefault(key, {
                "provider": source["provider"], "model": source["model"], "successfulRows": 0,
                "failedRows": 0,
                "generationIdValidRows": 0,
                "actualCostUsd": {"sum": 0.0, "reported": 0, "missing": 0, "reportedZero": 0},
                "failedActualCostUsd": {"sum": 0.0, "reported": 0, "missing": 0,
                                         "reportedZero": 0},
                "usage": {}, "finishReasons": {}, "workloadBands": {},
                "pricingWorkload": {"completeRows": 0, "inputTokens": 0, "outputTokens": 0,
                                    "cacheReadTokens": 0, "cacheWriteTokens": 0,
                                    "actualCostUsd": 0.0},
            })
            target["successfulRows"] += source["successfulRows"]
            target["failedRows"] += source.get("failedRows", 0)
            target["generationIdValidRows"] += source["generationIdValidRows"]
            source_workload = source.get("pricingWorkload", {})
            for name in ("completeRows", "inputTokens", "outputTokens", "cacheReadTokens",
                         "cacheWriteTokens", "actualCostUsd"):
                target["pricingWorkload"][name] += source_workload.get(name, 0)
            for name in ("sum", "reported", "missing", "reportedZero"):
                target["actualCostUsd"][name] += source["actualCostUsd"][name]
                target["failedActualCostUsd"][name] += source.get("failedActualCostUsd", {}).get(name, 0)
            for name, metric in source.get("usage", {}).items():
                add_target = target["usage"].setdefault(
                    name, {"sum": 0, "reported": 0, "missing": 0, "reportedZero": 0})
                for part in ("sum", "reported", "missing", "reportedZero"):
                    add_target[part] += metric[part]
            for finish, count in source.get("finishReasons", {}).items():
                target["finishReasons"][finish] = target["finishReasons"].get(finish, 0) + count
            for name, band in source.get("workloadBands", {}).items():
                target_band = target["workloadBands"].setdefault(name, new_workload_band())
                target_band["responses"] += band["responses"]
                target_band["promptTokens"] += band["promptTokens"]
                target_band["outputTokens"] += band["outputTokens"]
                for part in ("sum", "reported", "missing", "reportedZero"):
                    target_band["actualCostUsd"][part] += band["actualCostUsd"][part]
                    target_band["reasoningTokens"][part] += band.get("reasoningTokens", {}).get(part, 0)
                source_priced = band.get("pricingWorkload", {})
                target_priced = target_band["pricingWorkload"]
                for part in ("completeRows", "inputTokens", "outputTokens", "cacheReadTokens",
                             "cacheWriteTokens", "actualCostUsd", "reasoningTokenRows",
                             "reasoningTokens"):
                    target_priced[part] += source_priced.get(part, 0)
    for target in models.values():
        target["actualCostCoverage"] = (
            target["actualCostUsd"]["reported"] / target["successfulRows"]
            if target["successfulRows"] else 0.0)
        target["actualCostPerBilledCallUsd"] = (
            target["actualCostUsd"]["sum"] / target["actualCostUsd"]["reported"]
            if target["actualCostUsd"]["reported"] else None)
        target["totalBilledUsd"] = (target["actualCostUsd"]["sum"]
                                    + target["failedActualCostUsd"]["sum"])
        target["actualCostPerSuccessfulResponseUsd"] = (
            target["totalBilledUsd"] / target["successfulRows"]
            if target["successfulRows"] and
            target["failedActualCostUsd"]["reported"] == target["failedRows"] else None)
        for band in target["workloadBands"].values():
            total_tokens = band["promptTokens"] + band["outputTokens"]
            metric = band["actualCostUsd"]
            band["actualCostPerMillionReportedTokensUsd"] = (
                metric["sum"] * 1_000_000 / total_tokens if metric["reported"] and total_tokens else None)
            band["reasoningTokens"]["missing"] = max(
                band["reasoningTokens"]["missing"],
                band["responses"] - band["reasoningTokens"]["reported"])
            band["reasoningShareOfOutput"] = (
                band["reasoningTokens"]["sum"] / band["outputTokens"]
                if band["reasoningTokens"]["reported"] == band["responses"]
                and band["outputTokens"] else None)
            band["pricingWorkload"]["tokenCoverage"] = (
                band["pricingWorkload"]["completeRows"] / band["responses"]
                if band["responses"] else 0.0)
    return {
        "available": bool(state.get("days")), "schema": state.get("schema"),
        "capturedDays": len(state.get("days", {})),
        "captureGaps": state.get("captureGaps", 0),
        "unclassifiedRows": state.get("unclassifiedRows", 0),
        "providerModels": list(models.values()),
        "privacy": state.get("privacy", {}),
    }


def read_billing_ledger(path: Path | None) -> dict[str, Any]:
    if path is None or not path.exists():
        return {"available": False, "providerModels": [], "captureGaps": 0}
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("billing ledger must be a private user-owned file")
    state = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(state, dict) or state.get("schema") != "dsh.local-advisors.billing/1":
        raise ValueError("billing ledger schema is unsupported")
    return billing_ledger_summary(state)


def combine_generation_costs(*sources: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    combined: dict[str, dict[str, Any]] = {}
    for source in sources:
        for identifier, record in source.items():
            prior = combined.get(identifier)
            if prior is None:
                combined[identifier] = record.copy()
                continue
            same_cost = decimal(prior.get("total_cost")) == decimal(record.get("total_cost"))
            same_provider = not prior.get("provider") or not record.get("provider") \
                or prior["provider"] == record["provider"]
            same_model = not prior.get("model") or not record.get("model") \
                or prior["model"] == record["model"]
            if not (same_cost and same_provider and same_model):
                raise ValueError("local billed-cost sources disagree for one response")
            for field in ("provider", "model"):
                if not prior.get(field) and record.get(field):
                    prior[field] = record[field]
    return combined


def audit_sessions(root: Path, result_limit: int = 8192,
                   generation_costs: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    if root.exists():
        root_info = root.lstat()
        if (not stat.S_ISDIR(root_info.st_mode) or root_info.st_uid != os.getuid()
                or root_info.st_mode & 0o077):
            raise PermissionError("session root must be a private user-owned directory")
    files = sorted(root.glob("*/*/session.v4.jsonl.zstd"))
    files.extend(sorted(root.glob("*/*/session.v4.jsonl")))
    files = [path for path in files if not any(parent.is_symlink() for parent in
                                               (path, path.parent, path.parent.parent, root))
             and path.is_file() and path.stat().st_uid == os.getuid()]
    totals = analyze_events([], result_limit)
    totals["stableSessionFiles"] = 0
    totals["unstableSessionFiles"] = 0
    models: dict[str, dict[str, Any]] = {}
    counters = ("calls", "attempts", "retries", "invalidToolArgumentRetries", "compactions",
                "toolCalls", "toolResults", "toolErrors", "toolResultChars",
                "toolResultsOverLimit", "toolWallMs", "toolWallPairs", "duplicateToolCalls",
                "duplicateToolWallMs", "invalidRetryStreamMs", "invalidRetryTimedAttempts",
                "subagentChildren", "duplicateSubagentModes",
                "completedTurns", "failedTurns")
    flags = ("duplicateToolTrackingCapped", "toolTimingTrackingCapped")
    for path in files:
        try:
            current = analyze_events(read_session(path), result_limit, generation_costs)
        except UnstableSessionFile:
            totals["unstableSessionFiles"] += 1
            continue
        totals["stableSessionFiles"] += 1
        for field in counters:
            totals[field] += current[field]
        for field in flags:
            totals[field] = totals[field] or current[field]
        turn_summary = totals["costPerCompletedTurnUsd"]
        current_turn_summary = current["costPerCompletedTurnUsd"]
        for key in ("sum", "reported", "missing", "reportedZero", "eligibleTurns",
                    "incompleteTurns", "unassignedAssistantCalls"):
            turn_summary[key] += current_turn_summary[key]
        turn_summary["values"].extend(current_turn_summary["values"])
        for field in ("retryInputTokens", "retryOutputTokens", "compactedTokens"):
            for key in ("sum", "reported", "missing", "reportedZero"):
                totals[field][key] += current[field][key]
        for field, metric in current["usage"].items():
            aggregate = totals["usage"].setdefault(
                field, {"sum": 0, "reported": 0, "missing": 0, "reportedZero": 0})
            for key in ("sum", "reported", "missing", "reportedZero"):
                aggregate[key] += metric[key]
        for day, daily in current["daily"].items():
            target_day = totals["daily"].setdefault(
                day, {"calls": 0, "usage": {}, "providerModels": {}})
            target_day["calls"] += daily["calls"]
            for field, metric in daily["usage"].items():
                aggregate = target_day["usage"].setdefault(
                    field, {"sum": 0, "reported": 0, "missing": 0, "reportedZero": 0})
                for metric_key in ("sum", "reported", "missing", "reportedZero"):
                    aggregate[metric_key] += metric[metric_key]
            for key, bucket in daily["providerModels"].items():
                target = target_day["providerModels"].setdefault(
                    key, {"provider": bucket["provider"], "model": bucket["model"],
                          "calls": 0, "usage": {}})
                target["calls"] += bucket["calls"]
                for field, metric in bucket["usage"].items():
                    aggregate = target["usage"].setdefault(
                        field, {"sum": 0, "reported": 0, "missing": 0, "reportedZero": 0})
                    for metric_key in ("sum", "reported", "missing", "reportedZero"):
                        aggregate[metric_key] += metric[metric_key]
        for key, value in current["providerModels"].items():
            target = models.setdefault(key, {"provider": value["provider"], "model": value["model"],
                                             "calls": 0, "usage": {},
                                             "actualCostUsd": {"sum": 0.0, "reported": 0,
                                                               "missing": 0, "reportedZero": 0}})
            target["calls"] += value["calls"]
            for field, metric in value["usage"].items():
                aggregate = target["usage"].setdefault(
                    field, {"sum": 0, "reported": 0, "missing": 0, "reportedZero": 0})
                for metric_key in ("sum", "reported", "missing", "reportedZero"):
                    aggregate[metric_key] += metric[metric_key]
            for field in ("sum", "reported", "missing", "reportedZero"):
                target["actualCostUsd"][field] += value["actualCostUsd"][field]
    totals["sessionFiles"] = len(files)
    turn_cost = totals["costPerCompletedTurnUsd"]
    turn_cost["medianUsd"] = quantile(turn_cost["values"], 0.5)
    turn_cost["p95Usd"] = quantile(turn_cost["values"], 0.95)
    turn_cost.pop("values")
    for model in models.values():
        model["actualCostUsd"]["missing"] = max(
            model["actualCostUsd"]["missing"], model["calls"] - model["actualCostUsd"]["reported"])
    totals["providerModels"] = list(models.values())
    return totals


def quantile(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return float(ordered[round((len(ordered) - 1) * percentile)])


def read_telemetry(path: Path | None) -> dict[str, Any]:
    output: dict[str, Any] = {"available": False, "calls": 0, "auxiliaryCalls": 0,
                              "subagentCalls": 0, "successes": 0, "failures": 0, "usage": {},
                              "reasoningEffort": {}, "auxiliaryActualCostUsd": 0.0,
                              "auxiliaryBilledRows": 0, "subagentActualCostUsd": 0.0,
                              "subagentBilledRows": 0, "providerModels": {}}
    if path is None or not path.exists():
        return output
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("efficiency telemetry must be a private user-owned file")
    output["available"] = True
    for line in read_jsonl_snapshot(path, "efficiency telemetry"):
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict) or row.get("type") != "llm-call":
            continue
        output["calls"] += 1
        purpose = row.get("purpose")
        output["subagentCalls"] += purpose == "subagent"
        output["auxiliaryCalls"] += purpose not in {"chat", "subagent"}
        output["successes"] += row.get("success") is True
        output["failures"] += row.get("success") is False
        provider, model = row.get("provider"), row.get("model")
        call_usage = usage_values(row.get("usage"))
        for field, value in call_usage.items():
            add_metric(output["usage"], field, value)
        effort = row.get("reasoningEffort")
        if isinstance(effort, str):
            safe_effort = effort if effort in REASONING_EFFORTS else "other"
            output["reasoningEffort"][safe_effort] = output["reasoningEffort"].get(safe_effort, 0) + 1
        billing = row.get("billing") if isinstance(row.get("billing"), dict) else {}
        if purpose != "chat" and billing.get("source") == "openrouter-response-usage":
            auxiliary_cost = decimal(billing.get("actualUsd"))
            if auxiliary_cost is not None:
                if purpose == "subagent":
                    output["subagentActualCostUsd"] += float(auxiliary_cost)
                    output["subagentBilledRows"] += 1
                else:
                    output["auxiliaryActualCostUsd"] += float(auxiliary_cost)
                    output["auxiliaryBilledRows"] += 1
        if not isinstance(provider, str) or not isinstance(model, str):
            continue
        key = f"{provider}\t{model}"
        bucket = output["providerModels"].setdefault(
            key, {"provider": provider, "model": model, "calls": 0, "latencyMs": [],
                  "latencySampleCount": 0,
                  "actualCostUsd": {"sum": 0.0, "reported": 0, "missing": 0,
                                    "reportedZero": 0},
                  "localEstimateUsd": {"sum": 0.0, "reported": 0, "missing": 0,
                                       "reportedZero": 0},
                  "billingPairs": {"actualUsd": 0.0, "localEstimateUsd": 0.0, "count": 0},
                  "usage": {}, "reasoningEffort": {},
                  "successes": 0, "failures": 0})
        bucket["calls"] += 1
        duration = number(row.get("durationMs"))
        if duration is not None:
            bucket["latencySampleCount"] += 1
            if len(bucket["latencyMs"]) < MAX_LATENCY_SAMPLES:
                bucket["latencyMs"].append(float(duration))
            else:
                digest = hashlib.sha256(f"{key}\t{bucket['latencySampleCount']}".encode()).digest()
                slot = int.from_bytes(digest[:8], "big") % bucket["latencySampleCount"]
                if slot < MAX_LATENCY_SAMPLES:
                    bucket["latencyMs"][slot] = float(duration)
        bucket["successes"] += row.get("success") is True
        bucket["failures"] += row.get("success") is False
        for field, value in call_usage.items():
            add_metric(bucket["usage"], field, value)
        if isinstance(effort, str):
            safe_effort = effort if effort in REASONING_EFFORTS else "other"
            bucket["reasoningEffort"][safe_effort] = bucket["reasoningEffort"].get(safe_effort, 0) + 1
        pair_values: dict[str, Decimal | None] = {}
        for field in ("actualUsd", "localEstimateUsd"):
            source_ok = billing.get("source") == "openrouter-response-usage"
            amount = decimal(billing.get(field)) if field != "actualUsd" or source_ok else None
            pair_values[field] = amount
            metric = bucket["actualCostUsd" if field == "actualUsd" else "localEstimateUsd"]
            update_metric(metric, float(amount) if amount is not None else None)
        if pair_values["actualUsd"] is not None and pair_values["localEstimateUsd"] is not None:
            bucket["billingPairs"]["actualUsd"] += float(pair_values["actualUsd"])
            bucket["billingPairs"]["localEstimateUsd"] += float(pair_values["localEstimateUsd"])
            bucket["billingPairs"]["count"] += 1
    for bucket in output["providerModels"].values():
        bucket["usage"] = finish_metrics(bucket["usage"], bucket["calls"])
        latency = bucket.pop("latencyMs")
        bucket["latencyP50Ms"] = quantile(latency, 0.5)
        bucket["latencyP95Ms"] = quantile(latency, 0.95)
        bucket["latencySampled"] = bucket["latencySampleCount"] > MAX_LATENCY_SAMPLES
        pairs = bucket["billingPairs"]
        if pairs["count"]:
            bucket["billingDeltaUsd"] = pairs["actualUsd"] - pairs["localEstimateUsd"]
            bucket["billingDeltaFraction"] = abs(bucket["billingDeltaUsd"]) / max(pairs["actualUsd"], 0.000001)
        else:
            bucket["billingDeltaUsd"] = None
            bucket["billingDeltaFraction"] = None
    output["usage"] = finish_metrics(output["usage"], output["calls"])
    return output


def normalize_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request: Any, response: Any, code: int,
                         message: str, headers: Any, new_url: str) -> None:
        return None


def public_json(url: str) -> Any:
    if not url.startswith("https://openrouter.ai/"):
        raise ValueError("market requests must target OpenRouter over HTTPS")
    request = urllib.request.Request(url, headers={"User-Agent": "dsh-local-advisors/1"})
    opener = urllib.request.build_opener(NoRedirect())
    try:
        with opener.open(request, timeout=20) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except (urllib.error.URLError, TimeoutError) as error:
        raise RuntimeError("public OpenRouter market request failed") from error
    if len(raw) > MAX_RESPONSE_BYTES:
        raise RuntimeError("public OpenRouter response exceeded the size limit")
    try:
        return json.loads(raw)
    except json.JSONDecodeError as error:
        raise RuntimeError("public OpenRouter response was not valid JSON") from error


def fetch_market(model: str) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._:-]+", model):
        raise ValueError("model must be a public OpenRouter author/model identifier")
    encoded = urllib.parse.quote(model, safe="/")
    endpoints = public_json(f"https://openrouter.ai/api/v1/models/{encoded}/endpoints")
    providers = public_json("https://openrouter.ai/api/frontend/v1/public/catalog/all-providers")
    data = endpoints.get("data") if isinstance(endpoints, dict) else None
    policy_rows = providers.get("data") if isinstance(providers, dict) else None
    if not isinstance(data, dict) or not isinstance(data.get("endpoints"), list):
        raise RuntimeError("OpenRouter endpoint response did not contain endpoint records")
    if not isinstance(policy_rows, list):
        raise RuntimeError("OpenRouter provider response did not contain provider records")
    return {"schema": 1, "capturedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
            "modelId": model, "endpoints": data["endpoints"], "providers": policy_rows}


def provider_index(rows: Any) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict):
                continue
            for name in (row.get("name"), row.get("displayName")):
                if isinstance(name, str):
                    result[normalize_name(name)] = row
    return result


def cost_estimate(endpoint: dict[str, Any], input_tokens: Any, output_tokens: Any,
                  cache_read: Any, cache_write: Any, calls: int) -> Decimal | None:
    pricing = endpoint.get("pricing") if isinstance(endpoint.get("pricing"), dict) else {}
    prompt, completion = decimal(pricing.get("prompt")), decimal(pricing.get("completion"))
    values = (input_tokens, output_tokens, cache_read, cache_write)
    if prompt is None or completion is None or any(number(value) is None for value in values):
        return None
    uncached, total_out, read, write = (Decimal(str(value)) for value in values)
    read_rate = decimal(pricing.get("input_cache_read"))
    write_rate = decimal(pricing.get("input_cache_write"))
    request_rate = decimal(pricing.get("request")) or Decimal(0)
    return (uncached * prompt + read * (read_rate if read_rate is not None else prompt)
            + write * (write_rate if write_rate is not None else prompt)
            + total_out * completion + request_rate * calls)


def safe_endpoint(endpoint: dict[str, Any], policies: dict[str, dict[str, Any]]) -> list[str]:
    name = endpoint.get("provider_name")
    provider = policies.get(normalize_name(name)) if isinstance(name, str) else None
    policy = provider.get("dataPolicy") if isinstance(provider, dict) else None
    policy = policy if isinstance(policy, dict) else {}
    blockers: list[str] = []
    if policy.get("hasRecordedPolicy") is not True:
        blockers.append("provider policy record is not confirmed")
    if policy.get("training") is not False:
        blockers.append("training policy not verified disabled")
    if policy.get("trainingOpenRouter") is not False:
        blockers.append("OpenRouter training policy not verified disabled")
    if policy.get("retainsPrompts") is not False:
        blockers.append("prompt retention policy not verified disabled")
    if policy.get("verifiedZdr") is not True:
        blockers.append("verified ZDR not available")
    if provider and provider.get("isProvisional") is True:
        blockers.append("provisional provider")
    if provider and provider.get("isByokOnly") is True:
        blockers.append("BYOK-only provider")
    if endpoint.get("quantization") not in FP8_OR_BETTER:
        blockers.append("quantization is not fp8 or better")
    params = endpoint.get("supported_parameters")
    if not isinstance(params, list) or "tools" not in params:
        blockers.append("tool calling is not advertised")
    if endpoint.get("status") != 0:
        blockers.append("availability is not confirmed")
    return blockers


def provider_advice(session: dict[str, Any], telemetry: dict[str, Any],
                    market: dict[str, Any] | None, quality: dict[str, dict[str, Any]],
                    billing: dict[str, Any] | None = None) -> dict[str, Any]:
    observed = {f"{row['provider']}\t{row['model']}": row
                for row in session.get("providerModels", [])}
    billed = {f"{row['provider']}\t{row['model']}": row
              for row in (billing or {}).get("providerModels", [])}
    if market is None:
        return {"marketAvailable": False, "empiricallyQualified": [], "counterfactual": [],
                "observed": list(observed.values())}
    policies = provider_index(market.get("providers"))
    endpoint_counts: dict[str, int] = defaultdict(int)
    for candidate in market.get("endpoints", []):
        if isinstance(candidate, dict) and isinstance(candidate.get("provider_name"), str):
            endpoint_counts[candidate["provider_name"]] += 1
    standardized = {"completeRows": 0, "inputTokens": 0, "outputTokens": 0,
                    "cacheReadTokens": 0, "cacheWriteTokens": 0, "actualCostUsd": 0.0}
    for row in billed.values():
        if row.get("model") != market.get("modelId"):
            continue
        source = row.get("pricingWorkload", {})
        for name in standardized:
            standardized[name] += source.get(name, 0)
    has_standardized_workload = standardized["completeRows"] > 0
    standardized_bands: dict[str, dict[str, Any]] = {}
    for row in billed.values():
        if row.get("model") != market.get("modelId"):
            continue
        for band_name, band in row.get("workloadBands", {}).items():
            source = band.get("pricingWorkload", {})
            if source.get("completeRows", 0) <= 0:
                continue
            target = standardized_bands.setdefault(band_name, {
                "responses": 0, "completeRows": 0, "inputTokens": 0, "outputTokens": 0,
                "cacheReadTokens": 0, "cacheWriteTokens": 0, "actualCostUsd": 0.0,
                "reasoningTokenRows": 0, "reasoningTokens": 0, "observedProviders": [],
            })
            target["responses"] += band.get("responses", 0)
            for name in ("completeRows", "inputTokens", "outputTokens", "cacheReadTokens",
                         "cacheWriteTokens", "actualCostUsd", "reasoningTokenRows",
                         "reasoningTokens"):
                target[name] += source.get(name, 0)
            if row["provider"] not in target["observedProviders"]:
                target["observedProviders"].append(row["provider"])
    endpoints: list[dict[str, Any]] = []
    for endpoint in market.get("endpoints", []):
        if not isinstance(endpoint, dict) or not isinstance(endpoint.get("provider_name"), str):
            continue
        model = market.get("modelId")
        if not isinstance(model, str):
            continue
        key = f"{endpoint['provider_name']}\t{model}"
        billed_row = billed.get(key)
        workload = ({"provider": endpoint["provider_name"], "model": model,
                     "calls": billed_row["successfulRows"], "usage": billed_row["usage"]}
                    if billed_row is not None else observed.get(key))
        if workload is None:
            workload = {"provider": endpoint["provider_name"], "model": model, "calls": 0,
                        "usage": {field: {"sum": 0, "reported": 0, "missing": 0}
                                  for field in TOKEN_FIELDS}}
            for item in observed.values():
                if item["model"] != model:
                    continue
                workload["calls"] += item["calls"]
                for field in TOKEN_FIELDS:
                    src = item["usage"].get(field, {})
                    dst = workload["usage"][field]
                    for part in ("sum", "reported", "missing"):
                        dst[part] += src.get(part, 0)
        usage = {field: metric["sum"] if metric["reported"] == workload["calls"] else None
                 for field, metric in workload["usage"].items()}
        estimated = cost_estimate(endpoint, usage.get("inputTokens"), usage.get("outputTokens"),
                                  usage.get("cacheReadTokens"), usage.get("cacheWriteTokens"),
                                  workload["calls"])
        standardized_estimated = (cost_estimate(
            endpoint, standardized["inputTokens"], standardized["outputTokens"],
            standardized["cacheReadTokens"], standardized["cacheWriteTokens"],
            standardized["completeRows"]) if has_standardized_workload else None)
        band_comparisons: dict[str, dict[str, Any]] = {}
        for band_name, band in sorted(standardized_bands.items()):
            band_estimated = cost_estimate(
                endpoint, band["inputTokens"], band["outputTokens"],
                band["cacheReadTokens"], band["cacheWriteTokens"], band["completeRows"])
            if band_estimated is None:
                continue
            band_comparisons[band_name] = {
                "observedResponses": band["responses"],
                "completeBilledRows": band["completeRows"],
                "tokenCoverage": (band["completeRows"] / band["responses"]
                                  if band["responses"] else 0.0),
                "uncachedInputTokens": band["inputTokens"],
                "cacheReadTokens": band["cacheReadTokens"],
                "cacheWriteTokens": band["cacheWriteTokens"],
                "outputTokens": band["outputTokens"],
                "reasoningTokens": (band["reasoningTokens"]
                                    if band["reasoningTokenRows"] == band["completeRows"]
                                    else None),
                "observedProviders": sorted(band["observedProviders"]),
                "observedReferenceBilledCostUsd": band["actualCostUsd"],
                "observedReferenceCostPerCompleteCallUsd": band["actualCostUsd"] / band["completeRows"],
                "sameWorkloadCostUsd": float(band_estimated),
                "sameWorkloadCostPerCallUsd": float(band_estimated / band["completeRows"]),
            }
        blockers = safe_endpoint(endpoint, policies)
        if estimated is None and standardized_estimated is None:
            blockers.append("current price or token telemetry is incomplete")
        quality_row = quality.get(key, {"samples": 0, "accepted": 0, "observedAt": None})
        telemetry_row = telemetry.get("providerModels", {}).get(key, {})
        observed_row = observed.get(key, {})
        session_bill = observed_row.get("actualCostUsd", {"sum": 0, "reported": 0})
        actual_source = None
        actual = billed_row.get("actualCostUsd") if billed_row is not None else session_bill
        failed_actual = (billed_row.get("failedActualCostUsd", {"sum": 0.0, "reported": 0,
                                                                   "missing": 0})
                         if billed_row is not None else {"sum": 0.0, "reported": 0, "missing": 0})
        if billed_row is not None:
            actual_source = "incremental-local-cost-observer"
        elif session_bill.get("reported", 0):
            actual_source = "session-response-id-join"
        qualification = list(blockers)
        if workload["calls"] < 30:
            qualification.append("fewer than 30 observed calls")
        if (quality_row["samples"] < 30 or
                quality_row["accepted"] / max(1, quality_row["samples"]) < 0.95):
            qualification.append("quality evidence is below 30 samples or 95% acceptance")
        quality_date_text = quality_row.get("observedAt")
        try:
            quality_date = dt.date.fromisoformat(quality_date_text) \
                if isinstance(quality_date_text, str) else None
        except ValueError:
            quality_date = None
        if (not isinstance(quality_date, dt.date)
                or not dt.timedelta(0) <= dt.datetime.now(dt.timezone.utc).date() - quality_date
                <= dt.timedelta(days=28)):
            qualification.append("quality evidence is missing, future-dated, or older than 28 days")
        if actual.get("reported", 0) < max(1, workload["calls"] * 0.9):
            qualification.append("actual billed-cost coverage is below 90%")
        if billed_row is not None and failed_actual.get("reported", 0) < billed_row.get("failedRows", 0):
            qualification.append("billed cost for failed provider responses is incomplete")
        if telemetry_row.get("latencyP95Ms") is None:
            qualification.append("observed latency is missing")
        if (billed_row is not None or observed_row) and endpoint_counts.get(endpoint["provider_name"], 0) != 1:
            qualification.append("served endpoint is ambiguous for this provider/model")
        rate_limits = endpoint.get("rate_limits") or endpoint.get("per_request_limits")
        if rate_limits is None:
            qualification.append("rate limits are unknown")
        endpoints.append({
            "provider": endpoint["provider_name"], "model": model, "endpoint": endpoint.get("tag"),
            "quantization": endpoint.get("quantization"), "status": endpoint.get("status"),
            "contextLength": endpoint.get("context_length"),
            "maxCompletionTokens": endpoint.get("max_completion_tokens"),
            "publicUptime5m": endpoint.get("uptime_last_5m"),
            "publicUptime30m": endpoint.get("uptime_last_30m"),
            "publicUptime1d": endpoint.get("uptime_last_1d"),
            "publicLatencyLast30m": endpoint.get("latency_last_30m"),
            "publicThroughputLast30m": endpoint.get("throughput_last_30m"),
            "rateLimits": rate_limits, "rateLimitsStatus": "known" if rate_limits is not None else "unknown",
            "latencyP95Ms": telemetry_row.get("latencyP95Ms"),
            "observerElapsedP95Ms": billed_row.get("observerElapsedP95Ms") if billed_row else None,
            "quality": quality_row,
            "observedCalls": (billed_row.get("successfulRows", 0) if billed_row else observed_row.get("calls", 0)),
            "actualCostUsd": actual.get("sum") if actual.get("reported", 0) else None,
            "failedActualCostUsd": failed_actual.get("sum") if failed_actual.get("reported", 0) else None,
            "actualCostReportedCalls": actual.get("reported", 0),
            "actualCostCoverage": (actual.get("reported", 0) / workload["calls"]
                                   if workload["calls"] else 0),
            "actualCostPerObservedCallUsd": (actual.get("sum") / actual.get("reported", 1)
                                              if actual.get("reported", 0) else None),
            "actualCostPerSuccessfulResponseUsd": (
                billed_row.get("actualCostPerSuccessfulResponseUsd")
                if billed_row is not None else
                (actual.get("sum") / workload["calls"]
                 if workload["calls"] and actual.get("reported", 0) >= workload["calls"] else None)),
            "actualCostSource": actual_source,
            "counterfactualCostUsd": float(estimated) if estimated is not None else None,
            "sameWorkloadCostUsd": (float(standardized_estimated)
                                    if standardized_estimated is not None else None),
            "sameWorkloadCalls": standardized["completeRows"] if has_standardized_workload else 0,
            "workloadBandComparisons": band_comparisons,
            "pricing": endpoint.get("pricing") if isinstance(endpoint.get("pricing"), dict) else {},
            "safetyBlockers": blockers,
            "qualificationBlockers": qualification,
            "classification": "empirically-qualified" if not qualification else "counterfactual",
        })
    qualified = sorted((row for row in endpoints if row["classification"] == "empirically-qualified"),
                       key=lambda row: (row["actualCostPerObservedCallUsd"], row["provider"]))
    counterfactual = sorted((row for row in endpoints if not row["safetyBlockers"]
                             and row["counterfactualCostUsd"] is not None),
                            key=lambda row: (row["counterfactualCostUsd"], row["provider"]))
    price_comparisons = sorted((row for row in endpoints if row["sameWorkloadCostUsd"] is not None),
                               key=lambda row: (row["sameWorkloadCostUsd"], row["provider"]))
    price_comparisons_by_band: dict[str, list[dict[str, Any]]] = {}
    for band_name in standardized_bands:
        band_rows = [row for row in endpoints if band_name in row["workloadBandComparisons"]]
        band_rows.sort(key=lambda row: (
            row["workloadBandComparisons"][band_name]["sameWorkloadCostUsd"], row["provider"]))
        if band_rows:
            price_comparisons_by_band[band_name] = band_rows
    return {"marketAvailable": True, "marketCapturedAt": market.get("capturedAt"),
            "modelId": market.get("modelId"), "empiricallyQualified": qualified,
            "counterfactual": counterfactual, "priceComparisons": price_comparisons,
            "standardizedWorkload": (standardized if has_standardized_workload else None),
            "standardizedWorkloadBands": standardized_bands,
            "priceComparisonsByWorkloadBand": price_comparisons_by_band,
            "allEndpoints": endpoints}


def compare_markets(previous: dict[str, Any] | None, current: dict[str, Any] | None,
                    change_fraction: float) -> list[dict[str, Any]]:
    if previous is None or current is None or previous.get("modelId") != current.get("modelId"):
        return []
    def endpoint_map(snapshot: dict[str, Any]) -> dict[tuple[str, str, str], dict[str, Any]]:
        return {(str(row.get("provider_name")), str(row.get("tag")), str(row.get("quantization"))): row
                for row in snapshot.get("endpoints", []) if isinstance(row, dict)}
    before, after = endpoint_map(previous), endpoint_map(current)
    policies = provider_index(current.get("providers"))
    changes: list[dict[str, Any]] = []
    for key, row in after.items():
        prior = before.get(key)
        if prior is None:
            blockers = safe_endpoint(row, policies)
            pricing = row.get("pricing") if isinstance(row.get("pricing"), dict) else {}
            rate_limits = row.get("rate_limits") or row.get("per_request_limits")
            if not blockers and rate_limits is not None and decimal(pricing.get("prompt")) is not None \
                    and decimal(pricing.get("completion")) is not None:
                changes.append({"kind": "new-suitable-endpoint", "provider": row.get("provider_name"),
                                "endpoint": row.get("tag"), "quantization": row.get("quantization")})
            continue
        old = prior.get("pricing") if isinstance(prior.get("pricing"), dict) else {}
        new = row.get("pricing") if isinstance(row.get("pricing"), dict) else {}
        suitable = not safe_endpoint(row, policies)
        for field in ("prompt", "completion", "input_cache_read", "input_cache_write", "request"):
            old_price, new_price = decimal(old.get(field)), decimal(new.get(field))
            if old_price is None or new_price is None or old_price == new_price:
                continue
            fraction = abs(new_price - old_price) / max(old_price, Decimal("0.000000000001"))
            if suitable and fraction >= Decimal(str(change_fraction)):
                changes.append({"kind": "price-change", "provider": row.get("provider_name"),
                                "endpoint": row.get("tag"), "field": field,
                                "oldRateUsd": str(old_price), "newRateUsd": str(new_price),
                                "changeFraction": float(fraction)})
    return changes


def compare_qualified_rankings(previous: dict[str, Any], current: dict[str, Any]) -> list[dict[str, Any]]:
    def ranked(advice: dict[str, Any]) -> dict[str, tuple[int, dict[str, Any]]]:
        rows = advice.get("empiricallyQualified", [])
        return {"\t".join(str(row.get(field, "")) for field in
                           ("provider", "model", "endpoint", "quantization")): (index, row)
                for index, row in enumerate(rows, 1)}

    before, after = ranked(previous), ranked(current)
    changes: list[dict[str, Any]] = []
    for key in before.keys() - after.keys():
        rank, row = before[key]
        changes.append({"kind": "qualified-provider-removed", "provider": row["provider"],
                        "model": row["model"], "endpoint": row.get("endpoint"),
                        "previousRank": rank, "currentRank": None})
    for key in after.keys() - before.keys():
        rank, row = after[key]
        changes.append({"kind": "qualified-provider-added", "provider": row["provider"],
                        "model": row["model"], "endpoint": row.get("endpoint"),
                        "previousRank": None, "currentRank": rank})
    for key in before.keys() & after.keys():
        old_rank, old_row = before[key]
        new_rank, new_row = after[key]
        if old_rank == new_rank:
            continue
        changes.append({"kind": "qualified-ranking-change", "provider": new_row["provider"],
                        "model": new_row["model"], "endpoint": new_row.get("endpoint"),
                        "previousRank": old_rank, "currentRank": new_rank,
                        "previousActualCostPerObservedCallUsd": old_row["actualCostPerObservedCallUsd"],
                        "currentActualCostPerObservedCallUsd": new_row["actualCostPerObservedCallUsd"]})
    return sorted(changes, key=lambda row: (row["currentRank"] or 10000, row["provider"]))


def rolling_windows(audit: dict[str, Any], now: dt.date | None = None) -> dict[str, Any]:
    today = now or dt.datetime.now(dt.timezone.utc).date()
    last_day = today - dt.timedelta(days=1)
    windows = {
        "recent7": (last_day - dt.timedelta(days=6), last_day),
        "prior7": (last_day - dt.timedelta(days=13), last_day - dt.timedelta(days=7)),
        "last28": (last_day - dt.timedelta(days=27), last_day),
    }
    output: dict[str, Any] = {}
    for name, (start, end) in windows.items():
        calls = 0
        prompt_tokens = {"sum": 0, "reported": 0, "missing": 0}
        cache_tokens = {"sum": 0, "reported": 0, "missing": 0}
        cache_complete = True
        provider_models: dict[str, dict[str, Any]] = {}
        for day, values in audit.get("daily", {}).items():
            date = dt.date.fromisoformat(day)
            if not start <= date <= end:
                continue
            calls += values["calls"]
            uncached = values["usage"].get("inputTokens", {"sum": 0, "reported": 0})
            read = values["usage"].get("cacheReadTokens", {"sum": 0, "reported": 0})
            write = values["usage"].get("cacheWriteTokens", {"sum": 0, "reported": 0})
            complete = all(metric.get("reported", 0) == values["calls"]
                           for metric in (uncached, read, write))
            if complete:
                prompt_tokens["sum"] += uncached["sum"] + read["sum"] + write["sum"]
                prompt_tokens["reported"] += values["calls"]
                cache_tokens["sum"] += read["sum"]
                cache_tokens["reported"] += values["calls"]
            else:
                cache_complete = False
                prompt_tokens["missing"] += values["calls"]
                cache_tokens["missing"] += values["calls"]
            for key, bucket in values["providerModels"].items():
                target = provider_models.setdefault(
                    key, {"provider": bucket["provider"], "model": bucket["model"], "calls": 0,
                          "promptTokens": {"sum": 0, "reported": 0, "missing": 0},
                          "cacheReadTokens": {"sum": 0, "reported": 0, "missing": 0}})
                target["calls"] += bucket["calls"]
                model_uncached = bucket["usage"].get("inputTokens", {"sum": 0, "reported": 0})
                model_read = bucket["usage"].get("cacheReadTokens", {"sum": 0, "reported": 0})
                model_write = bucket["usage"].get("cacheWriteTokens", {"sum": 0, "reported": 0})
                model_complete = all(metric.get("reported", 0) == bucket["calls"]
                                     for metric in (model_uncached, model_read, model_write))
                target["cacheComplete"] = target.get("cacheComplete", True) and model_complete
                if model_complete:
                    target["promptTokens"]["sum"] += (model_uncached["sum"] + model_read["sum"]
                                                        + model_write["sum"])
                    target["promptTokens"]["reported"] += bucket["calls"]
                    target["cacheReadTokens"]["sum"] += model_read["sum"]
                    target["cacheReadTokens"]["reported"] += bucket["calls"]
                else:
                    target["promptTokens"]["missing"] += bucket["calls"]
                    target["cacheReadTokens"]["missing"] += bucket["calls"]
        output[name] = {
            "start": start.isoformat(), "end": end.isoformat(), "calls": calls,
            "promptTokens": prompt_tokens, "cacheReadTokens": cache_tokens,
            "cacheHitRate": (cache_tokens["sum"] / prompt_tokens["sum"]
                             if cache_complete and prompt_tokens["reported"] > 0
                             and prompt_tokens["sum"] > 0 else None),
            "providerModels": provider_models,
        }
    return output


def cache_savings_estimate(windows: dict[str, Any], market: dict[str, Any] | None) -> float | None:
    recent, prior = windows["recent7"], windows["prior7"]
    index = provider_index(market.get("providers")) if market else {}
    endpoint_rows = market.get("endpoints", []) if market else []
    endpoint_counts: dict[str, int] = defaultdict(int)
    for row in endpoint_rows:
        if isinstance(row, dict) and isinstance(row.get("provider_name"), str):
            endpoint_counts[row["provider_name"]] += 1
    dollars = Decimal(0)
    priced = False
    for endpoint in endpoint_rows:
        if not isinstance(endpoint, dict) or not isinstance(endpoint.get("provider_name"), str):
            continue
        if safe_endpoint(endpoint, index):
            continue
        if endpoint_counts[endpoint["provider_name"]] != 1:
            continue
        key = f"{endpoint['provider_name']}\t{market.get('modelId')}"
        current = recent["providerModels"].get(key)
        previous = prior["providerModels"].get(key)
        if current is None or previous is None:
            continue
        current_input = current["promptTokens"]
        current_cache = current["cacheReadTokens"]
        previous_input = previous["promptTokens"]
        previous_cache = previous["cacheReadTokens"]
        if not (current.get("cacheComplete") is True
                and previous.get("cacheComplete") is True
                and current_input["reported"] == current["calls"]
                and current_input["reported"] == current_cache["reported"]
                and previous_input["reported"] == previous["calls"]
                and previous_input["reported"] == previous_cache["reported"]
                and current_input["sum"] > 0 and previous_input["sum"] > 0):
            continue
        previous_rate = previous_cache["sum"] / previous_input["sum"]
        extra_cached = max(0.0, current_input["sum"] * previous_rate - current_cache["sum"])
        pricing = endpoint.get("pricing") if isinstance(endpoint.get("pricing"), dict) else {}
        prompt = decimal(pricing.get("prompt"))
        cache_read = decimal(pricing.get("input_cache_read"))
        if prompt is None:
            continue
        rate = max(Decimal(0), prompt - (cache_read if cache_read is not None else prompt))
        dollars += Decimal(str(extra_cached)) * rate
        priced = True
    return float(dollars) if priced else None


def recommendations(audit: dict[str, Any], telemetry: dict[str, Any],
                    market: dict[str, Any] | None) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    windows = rolling_windows(audit)
    recent, prior = windows["recent7"], windows["prior7"]
    if (recent["calls"] >= 100 and prior["calls"] >= 100
            and recent["cacheHitRate"] is not None and prior["cacheHitRate"] is not None
            and prior["cacheHitRate"] - recent["cacheHitRate"] >= 0.05):
        items.append({"id": "cache-hit-rate-decline", "priority": "high",
                      "evidence": "two adjacent seven-day windows with at least 100 calls each",
                      "recentRate": recent["cacheHitRate"], "priorRate": prior["cacheHitRate"],
                      "counterfactualSavingsUsd": cache_savings_estimate(windows, market),
                      "effort": "low", "qualityRisk": "low; diagnosis only, no route changes"})
    invalid = audit["invalidToolArgumentRetries"]
    if invalid:
        items.append({"id": "invalid-tool-argument-retries", "priority": "high",
                      "evidence": "durable retry events", "count": invalid,
                      "retryInputTokens": audit["retryInputTokens"]["sum"],
                      "retryOutputTokens": audit["retryOutputTokens"]["sum"],
                      "measuredFailedAttemptStreamMs": audit["invalidRetryStreamMs"],
                      "actualCostUsd": None, "effort": "low",
                      "qualityRisk": "low when bounded recovery remains enabled"})
    duplicate = audit["duplicateToolCalls"]
    if duplicate:
        items.append({"id": "repeated-identical-tool-calls", "priority": "medium",
                      "evidence": "exact arguments compared in memory; no arguments persisted",
                      "count": duplicate, "upperBoundToolWallMs": audit["duplicateToolWallMs"],
                      "effort": "medium", "qualityRisk": "high; repeated intent may be valid"})
    repeated_agents = audit["duplicateSubagentModes"]
    if repeated_agents:
        items.append({"id": "repeated-subagent-modes", "priority": "review",
                      "evidence": "same mode launched more than once in a session; task overlap is unknown",
                      "count": repeated_agents, "avoidableTokens": None, "actualCostUsd": None,
                      "effort": "medium", "qualityRisk": "high; parallel work may be intentional"})
    large = audit["toolResultsOverLimit"]
    if large:
        items.append({"id": "large-tool-results", "priority": "medium",
                      "evidence": "local character count only", "count": large,
                      "resultCharacters": audit["toolResultChars"], "avoidableTokens": None,
                      "effort": "medium", "qualityRisk": "medium; truncation may hide evidence"})
    if audit["compactions"]:
        items.append({"id": "context-compaction", "priority": "low",
                      "evidence": "durable compaction summary events", "count": audit["compactions"],
                      "shadowedTokens": audit["compactedTokens"]["sum"], "avoidableTokens": None,
                      "effort": "medium", "qualityRisk": "high; compacted content may be necessary"})
    if telemetry.get("auxiliaryCalls", 0):
        items.append({"id": "auxiliary-model-requests", "priority": "review",
                      "evidence": "local call-purpose metadata", "count": telemetry["auxiliaryCalls"],
                      "actualCostUsd": (telemetry["auxiliaryActualCostUsd"]
                                        if telemetry.get("auxiliaryBilledRows") else None),
                      "billedRows": telemetry.get("auxiliaryBilledRows", 0), "effort": "low",
                      "qualityRisk": "medium; auxiliary outputs may be product-critical"})
    if telemetry.get("subagentCalls", 0):
        items.append({"id": "subagent-model-calls", "priority": "review",
                      "evidence": "local call-purpose metadata", "count": telemetry["subagentCalls"],
                      "actualCostUsd": (telemetry["subagentActualCostUsd"]
                                        if telemetry.get("subagentBilledRows") else None),
                      "billedRows": telemetry.get("subagentBilledRows", 0), "effort": "medium",
                      "qualityRisk": "high; delegated work may improve results"})
    usage = telemetry.get("usage", {})
    reasoning = usage.get("reasoningTokens", {})
    output = usage.get("outputTokens", {})
    if (reasoning.get("reported", 0) >= 30 and output.get("reported", 0) >= 30
            and output.get("sum", 0) > 0
            and reasoning.get("sum", 0) / output["sum"] >= 0.25):
        items.append({"id": "reasoning-token-share", "priority": "review",
                      "evidence": "local usage metadata; reasoning remains part of output billing",
                      "reasoningTokens": reasoning["sum"], "outputTokens": output["sum"],
                      "share": reasoning["sum"] / output["sum"], "actualCostUsd": None,
                      "effort": "medium", "qualityRisk": "high; reducing reasoning may lower result quality"})
    for row in telemetry.get("providerModels", {}).values():
        delta = row.get("billingDeltaFraction")
        if delta is not None and delta >= 0.05:
            items.append({"id": "actual-vs-local-tariff", "priority": "high",
                          "evidence": "OpenRouter response cost compared with the local estimate",
                          "provider": row["provider"], "model": row["model"],
                          "actualCostUsd": row["actualCostUsd"]["sum"],
                          "localEstimateUsd": row["localEstimateUsd"]["sum"],
                          "deltaUsd": row["billingDeltaUsd"], "deltaFraction": delta,
                          "effort": "low", "qualityRisk": "none; telemetry correction only"})
    items.sort(key=lambda item: ({"high": 0, "medium": 1, "low": 2, "review": 3}.get(item["priority"], 4),
                                 -float(item.get("actualCostUsd") or item.get("counterfactualSavingsUsd") or 0)))
    return items


def private_directory(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("advisor output directory must be private and user-owned")


def private_write(path: Path, text: str) -> None:
    private_directory(path.parent)
    if path.exists() or path.is_symlink():
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError("existing advisor output must be a private regular file")
    descriptor, temporary = tempfile.mkstemp(prefix=".advisor-", dir=path.parent)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            output.write(text)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def deduplicate_alerts(alerts: list[dict[str, Any]], state_path: Path,
                       quiet_hours: int, now: dt.datetime) -> list[dict[str, Any]]:
    state: dict[str, Any] = {"seen": {}}
    if state_path.exists():
        try:
            stored = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(stored, dict) and isinstance(stored.get("seen"), dict):
                state = stored
        except (OSError, json.JSONDecodeError):
            pass
    seen = state["seen"]
    emitted: list[dict[str, Any]] = []
    for alert in alerts:
        fingerprint = hashlib.sha256(json.dumps(alert, sort_keys=True,
                                                  separators=(",", ":")).encode()).hexdigest()
        prior = seen.get(fingerprint)
        try:
            prior_time = dt.datetime.fromisoformat(prior) if isinstance(prior, str) else None
        except ValueError:
            prior_time = None
        if prior_time is None or (now - prior_time).total_seconds() >= quiet_hours * 3600:
            emitted.append(alert)
            seen[fingerprint] = now.isoformat()
    cutoff = now - dt.timedelta(days=45)
    retained: dict[str, str] = {}
    for key, value in seen.items():
        try:
            if isinstance(value, str) and dt.datetime.fromisoformat(value) >= cutoff:
                retained[key] = value
        except ValueError:
            continue
    private_write(state_path, json.dumps({"seen": retained}, sort_keys=True, indent=2) + "\n")
    return emitted


def load_json(path: Path | None) -> dict[str, Any] | None:
    if path is None or not path.exists():
        return None
    if path.is_dir():
        endpoints_path = path / "or_endpoints.json"
        providers_path = path / "all_providers.json"
        if not endpoints_path.is_file() or not providers_path.is_file():
            raise ValueError("provider economics directory must contain public endpoint and provider snapshots")
        endpoints = json.loads(endpoints_path.read_text(encoding="utf-8"))
        providers = json.loads(providers_path.read_text(encoding="utf-8"))
        data = endpoints.get("data") if isinstance(endpoints, dict) else None
        policy_rows = providers.get("data") if isinstance(providers, dict) else None
        if not isinstance(data, dict) or not isinstance(data.get("endpoints"), list) \
                or not isinstance(data.get("id"), str) or not isinstance(policy_rows, list):
            raise ValueError("provider economics directory contains unsupported public snapshots")
        return {"schema": 1, "capturedAt": "source snapshot date unavailable",
                "modelId": data.get("id"), "endpoints": data["endpoints"], "providers": policy_rows}
    value = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(value, dict) or value.get("schema") != 1
            or not isinstance(value.get("modelId"), str)
            or not isinstance(value.get("endpoints"), list)
            or not isinstance(value.get("providers"), list)):
        raise ValueError("snapshot schema is unsupported")
    return value


def quality_index(path: Path | None) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    if path is None or not path.exists():
        return result
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("quality evidence must be a private user-owned file")
    for line in read_jsonl_snapshot(path, "quality evidence"):
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict):
            continue
        model, provider = row.get("model"), row.get("provider")
        samples, accepted = row.get("samples"), row.get("accepted")
        observed_at = row.get("observedAt")
        if (isinstance(model, str) and isinstance(provider, str) and isinstance(samples, int)
                and not isinstance(samples, bool) and isinstance(accepted, int)
                and not isinstance(accepted, bool) and 0 <= accepted <= samples
                and isinstance(observed_at, str)):
            try:
                observed_date = dt.date.fromisoformat(observed_at)
            except ValueError as error:
                raise ValueError("quality evidence has an invalid observedAt date") from error
            key = f"{provider}\t{model}"
            if key in result:
                raise ValueError("quality evidence contains duplicate provider/model rows")
            result[key] = {"samples": samples, "accepted": accepted,
                           "observedAt": observed_date.isoformat()}
    return result


def markdown(report: dict[str, Any]) -> str:
    lines = ["# DSH local analysis", "", f"Generated: {report['generatedAt']}", "",
             "Aggregate local metadata only: no prompt, reasoning text, tool arguments, session IDs, or generation IDs are stored or sent.", "",
             f"Selected module: {report['module']}"]
    advisor = report.get("providerAdvisor")
    if isinstance(advisor, dict):
        lines.extend(["", "## Provider Advisor", "",
                      f"Market snapshot: {advisor.get('marketCapturedAt', 'not supplied')}", "",
                      "Qualified endpoints require verified privacy policy, observed billing and latency, plus at least 30 coarse quality outcomes with 95% acceptance.", ""])
        if advisor.get("empiricallyQualified"):
            lines.extend(["| Rank | Provider | Model | Actual cost/call (USD) | Billed total (USD) | Cost source | Calls |",
                          "|---:|---|---|---:|---:|---|---:|"])
            for rank, row in enumerate(advisor["empiricallyQualified"], 1):
                lines.append(f"| {rank} | {row['provider']} | {row['model']} | {row['actualCostPerObservedCallUsd']:.6f} | {row['actualCostUsd']:.6f} | {row['actualCostSource']} | {row['observedCalls']} |")
        else:
            lines.append("No endpoint currently meets the empirical qualification requirements.")
        lines.extend(["", "### Counterfactual candidates", ""])
        for row in advisor.get("counterfactual", [])[:10]:
            lines.append(f"- {row['provider']} / {row['endpoint']}: modeled ${row['counterfactualCostUsd']:.6f} for the observed token mix; rate limits {row['rateLimitsStatus']}; quality and live performance are unqualified.")
        if not advisor.get("counterfactual"):
            lines.append("No complete security-eligible endpoint cost estimate is available.")
        if advisor.get("priceComparisons"):
            workload = advisor.get("standardizedWorkload") or {}
            lines.extend(["", "### Same-workload price comparison", "",
                          f"Price-only estimates use {workload.get('completeRows', 0)} locally billed responses with complete token and bill fields. The same token mix is applied to every listed endpoint; this does not establish equal cache behavior, quality, policy qualification, or live performance.", "",
                          "| Provider | Endpoint | Estimated cost for same workload (USD) | Actual calls observed | Security blockers |",
                          "|---|---|---:|---:|---|"])
            for row in advisor["priceComparisons"]:
                blockers = ", ".join(row["safetyBlockers"]) or "none"
                lines.append(f"| {row['provider']} | {row.get('endpoint') or 'unknown'} | {row['sameWorkloadCostUsd']:.6f} | {row['observedCalls']} | {blockers} |")
            if advisor.get("priceComparisonsByWorkloadBand"):
                lines.extend(["", "### Same-workload cost by request-size band", "",
                              "Each band uses complete token and billed-cost fields. The observed reference bill comes from the listed provider mix; endpoint estimates remain price-only counterfactuals.", "",
                              "| Band | Candidate provider | Endpoint | Complete billed responses | Observed reference providers | Reference USD/response | Estimated USD/response | Security blockers |",
                              "|---|---|---|---:|---|---:|---:|---|"])
                for band_name, rows in sorted(advisor["priceComparisonsByWorkloadBand"].items()):
                    for row in rows[:5]:
                        band = row["workloadBandComparisons"][band_name]
                        blockers = ", ".join(row["safetyBlockers"]) or "none"
                        references = ", ".join(band["observedProviders"]) or "unknown"
                        lines.append(f"| {band_name} | {row['provider']} | {row.get('endpoint') or 'unknown'} | {band['completeBilledRows']} | {references} | {band['observedReferenceCostPerCompleteCallUsd']:.6f} | {band['sameWorkloadCostPerCallUsd']:.6f} | {blockers} |")
    billing = report.get("billingLedger")
    if isinstance(billing, dict):
        lines.extend(["", "## Incremental billed cost ledger", ""])
        lines.append(f"Captured UTC days: {billing.get('capturedDays', 0)}; capture gaps: {billing.get('captureGaps', 0)}; unclassified responses: {billing.get('unclassifiedRows', 0)}.")
        if billing.get("providerModels"):
            lines.extend(["", "| Provider | Model | Successful responses | Successful cost rows | Coverage | Successful billed (USD) | Failed responses | Failed cost rows | Failed billed (USD) | All known billed (USD) | Mean billed call (USD) |",
                          "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"])
            for row in billing["providerModels"]:
                mean = row.get("actualCostPerBilledCallUsd")
                mean_text = f"{mean:.6f}" if mean is not None else "unavailable"
                failed_metric = row.get("failedActualCostUsd", {})
                failed_text = (f"{failed_metric.get('sum', 0.0):.6f}"
                               if failed_metric.get("reported", 0) == row.get("failedRows", 0)
                               else "unavailable")
                lines.append(f"| {row['provider']} | {row['model']} | {row['successfulRows']} | {row['actualCostUsd']['reported']} | {row['actualCostCoverage']:.1%} | {row['actualCostUsd']['sum']:.6f} | {row.get('failedRows', 0)} | {failed_metric.get('reported', 0)} | {failed_text} | {row.get('totalBilledUsd', row['actualCostUsd']['sum']):.6f} | {mean_text} |")
            lines.extend(["", "### Standardized request-size bands", "",
                          "| Provider / model | Prompt/output band | Responses | Billed total (USD) | Actual USD per million reported prompt + output tokens |",
                          "|---|---|---:|---:|---:|"])
            for row in billing["providerModels"]:
                for band_name, band in sorted(row.get("workloadBands", {}).items()):
                    normalized = band.get("actualCostPerMillionReportedTokensUsd")
                    if normalized is not None:
                        lines.append(f"| {row['provider']} / {row['model']} | {band_name} | {band['responses']} | {band['actualCostUsd']['sum']:.6f} | {normalized:.6f} |")
        else:
            lines.append("No billed provider responses have been captured yet.")
        lines.append("The token-normalized figures are workload-size comparisons. They do not establish equal task quality or provider qualification.")
    audit = report.get("efficiencyAuditor")
    if isinstance(audit, dict):
        lines.extend(["", "## Efficiency Auditor", "",
                      f"Session files: {audit.get('stableSessionFiles', audit.get('sessionFiles', 0))} stable of {audit.get('sessionFiles', 0)}; unstable during read: {audit.get('unstableSessionFiles', 0)}; calls: {audit.get('calls', 0)}; retries: {audit.get('retries', 0)}; invalid-argument recovery: {audit.get('invalidToolArgumentRetries', 0)}; compactions: {audit.get('compactions', 0)}.", "",
                      "Every token metric reports both the number of records with values and the number with missing values; an explicit zero remains reported.", "",
                      "### Recommendations", ""])
        task_cost = audit.get("costPerCompletedTurnUsd", {})
        if task_cost.get("eligibleTurns"):
            lines.insert(-1, f"Cost per fully attributable completed assistant turn: {task_cost['eligibleTurns']} turns, mean ${task_cost['sum'] / task_cost['eligibleTurns']:.6f}, p50 ${task_cost['medianUsd']:.6f}, p95 ${task_cost['p95Usd']:.6f}; {task_cost['incompleteTurns']} completed turns had missing billed cost or an unattributed attempt/compaction.")
        else:
            lines.insert(-1, f"Cost per completed assistant turn: unavailable; {task_cost.get('incompleteTurns', 0)} completed turns were not fully attributable from retained actual-bill metadata.")
        if audit.get("duplicateToolTrackingCapped") or audit.get("toolTimingTrackingCapped"):
            lines.append("Per-session duplicate-signature or tool-timing tracking reached its 10,000-record cap; the affected count is incomplete.")
            lines.append("")
        if report["recommendations"]:
            for item in report["recommendations"]:
                details = ", ".join(f"{key}={value}" for key, value in item.items()
                                    if key not in {"id", "priority", "evidence", "effort", "qualityRisk"})
                lines.append(f"- **{item['priority']} · {item['id']}** — {item['evidence']}; {details}; effort {item['effort']}; quality risk {item['qualityRisk']}.")
        else:
            lines.append("No thresholded recommendation was generated.")
    if advisor is not None:
        lines.extend(["", "## Market changes", ""])
        if report["marketChanges"]:
            for item in report["marketChanges"]:
                lines.append(f"- {item['kind']}: {item.get('provider')} / {item.get('endpoint')} {item.get('field', '')}.")
        else:
            lines.append("No material market changes were detected.")
    return "\n".join(lines) + "\n"


def run_analysis(args: argparse.Namespace) -> int:
    run_provider = args.module in {"all", "provider-advisor"}
    run_efficiency = args.module in {"all", "efficiency-auditor"}
    observer_costs, rolling_billing = read_cost_observer_data(args.cost_observer)
    generation_costs = combine_generation_costs(
        read_generation_costs(args.generations), observer_costs)
    audit = audit_sessions(args.sessions_root, args.tool_result_char_threshold, generation_costs)
    ledger_path = args.cost_ledger or args.output_dir / "billing-ledger.json"
    billing = read_billing_ledger(ledger_path)
    if args.cost_observer and args.cost_observer.exists():
        billing = capture_cost_ledger(args.cost_observer, ledger_path)
    if not billing.get("available") and rolling_billing.get("available"):
        billing = rolling_billing
    telemetry = read_telemetry(args.telemetry)
    market = load_json(args.market) if run_provider else None
    previous = load_json(args.previous_market) if run_provider else None
    quality = quality_index(args.quality) if run_provider else {}
    advice = provider_advice(audit, telemetry, market, quality, billing) if run_provider else None
    changes = compare_markets(previous, market, args.price_change_fraction) if run_provider else []
    if (run_provider and advice is not None and previous is not None and market is not None
            and previous.get("modelId") == market.get("modelId")):
        previous_advice = provider_advice(audit, telemetry, previous, quality)
        changes.extend(compare_qualified_rankings(previous_advice, advice))
    suggestions = recommendations(audit, telemetry, market) if run_efficiency else []
    changes.sort(key=lambda item: (item.get("kind", ""), item.get("provider", ""),
                                   item.get("endpoint", ""), item.get("field", "")))
    alerts = [{"kind": "market-change", **item} for item in changes]
    if billing.get("captureGaps", 0):
        alerts.append({"kind": "billing-capture-gap", "captureGaps": billing["captureGaps"]})
    alerts.extend({"kind": "billing-divergence", **item} for item in suggestions
                  if item["id"] == "actual-vs-local-tariff")
    emitted = deduplicate_alerts(alerts, args.output_dir / "alert-state.json", args.quiet_hours,
                                 dt.datetime.now(dt.timezone.utc))
    report = {
        "schema": SCHEMA,
        "module": args.module,
        "generatedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
        "inputs": {"sessionRootReadOnly": True, "telemetryAvailable": telemetry["available"],
                   "generationMetadataAvailable": bool(generation_costs),
                   "costObserverAvailable": rolling_billing["available"],
                   "billingLedgerAvailable": billing.get("available") is True,
                   "marketAvailable": market is not None,
                   "qualityEvidenceAvailable": bool(args.quality and args.quality.exists())},
        "billingLedger": billing,
        "rollingCostObserver": rolling_billing,
        "providerAdvisor": advice,
        "efficiencyAuditor": audit if run_efficiency else None,
        "efficiencyTelemetry": telemetry if run_efficiency else None,
        "marketChanges": changes,
        "newAlerts": emitted,
        "rollingWindows": rolling_windows(audit) if run_efficiency else None,
        "recommendations": suggestions,
        "limitations": [
            "Actual billed cost comes only from local response metadata; local tariff estimates never replace an actual bill.",
            "No session identifiers or generation identifiers are retained or sent externally.",
            "The incremental ledger stores UTC-day/provider/model aggregates, token counts, workload bands, and local file cursors only.",
            "Counterfactual cost does not establish quality, availability, rate-limit, or privacy qualification.",
            "Duplicate tool signatures and repeated subagent modes are review signals, not safe autonomous changes.",
        ],
    }
    private_write(args.output_dir / "report.json", json.dumps(report, sort_keys=True, indent=2) + "\n")
    private_write(args.output_dir / "report.md", markdown(report))
    if emitted:
        print(f"DSH local advisors: {len(emitted)} new alert(s); report: {args.output_dir / 'report.md'}")
        return 3
    print(f"DSH local advisors: no new alerts; report: {args.output_dir / 'report.md'}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    fetch = commands.add_parser("fetch-market", help="read public OpenRouter data; no inference")
    fetch.add_argument("--model", required=True, help="public OpenRouter author/model identifier")
    fetch.add_argument("--out", type=Path, required=True)
    capture = commands.add_parser("capture-costs", help="incrementally aggregate local response bills")
    capture.add_argument("--cost-observer", type=Path,
                         default=Path.home() / ".local/state/dsh-cost-observer/logs")
    capture.add_argument("--output", type=Path,
                         default=DEFAULT_STATE / "billing-ledger.json")
    analyze = commands.add_parser("analyze", help="analyze local DSH metadata")
    analyze.add_argument("--sessions-root", type=Path, default=Path.home() / ".dsh/sessions")
    analyze.add_argument("--telemetry", type=Path,
                         default=Path.home() / ".local/state/dsh-efficiency/telemetry.jsonl")
    analyze.add_argument("--generations", type=Path,
                         help="optional already-local PR #2 generations.jsonl; IDs stay in memory")
    analyze.add_argument("--cost-observer", type=Path,
                         help="optional already-local Phase 2 OpenRouter response log or directory")
    analyze.add_argument("--cost-ledger", type=Path,
                         help="private incremental aggregate ledger; defaults under --output-dir")
    analyze.add_argument("--market", type=Path)
    analyze.add_argument("--module", choices=("all", "provider-advisor", "efficiency-auditor"),
                         default="all", help="run both analyzers or one report module")
    analyze.add_argument("--previous-market", type=Path)
    analyze.add_argument("--quality", type=Path,
                         help="aggregate JSONL with model, provider, samples, accepted; no task text")
    analyze.add_argument("--output-dir", type=Path, default=DEFAULT_STATE)
    analyze.add_argument("--quiet-hours", type=int, default=168)
    analyze.add_argument("--price-change-fraction", type=float, default=0.05)
    analyze.add_argument("--tool-result-char-threshold", type=int, default=8192)
    args = parser.parse_args(argv)
    if args.command == "fetch-market":
        snapshot = fetch_market(args.model)
        private_write(args.out, json.dumps(snapshot, sort_keys=True, indent=2) + "\n")
        print(f"Saved public market snapshot for {args.model} to {args.out}")
        return 0
    if args.command == "capture-costs":
        summary = capture_cost_ledger(args.cost_observer, args.output)
        print(f"Captured local billing aggregates: {sum(row['actualCostUsd']['reported'] for row in summary['providerModels'])} priced responses across {len(summary['providerModels'])} provider/model groups; gaps: {summary['captureGaps']}.")
        return 0
    if args.quiet_hours < 0 or args.tool_result_char_threshold < 0:
        parser.error("thresholds must be nonnegative")
    if not 0 <= args.price_change_fraction <= 1:
        parser.error("price change threshold must be between zero and one")
    return run_analysis(args)


if __name__ == "__main__":
    raise SystemExit(main())
