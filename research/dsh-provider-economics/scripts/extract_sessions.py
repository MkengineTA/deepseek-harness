#!/usr/bin/env python3
"""Extract privacy-preserving telemetry from local DSH session logs.

Reads every ``session.v4.jsonl.zstd`` under ``--sessions-root`` and writes
metadata-only JSONL records. Prompt, response, reasoning, tool-argument and
title text are never written. Session ids, project paths and child ids are
replaced by stable local labels unless the caller explicitly asks for raw ids.

The output is local analysis material. Do not commit it: only the aggregate
artifacts under ``data/`` are intended for the repository.
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import glob
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

GEN_RE = re.compile(r"^gen-(\d+)-")
STATUS_RE = re.compile(r"(\d{3}):\s*(\{.*\})", re.S)

# Coarse, documented keyword heuristic. The title itself is never stored.
CLASS_KEYWORDS = {
    "research": (
        "research", "analy", "study", "investigat", "evaluate", "benchmark",
        "compar", "report", "recherche", "analyse", "untersuch", "studie",
        "vergleich", "bericht", "explore", "assess",
    ),
    "review": (
        "review", "audit", "check", "prüf", "begutacht", "inspect", "verify",
        "validate", "coverage",
    ),
    "engineering": (
        "implement", "fix", "build", "refactor", "feature", "bug", "patch",
        "code", "test", "deploy", "migrat", "add ", "update", "create", "write",
        "develop", "entwickl", "implementier", "beheb", "baue", "teste",
        "migrier", "aktualisier", "erstell", "repair", "harden", "install",
        "configure",
    ),
}


def _iso(ms: int | None) -> str | None:
    if ms is None:
        return None
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).isoformat()


def _usage(value: object) -> dict[str, int] | None:
    if not isinstance(value, dict):
        return None
    out: dict[str, int] = {}
    for key in (
        "inputTokens", "outputTokens", "totalTokens", "cacheReadTokens",
        "cacheWriteTokens", "reasoningTokens", "reasoningTokensReported",
    ):
        item = value.get(key)
        if isinstance(item, (int, float)) and item >= 0:
            out[key] = int(item)
    return out or None


def _error_metadata(message: object) -> tuple[int | None, dict[str, object]]:
    """Return (http status, metadata) from a provider error string.

    Only provider error metadata is returned; the human-readable message can
    contain private tool arguments and is never persisted.
    """
    if not isinstance(message, str):
        return None, {}
    match = STATUS_RE.search(message)
    if not match:
        return None, {}
    status = int(match.group(1))
    try:
        payload = json.loads(match.group(2))
    except Exception:
        return status, {}
    metadata = payload.get("metadata", {}) if isinstance(payload, dict) else {}
    if not isinstance(metadata, dict):
        return status, {}
    return status, {
        "provider": metadata.get("provider_name"),
        "limit_source": metadata.get("limit_source"),
        "is_byok": metadata.get("is_byok"),
        "remedy": metadata.get("remedy_hint"),
    }


def _stream_summary(stream: object) -> tuple[int | None, int | None, dict | None, str | None, str | None]:
    """Return first/last chunk time, usage, finish kind and finish error code."""
    times: list[int] = []
    usage: dict | None = None
    finish_kind: str | None = None
    finish_code: str | None = None
    for item in stream or []:
        if not isinstance(item, dict) or item.get("type") != "chunk":
            continue
        time = item.get("time")
        if isinstance(time, (int, float)):
            times.append(int(time))
        chunk = item.get("chunk") or {}
        if not isinstance(chunk, dict):
            continue
        if chunk.get("type") == "usage":
            usage = _usage(chunk.get("usage"))
        elif chunk.get("type") == "finish":
            reason = chunk.get("reason") or {}
            if isinstance(reason, dict):
                finish_kind = reason.get("kind")
                failure = reason.get("failure") or {}
                if isinstance(failure, dict):
                    finish_code = failure.get("code")
    if not times:
        return None, None, usage, finish_kind, finish_code
    return min(times), max(times), usage, finish_kind, finish_code


def _classify(title: str, tools: dict[str, int], workspace_changes: int) -> str:
    text = title.lower()
    scores = {
        key: sum(1 for word in words if word in text)
        for key, words in CLASS_KEYWORDS.items()
    }
    edits = sum(tools.get(name, 0) for name in ("apply_patch", "write", "edit", "create"))
    web = sum(tools.get(name, 0) for name in ("web_search", "web_fetch"))
    reads = sum(tools.get(name, 0) for name in ("read", "grep", "glob"))
    if edits and workspace_changes:
        scores["engineering"] += 2
    if web:
        scores["research"] += 1
    if reads and not edits:
        scores["review"] += 1
    if not any(scores.values()):
        return "other"
    return max(scores, key=lambda key: scores[key])


def _parse(path: str) -> dict:
    session_id = os.path.basename(os.path.dirname(path))
    project_dir = os.path.basename(os.path.dirname(os.path.dirname(path)))
    record: dict[str, object] = {
        "raw_session_id": session_id,
        "raw_project_dir": project_dir,
        "event_counts": {},
        "tool_names": {},
        "calls": [],
        "attempts": [],
        "retries": [],
        "compactions": [],
        "turn_ends": [],
        "subagent_children": [],
        "header": None,
        "title": "",
    }
    step_start: dict[tuple[object, object], int] = {}
    counts: collections.Counter[str] = collections.Counter()
    first_time = last_time = None
    try:
        raw = subprocess.run(["zstd", "-dc", path], capture_output=True, check=True).stdout
    except Exception as exc:  # noqa: BLE001 - one bad file must not abort the corpus
        record["parse_error"] = f"zstd: {type(exc).__name__}"
        return record
    for line in raw.decode("utf-8", "replace").splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except Exception:
            record["parse_error"] = "invalid-json-line"
            continue
        kind = event.get("type")
        counts[kind] += 1
        time = event.get("time")
        if isinstance(time, (int, float)):
            time = int(time)
            first_time = time if first_time is None else min(first_time, time)
            last_time = time if last_time is None else max(last_time, time)
        data = event.get("data") or {}
        seq = event.get("seq")
        if kind == "session":
            source = data if isinstance(data, dict) and data else event
            record["header"] = {
                key: source.get(key)
                for key in ("version", "isSeeded", "delegationDepth", "agentPreset")
            }
        elif kind == "step/start":
            step_start[(data.get("turn"), data.get("step"))] = time
        elif kind == "user/message":
            counts["user/message"] += 1
        elif kind == "tool/call":
            name = data.get("name")
            if isinstance(name, str):
                tools = record["tool_names"]
                tools[name] = tools.get(name, 0) + 1
        elif kind == "assistant/message":
            usage = _usage(data.get("usage"))
            source = (data.get("message") or {}).get("source") or {}
            replay = source.get("replayState") or {}
            response = replay.get("response") or {}
            first, last, stream_usage, finish_kind, finish_code = _stream_summary(data.get("stream"))
            response_id = response.get("responseId")
            generation_ts = None
            if isinstance(response_id, str):
                match = GEN_RE.match(response_id)
                if match:
                    generation_ts = int(match.group(1)) * 1000
            content = (data.get("message") or {}).get("content") or []
            record["calls"].append({
                "seq": seq,
                "time": time,
                "time_iso": _iso(time),
                "turn": data.get("turn"),
                "step": data.get("step"),
                "step_start_time": step_start.get((data.get("turn"), data.get("step"))),
                "provider": source.get("provider") or response.get("provider"),
                "model": source.get("model") or response.get("model"),
                "response_model": response.get("responseModel"),
                "response_id": response_id,
                "response_api": response.get("api"),
                "stop_reason": response.get("stopReason"),
                "usage": usage,
                "stream_usage": stream_usage,
                "first_chunk_time": first,
                "last_chunk_time": last,
                "gen_ts": generation_ts,
                "tool_calls": sum(1 for item in content if isinstance(item, dict) and item.get("type") == "tool-call"),
                "reasoning_blocks": sum(1 for item in content if isinstance(item, dict) and item.get("type") == "reasoning"),
                "text_blocks": sum(1 for item in content if isinstance(item, dict) and item.get("type") == "text"),
                "finish_kind": finish_kind,
                "finish_code": finish_code,
            })
        elif kind == "assistant/attempt":
            first, last, stream_usage, finish_kind, finish_code = _stream_summary(data.get("stream"))
            failure = {}
            for item in data.get("stream") or []:
                if isinstance(item, dict) and item.get("type") == "chunk":
                    chunk = item.get("chunk") or {}
                    if isinstance(chunk, dict) and chunk.get("type") == "finish":
                        reason = chunk.get("reason") or {}
                        if isinstance(reason, dict):
                            failure = reason.get("failure") or {}
            message = failure.get("message") if isinstance(failure, dict) else None
            status, metadata = _error_metadata(message)
            record["attempts"].append({
                "seq": seq,
                "time": time,
                "time_iso": _iso(time),
                "turn": data.get("turn"),
                "step": data.get("step"),
                "step_start_time": step_start.get((data.get("turn"), data.get("step"))),
                "usage": stream_usage,
                "first_chunk_time": first,
                "last_chunk_time": last,
                "failure_code": finish_code or (failure.get("code") if isinstance(failure, dict) else None),
                "http_status": status,
                "error_provider": metadata.get("provider"),
                "error_limit_source": metadata.get("limit_source"),
                "error_is_byok": metadata.get("is_byok"),
                "error_remedy": metadata.get("remedy"),
                "finish_kind": finish_kind,
            })
        elif kind == "llm/retry":
            failure = data.get("failure") or {}
            status, metadata = _error_metadata(failure.get("message"))
            record["retries"].append({
                "seq": seq,
                "time": time,
                "time_iso": _iso(time),
                "turn": data.get("turn"),
                "step": data.get("step"),
                "provider": data.get("provider"),
                "retry": data.get("retry"),
                "max_retries": data.get("maxRetries"),
                "delay_ms": data.get("delayMs"),
                "failure_code": failure.get("code"),
                "http_status": status,
                "error_provider": metadata.get("provider"),
                "error_limit_source": metadata.get("limit_source"),
                "error_is_byok": metadata.get("is_byok"),
                "error_remedy": metadata.get("remedy"),
            })
        elif kind == "compaction/summary":
            record["compactions"].append({
                "seq": seq,
                "time": time,
                "time_iso": _iso(time),
                "provider": data.get("provider"),
                "model": data.get("model"),
                "usage": _usage(data.get("usage")),
                "max_tokens": data.get("maxTokens"),
                "shadowed_token_count": data.get("shadowedTokenCount"),
            })
        elif kind == "workspace/changes":
            counts["workspace/changes"] += 1
        elif kind == "subagent/catalog":
            record["subagent_children"].append({
                "child_id": data.get("childId"),
                "child_created_at": data.get("childCreatedAt"),
                "mode": data.get("mode"),
            })
        elif kind == "session/title":
            title = data.get("title")
            if isinstance(title, str):
                record["title"] = title
        elif kind == "turn/end":
            reason = data.get("reason") or {}
            error = reason.get("error") or {}
            status, metadata = _error_metadata(error.get("message"))
            record["turn_ends"].append({
                "time": time,
                "time_iso": _iso(time),
                "turn": data.get("turn"),
                "kind": reason.get("kind"),
                "http_status": status,
                "error_provider": metadata.get("provider"),
                "error_limit_source": metadata.get("limit_source"),
            })
    record["event_counts"] = dict(counts)
    record["first_time"] = first_time
    record["last_time"] = last_time
    record["first_time_iso"] = _iso(first_time)
    record["last_time_iso"] = _iso(last_time)
    record["duration_ms"] = (last_time - first_time) if first_time is not None and last_time is not None else None
    header = record.get("header") or {}
    record["role"] = (
        "orchestrator" if record["subagent_children"]
        else "implementer" if (header.get("delegationDepth") or 0) > 0
        else "solo"
    )
    record["workload_class_hint"] = _classify(record["title"], record["tool_names"], counts["workspace/changes"])
    record["title"] = ""  # never persist the title
    return record


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sessions-root", default=os.path.expanduser("~/.dsh/sessions"))
    parser.add_argument("--out", required=True)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument(
        "--include-generation-ids", action="store_true",
        help="keep OpenRouter response ids (private; needed for generation enrichment)",
    )
    parser.add_argument(
        "--project-map", help="write label-to-project mapping to this private file",
    )
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    files = sorted(glob.glob(os.path.join(args.sessions_root, "*", "*", "session.v4.jsonl.zstd")))
    print(f"session files: {len(files)}", file=sys.stderr)
    sessions: list[dict] = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for index, session in enumerate(pool.map(_parse, files), 1):
            sessions.append(session)
            if index % 10 == 0:
                print(f"parsed {index}/{len(files)}", file=sys.stderr)
    sessions.sort(key=lambda item: item.get("first_time") or 0)
    project_labels: dict[str, str] = {}
    for session in sessions:
        project = session.pop("raw_project_dir", "")
        if project not in project_labels:
            project_labels[project] = f"P{len(project_labels) + 1:02d}"
        session["project_label"] = project_labels[project]
    for index, session in enumerate(sessions, 1):
        session["session_label"] = f"S{index:03d}"
        session.pop("raw_session_id", None)
        session.pop("title", None)
        for child in session.get("subagent_children", []):
            child.pop("child_id", None)
        for call in session["calls"]:
            call["session_label"] = session["session_label"]
            if not args.include_generation_ids:
                call.pop("response_id", None)
            call.pop("stream_usage", None)
        for row in session["attempts"] + session["retries"] + session["compactions"] + session["turn_ends"]:
            row["session_label"] = session["session_label"]
    with open(out / "sessions.jsonl", "w") as handle:
        for session in sessions:
            handle.write(json.dumps(session, ensure_ascii=False) + "\n")
    for name in ("calls", "attempts", "retries", "compactions", "turn_ends"):
        with open(out / f"{name}.jsonl", "w") as handle:
            for session in sessions:
                for row in session[name]:
                    handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    if args.project_map:
        with open(args.project_map, "w") as handle:
            json.dump(project_labels, handle, indent=1)
    print(f"wrote {len(sessions)} sessions to {out}", file=sys.stderr)


if __name__ == "__main__":
    main()
