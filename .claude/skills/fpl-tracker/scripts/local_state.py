"""Local facts for the project tracker, the things the dashboard can't know by itself:
the tracker's address (from .env), uncommitted and unpushed work, validation jobs still running,
and the next FPL deadline (cached bootstrap; one public request only if the cache is old).

Run from the repo root: .venv/bin/python .claude/skills/fpl-tracker/scripts/local_state.py
Prints markdown. Never prints anything else from .env.
"""

from __future__ import annotations

import contextlib
import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import UTC, datetime
from pathlib import Path

import requests

ROOT = Path.cwd()
BOOTSTRAP_URL = "https://fantasy.premierleague.com/api/bootstrap-static/"


def sh(*cmd: str) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=30, cwd=ROOT).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def tracker_slug() -> str | None:
    env = ROOT / ".env"
    if not env.exists():
        return None
    for line in env.read_text().splitlines():
        if line.startswith("FPL_TRACKER_ARTIFACT="):
            return line.split("=", 1)[1].strip() or None
    return None


def git_state() -> list[str]:
    out = []
    branch = sh("git", "branch", "--show-current").strip()
    last = sh("git", "log", "-1", "--format=%h %s").strip()
    out.append(f"- Branch `{branch}`, last commit `{last}`")
    ahead = sh("git", "rev-list", "--count", "@{u}..HEAD").strip()
    if ahead and ahead != "0":
        out.append(f"- **{ahead} commit(s) not pushed**")
    status = [line for line in sh("git", "status", "--porcelain").splitlines() if line.strip()]
    if status:
        changed = [s[3:] for s in status if not s.startswith("??")]
        new = [s[3:] for s in status if s.startswith("??")]
        out.append(f"- **Uncommitted:** {len(changed)} changed, {len(new)} new")
        for f in changed + new:
            out.append(f"  - `{f}`")
    else:
        out.append("- Working tree clean")
    return out


def running_jobs() -> list[str]:
    out = []
    pattern = r"backtest|e_rebuild|fpl_agent\.validation|fit_opponent|components\.py"
    for line in sh("pgrep", "-fl", "python").splitlines():
        if re.search(pattern, line):
            pid, _, cmd = line.partition(" ")
            script = next((p for p in cmd.split() if p.endswith(".py")), cmd)
            out.append(f"- Running (pid {pid}): `{Path(script).name}`")
    # The latest line of each review log, so a finished job shows its result.
    for log in sorted(ROOT.glob("data/cache/validation/**/*.log"), key=lambda p: p.stat().st_mtime)[
        -4:
    ]:
        lines = [x for x in log.read_text(errors="replace").splitlines() if x.strip()]
        when = datetime.fromtimestamp(log.stat().st_mtime, UTC).strftime("%d %b %H:%M UTC")
        if lines:
            out.append(f"- Log `{log.relative_to(ROOT)}` ({when}): {lines[-1][:140]}")
    return out or ["- No validation jobs running"]


def next_deadline() -> str:
    """From the cached bootstrap (deadlines rarely move); FPL itself only when the cache is over a
    week old or missing, with a hard time limit (the API can stall)."""
    cached = ROOT / "data/cache/bootstrap.json"
    age_days = (
        (datetime.now().timestamp() - cached.stat().st_mtime) / 86400 if cached.exists() else None
    )
    events, source = None, ""
    if age_days is None or age_days > 7:
        pool = ThreadPoolExecutor(max_workers=1)
        call = pool.submit(
            lambda: requests.get(
                BOOTSTRAP_URL, headers={"User-Agent": "fpl-agent"}, timeout=(5, 10)
            )
        )
        with contextlib.suppress(FutureTimeout, requests.RequestException, ValueError, KeyError):
            events, source = call.result(timeout=15).json()["events"], "FPL"
        pool.shutdown(wait=False, cancel_futures=True)
    if events is None:
        if age_days is None:
            return "- Next deadline: unknown (FPL unreachable, no cached bootstrap)"
        events = json.loads(cached.read_text())["events"]
        source = f"cached bootstrap, {age_days:.0f} day(s) old"
    now = datetime.now(UTC)
    for e in events:
        deadline = datetime.fromisoformat(e["deadline_time"].replace("Z", "+00:00"))
        if deadline > now:
            hours = (deadline - now).total_seconds() / 3600
            when = f"{deadline:%a %d %b %H:%M} UTC"
            return f"- Next deadline: GW{e['id']} {when}, in {hours:.0f} h ({source})"
    return f"- No deadline left this season ({source})"


def latest_decision() -> str:
    doc = ROOT / "docs/decisions.md"
    ids = (
        [int(m) for m in re.findall(r"^## D(\d+)\.", doc.read_text(), re.M)] if doc.exists() else []
    )
    return f"- Latest decision in `docs/decisions.md`: D{max(ids)}" if ids else ""


def main() -> None:
    slug = tracker_slug()
    print("## Local state\n")
    print(
        f"- Tracker artifact: `{slug}`"
        if slug
        else "- Tracker artifact: NOT SET (add FPL_TRACKER_ARTIFACT to .env)"
    )
    print(next_deadline())
    print(latest_decision())
    print("\n### Git\n")
    print("\n".join(git_state()))
    print("\n### Jobs\n")
    print("\n".join(running_jobs()))


if __name__ == "__main__":
    main()
