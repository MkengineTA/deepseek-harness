#!/usr/bin/env python3
"""Run local DSH advisor jobs with a minimal environment."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
ADVISOR = ROOT / "dsh_advisors.py"
HOME = Path.home()
STATE = HOME / ".local/state/dsh-local-advisors"
SESSIONS = HOME / ".dsh/sessions"
TELEMETRY = HOME / ".local/state/dsh-efficiency/telemetry.jsonl"
COST_OBSERVER = HOME / ".local/state/dsh-cost-observer/logs"
MODEL = "deepseek/deepseek-v4.1-flash-1214"
PATH = "/usr/bin:/bin"


def minimal_environment() -> dict[str, str]:
    environment = {"HOME": str(HOME), "PATH": PATH, "PYTHONDONTWRITEBYTECODE": "1"}
    for key in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "DISPLAY", "WAYLAND_DISPLAY"):
        value = os.environ.get(key)
        if value:
            environment[key] = value
    return environment


def run_market() -> int:
    sys.path.insert(0, str(ROOT))
    import dsh_advisors as advisor

    advisor.private_directory(STATE)
    current = STATE / "market-current.json"
    previous = STATE / "market-previous.json"
    pending = STATE / "market-next.json"
    command = [sys.executable, str(ADVISOR), "fetch-market", "--model", MODEL,
               "--out", str(pending)]
    result = subprocess.run(command, cwd=ROOT, env=minimal_environment(), check=False)
    if result.returncode != 0:
        pending.unlink(missing_ok=True)
        return result.returncode
    if current.exists():
        advisor.private_write(previous, current.read_text(encoding="utf-8"))
    advisor.private_write(current, pending.read_text(encoding="utf-8"))
    pending.unlink(missing_ok=True)
    print("DSH public market snapshot refreshed.")
    return 0


def notify_new_alerts(report_path: Path) -> None:
    try:
        report: dict[str, Any] = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        print("DSH local report could not be opened for notification.", file=sys.stderr)
        return
    alerts = report.get("newAlerts")
    if not isinstance(alerts, list) or not alerts:
        return
    notify = shutil.which("notify-send", path=PATH)
    if notify is None:
        print("New DSH advisor findings are available in the local report.", file=sys.stderr)
        return
    result = subprocess.run(
        [notify, "--app-name=DSH local advisors", "--expire-time=10000",
         "DSH local advisor update",
         "New provider or efficiency findings are ready for local review."],
        env=minimal_environment(), check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if result.returncode != 0:
        print("New DSH advisor findings are stored in the local report; desktop notification was unavailable.",
              file=sys.stderr)


def run_audit() -> int:
    command = [sys.executable, str(ADVISOR), "analyze",
               "--sessions-root", str(SESSIONS), "--telemetry", str(TELEMETRY),
               "--cost-observer", str(COST_OBSERVER), "--cost-ledger",
               str(STATE / "billing-ledger.json"), "--output-dir", str(STATE)]
    market = STATE / "market-current.json"
    previous = STATE / "market-previous.json"
    if market.exists():
        command.extend(("--market", str(market)))
    if previous.exists():
        command.extend(("--previous-market", str(previous)))
    result = subprocess.run(command, cwd=ROOT, env=minimal_environment(), check=False)
    if result.returncode not in {0, 3}:
        return result.returncode
    notify_new_alerts(STATE / "report.json")
    return 0


def main() -> int:
    if sys.argv[1:] == ["market"]:
        return run_market()
    if sys.argv[1:] == ["audit"]:
        return run_audit()
    print("usage: run-monitor.py audit|market", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
