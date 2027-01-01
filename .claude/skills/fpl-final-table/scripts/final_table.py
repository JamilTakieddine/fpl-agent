"""Official H2H results and league table for a gameweek FPL has finalised. Read-only.

Everything shown is FPL's own data: the H2H match scores, the league table, and each manager's
picks for the bench subs FPL made, their chip and any transfer hit. Nothing is recomputed. Refuses
(exit 2) if FPL hasn't finalised the gameweek, because then FPL's numbers are still moving: use
the fpl-live-table skill instead.

Usage (repo root): .venv/bin/python .claude/skills/fpl-final-table/scripts/final_table.py [GW]
  default GW: the latest gameweek FPL has finalised. Reads FPL_ENTRY_ID and FPL_H2H_LEAGUE_ID from
  .env. Prints markdown.
"""

from __future__ import annotations

import sys
import time
from typing import Any

import requests

from fpl_agent.config import load_settings

API = "https://fantasy.premierleague.com/api"
CHIPS = {"bboost": "Bench Boost", "3xc": "Triple Captain", "freehit": "Free Hit"}
CHIPS["wildcard"] = "Wildcard"


def chip_and_hit(chip: str | None, hit: int) -> str:
    parts = [CHIPS.get(chip, chip)] if chip else []
    return " · ".join(parts + ([f"−{hit}"] if hit else [])) or "–"


session = requests.Session()
session.headers["User-Agent"] = "fpl-agent"


def get(path: str) -> Any:
    for attempt in range(4):
        r = session.get(f"{API}/{path}", timeout=30)
        if r.ok and r.text.lstrip().startswith(("{", "[")):
            return r.json()
        time.sleep(3 * (attempt + 1))  # FPL answers HTML while it updates
    raise SystemExit(f"FPL didn't answer {path} ({r.status_code}); try again in a few minutes.")


def main() -> int:
    settings = load_settings()
    if settings.h2h_league_id is None:
        raise SystemExit("Set FPL_H2H_LEAGUE_ID in .env first.")
    league = settings.h2h_league_id
    raw = get("bootstrap-static/")
    final = [e["id"] for e in raw["events"] if e["finished"] and e["data_checked"]]
    gw = int(sys.argv[1]) if len(sys.argv) > 1 else (final[-1] if final else 0)
    if gw not in final:
        print(f"FPL hasn't finalised GW{gw} yet: use the fpl-live-table skill for live scores.")
        return 2
    name = {p["id"]: p["web_name"] for p in raw["elements"]}
    ev = next(e for e in raw["events"] if e["id"] == gw)

    matches = get(f"leagues-h2h-matches/league/{league}/?event={gw}")["results"]
    rows = []
    for m in matches:
        for side in ("entry_1", "entry_2"):
            entry = m[f"{side}_entry"]
            if entry is None:
                rows.append(("AVERAGE", m[f"{side}_points"], "–", "FPL's final average", False))
                continue
            time.sleep(1)  # polite: one picks request per manager
            h = get(f"entry/{entry}/event/{gw}/picks/")
            subs = ", ".join(
                f"{name[s['element_out']]} → {name[s['element_in']]}" for s in h["automatic_subs"]
            )
            chip = h["active_chip"]
            hit = h["entry_history"]["event_transfers_cost"]
            extra = chip_and_hit(chip, hit)
            rows.append(
                (
                    m[f"{side}_name"],
                    m[f"{side}_points"],
                    subs or "none",
                    extra,
                    entry == settings.entry_id,
                )
            )

    average = ev["average_entry_score"]
    print(f"## GW{gw} final scores (FPL's official data; FPL average {average})\n")
    print("| Team | Score | Bench subs FPL made | Chip / hit |")
    print("|---|---|---|---|")
    for team, pts, subs, extra, you in sorted(rows, key=lambda r: -r[1]):
        print(f"| {team}{' (you)' if you else ''} | {pts} | {subs} | {extra} |")

    print(f"\n## GW{gw} results\n")
    print("| Home | | | Away |")
    print("|---|---|---|---|")
    for m in matches:
        a, b = m["entry_1_points"], m["entry_2_points"]
        na = f"**{m['entry_1_name']}**" if a > b else m["entry_1_name"]
        nb = f"**{m['entry_2_name']}**" if b > a else m["entry_2_name"]
        sa = f"**{a}**" if a > b else str(a)
        sb = f"**{b}**" if b > a else str(b)
        print(f"| {na} | {sa} | {sb} | {nb} |")

    standings = get(f"leagues-h2h/{league}/standings/")["standings"]["results"]
    counted = max(r["matches_played"] for r in standings)
    print(f"\n## Table (FPL's official, after GW{counted})\n")
    if counted != gw:
        print(f"> FPL's table now counts GW{counted}, not just GW{gw}: it shows today's table.\n")
    print("| # | Team | W-D-L | Pts | Points scored |")
    print("|---|---|---|---|---|")
    for r in standings:
        you = " (you)" if r["entry"] == settings.entry_id else ""
        print(
            f"| {r['rank']} | {r['entry_name']}{you} | {r['matches_won']}-{r['matches_drawn']}-"
            f"{r['matches_lost']} | {r['total']} | {r['points_for']} |"
        )
    print("\nTies on league points are broken by points scored.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
