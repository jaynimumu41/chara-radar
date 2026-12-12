"""Preflight checks for the daily Codex agent verification automation."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[1]
LOG_DIR = ROOT / "scraper" / "logs"
LAST_UPDATED_JSON = ROOT / "data" / "last_updated.json"
TODAY_UPDATES_JSON = ROOT / "data" / "today_updates.json"
EVENTS_JSON = ROOT / "data" / "events.json"
HEALTH_JSON = ROOT / "data" / "health.json"
TW = timezone(timedelta(hours=8))
SCRAPE_START = re.compile(r"^\ufeff?=+ START [^\r\n]+ =+[ \t]*$", re.MULTILINE)


def fail(message: str, errors: list[str]) -> None:
    errors.append(message)
    print(f"ERROR {message}")


def run_git(args: list[str]) -> tuple[int, str]:
    cmd = ["git", "-c", f"safe.directory={ROOT.as_posix()}", "-C", str(ROOT), *args]
    proc = subprocess.run(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    return proc.returncode, proc.stdout.strip()


def parse_iso(value: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def parse_date(value: str):
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def latest_run_exit_codes(log_text: str) -> tuple[str | None, str | None]:
    latest = SCRAPE_START.split(log_text)[-1]
    scrape_exits = re.findall(r"^SCRAPE EXIT CODE:[ \t]*(-?\d+)\b", latest, re.MULTILINE)
    daily_exits = re.findall(r"^DAILY EXIT CODE:[ \t]*(-?\d+)\b", latest, re.MULTILINE)
    return (scrape_exits[-1] if scrape_exits else None, daily_exits[-1] if daily_exits else None)


def wait_for_daily_log(path: Path, wait_seconds: int) -> tuple[str | None, str | None] | None:
    deadline = time.monotonic() + wait_seconds
    while True:
        try:
            exits = latest_run_exit_codes(path.read_text(encoding="utf-8-sig", errors="replace"))
        except FileNotFoundError:
            exits = None
        remaining = deadline - time.monotonic()
        if (exits and exits[1] is not None) or remaining <= 0:
            return exits
        time.sleep(min(15, remaining))


def main() -> int:
    parser = argparse.ArgumentParser(description="Check whether daily scrape finished before agent verification.")
    parser.add_argument("--min-hour", type=int, default=16, help="Minimum local hour expected in last_updated.json.")
    parser.add_argument("--allow-dirty", action="store_true", help="Do not fail on a dirty git worktree.")
    parser.add_argument("--wait-seconds", type=int, default=0,
                        help="Wait up to this many seconds for today's latest daily scrape to finish.")
    args = parser.parse_args()
    if args.wait_seconds < 0:
        parser.error("--wait-seconds must be nonnegative")

    errors: list[str] = []
    now = datetime.now(TW)
    today = now.strftime("%Y-%m-%d")
    print(f"preflight date={today} now={now.strftime('%H:%M:%S %z')} wait_seconds={args.wait_seconds}", flush=True)
    scrape_log = LOG_DIR / f"scrape-{today}.log"
    exit_codes = wait_for_daily_log(scrape_log, args.wait_seconds)

    if not LAST_UPDATED_JSON.exists():
        fail("data/last_updated.json is missing", errors)
    else:
        try:
            updated_raw = json.loads(LAST_UPDATED_JSON.read_text(encoding="utf-8-sig")).get("updatedAt", "")
            updated = parse_iso(updated_raw)
            if not updated:
                fail(f"data/last_updated.json updatedAt is invalid: {updated_raw!r}", errors)
            else:
                updated_tw = updated.astimezone(TW) if updated.tzinfo else updated.replace(tzinfo=TW)
                print(f"last_updated={updated_tw.isoformat()}")
                if updated_tw.date() != now.date():
                    fail(f"last_updated is not today: {updated_tw.date().isoformat()}", errors)
                if updated_tw.hour < args.min_hour:
                    fail(f"last_updated is before {args.min_hour}:00 local time", errors)
        except Exception as exc:
            fail(f"cannot read data/last_updated.json: {exc}", errors)

    if not TODAY_UPDATES_JSON.exists():
        fail("data/today_updates.json is missing", errors)
    else:
        try:
            updates = json.loads(TODAY_UPDATES_JSON.read_text(encoding="utf-8-sig"))
            update_date_raw = updates.get("date", "")
            baseline_date_raw = updates.get("baselineDate", "")
            update_date = parse_date(update_date_raw)
            baseline_date = parse_date(baseline_date_raw)
            print(f"today_updates date={update_date_raw} baseline={baseline_date_raw}")
            if update_date != now.date():
                fail(f"today_updates date is not today: {update_date_raw}", errors)
            if not baseline_date:
                fail(f"today_updates baselineDate is invalid: {baseline_date_raw!r}", errors)
            elif update_date and baseline_date >= update_date:
                fail(
                    "today_updates baselineDate is not earlier than date: "
                    f"{baseline_date_raw} >= {update_date_raw}",
                    errors,
                )
        except Exception as exc:
            fail(f"cannot read data/today_updates.json: {exc}", errors)

    if not HEALTH_JSON.exists():
        fail("data/health.json is missing", errors)
    else:
        try:
            health = json.loads(HEALTH_JSON.read_text(encoding="utf-8-sig"))
            status = health.get("status", "")
            data_date = health.get("dataDate", "")
            metrics = health.get("metrics", {})
            event_count = len(json.loads(EVENTS_JSON.read_text(encoding="utf-8-sig")))
            print(
                "health "
                f"status={status} data_date={data_date} "
                f"events={metrics.get('eventCount')} "
                f"pending={metrics.get('pendingArticleCount')} "
                f"failures={metrics.get('extractionFailureCount')} "
                f"rss_failures={metrics.get('rssSourceFailureCount', 0)} "
                f"key_rotations={metrics.get('keyRotationCount')}"
            )
            if status not in {"healthy", "limited"}:
                fail(f"health status is invalid: {status!r}", errors)
            if data_date != today:
                fail(f"health dataDate is not today: {data_date}", errors)
            if metrics.get("eventCount") != event_count:
                fail(
                    "health eventCount does not match events.json: "
                    f"{metrics.get('eventCount')} != {event_count}",
                    errors,
                )
            checks = health.get("checks", {})
            if any(checks.get(name) != "ok" for name in ("scrape", "smoke", "similarity", "lint")):
                fail("health checks are incomplete", errors)
        except Exception as exc:
            fail(f"cannot read data/health.json: {exc}", errors)

    if exit_codes is None:
        fail(f"today scrape log is missing: {scrape_log}", errors)
    else:
        scrape_exit, daily_exit = exit_codes
        if scrape_exit is None:
            fail("today scrape log has no SCRAPE EXIT CODE", errors)
        elif scrape_exit != "0":
            fail(f"latest scrape exit code is {scrape_exit}", errors)
        else:
            print("scrape_exit_code=0")
        if daily_exit is None:
            fail("today scrape log has no DAILY EXIT CODE", errors)
        elif daily_exit != "0":
            fail(f"latest daily exit code is {daily_exit}", errors)
        else:
            print("daily_exit_code=0")

    code, branch = run_git(["branch", "--show-current"])
    if code != 0:
        fail(f"git branch check failed: {branch}", errors)
    elif branch != "main":
        fail(f"current branch is {branch!r}, expected 'main'", errors)
    else:
        print("branch=main")

    code, status = run_git(["status", "--short"])
    if code != 0:
        fail(f"git status failed: {status}", errors)
    elif status and not args.allow_dirty:
        fail("git worktree is dirty before agent verification", errors)
        print(status)
    else:
        print("worktree=clean" if not status else "worktree=dirty_allowed")

    print(f"preflight: {len(errors)} error(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
