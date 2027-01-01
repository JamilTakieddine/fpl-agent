"""Live H2H scores and league table for a gameweek FPL hasn't finalised yet. Read-only.

FPL's own team totals lag during a gameweek (bench subs are applied only at the end, totals update
in batches), so every team is scored here from FPL's live player points with the agent's own
rules engine (fpl_agent/optimize/rules.py): bench subs in bench order with a legal formation, the
goalkeeper swap, vice-captain cover, Bench Boost / Triple Captain, transfer hits.

- Bonus: where FPL hasn't added a match's bonus yet, it is worked out from BPS with FPL's tie rules
  (provisional, as FPL's app shows it).
- Matches still to play: a starter whose match isn't over is never subbed off, and a bench player
  whose match isn't over can't come on yet. The report says how many players are still to play.
- AVERAGE: FPL's running average lags badly (GW17 read 42 mid-week, 60 final), so a match against
  AVERAGE is only called when the final average is clear: FPL's figure once the gameweek is
  finished, otherwise an estimate (ownership x points x AVERAGE_SCALE, D49; about +/-5).

Usage (repo root): .venv/bin/python .claude/skills/fpl-live-table/scripts/live_table.py [GW]
Reads FPL_ENTRY_ID and FPL_H2H_LEAGUE_ID from .env. Prints markdown.
"""

from __future__ import annotations

import sys
import time
from datetime import UTC, datetime
from itertools import groupby
from typing import Any

import requests

from fpl_agent.config import load_settings
from fpl_agent.data.models import Bootstrap
from fpl_agent.optimize.opponent import AVERAGE_SCALE
from fpl_agent.optimize.rules import Limits, Lineup, auto_subs, team_points

API = "https://fantasy.premierleague.com/api"
CLOSE_TO_CALL = 5  # points: inside this, an estimated AVERAGE result isn't called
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


def provisional_bonus(fixture: dict[str, Any]) -> dict[int, int]:
    """3/2/1 from BPS for a started match whose bonus FPL hasn't added. FPL's ties: tied players
    share the higher award and use up the places (two tied first: 3, 3, then 1)."""
    stats = {s["identifier"]: s for s in fixture["stats"]}
    bonus = stats.get("bonus", {})
    if not fixture["started"] or bonus.get("h") or bonus.get("a"):
        return {}
    bps = stats.get("bps", {})
    rows = sorted(bps.get("h", []) + bps.get("a", []), key=lambda r: -r["value"])
    award: dict[int, int] = {}
    place = 0
    for _, tied in groupby(rows, key=lambda r: r["value"]):
        group = list(tied)
        if place >= 3:
            break
        for r in group:
            award[r["element"]] = (3, 2, 1)[place]
        place += len(group)
    return award


def main() -> int:
    settings = load_settings()
    if settings.h2h_league_id is None:
        raise SystemExit("Set FPL_H2H_LEAGUE_ID in .env first.")
    raw = get("bootstrap-static/")
    boot = Bootstrap.model_validate(raw)
    events = {e["id"]: e for e in raw["events"]}
    now = datetime.now(UTC)
    started = [
        e
        for e in raw["events"]
        if e["deadline_time"]
        and datetime.fromisoformat(e["deadline_time"].replace("Z", "+00:00")) <= now
    ]
    gw = int(sys.argv[1]) if len(sys.argv) > 1 else started[-1]["id"]
    ev = events[gw]
    if ev["data_checked"]:
        print(f"> FPL has finalised GW{gw}: use its official numbers (the fpl-final-table skill).")

    limits = Limits.from_bootstrap(boot)
    pos = {p.id: boot.position_code(p.element_type) for p in boot.elements}
    name = {p["id"]: p["web_name"] for p in raw["elements"]}
    team_of = {p["id"]: p["team"] for p in raw["elements"]}
    own = {p["id"]: float(p["selected_by_percent"]) for p in raw["elements"]}

    fixtures = get(f"fixtures/?event={gw}")
    bonus: dict[int, int] = {}
    provisional = 0
    pending_teams: set[int] = set()
    done = live_now = to_play = 0
    for f in fixtures:
        award = provisional_bonus(f)
        provisional += bool(award)
        for pid, b in award.items():
            bonus[pid] = bonus.get(pid, 0) + b
        if f["finished_provisional"]:
            done += 1
        else:
            pending_teams |= {f["team_h"], f["team_a"]}
            live_now += f["started"]
            to_play += not f["started"]

    live = {e["id"]: e["stats"] for e in get(f"event/{gw}/live/")["elements"]}
    pts = {k: v["total_points"] + bonus.get(k, 0) for k, v in live.items()}
    minutes = {k: v["minutes"] for k, v in live.items()}

    standings = get(f"leagues-h2h/{settings.h2h_league_id}/standings/")["standings"]["results"]
    table = {r["entry"]: dict(r) for r in standings}
    played_before = {r["matches_played"] for r in standings}
    matches = get(f"leagues-h2h-matches/league/{settings.h2h_league_id}/?event={gw}")["results"]

    score: dict[int | None, int] = {}
    rows = []
    still_to_play: dict[int, int] = {}
    for entry in table:
        if entry is None:
            continue
        time.sleep(1)  # polite: one picks request per manager
        h = get(f"entry/{entry}/event/{gw}/picks/")
        picks = sorted(h["picks"], key=lambda p: p["position"])
        ids = [p["element"] for p in picks]
        xi, bench = ids[:11], ids[11:]
        cap = next(p["element"] for p in picks if p["is_captain"])
        vc = next(p["element"] for p in picks if p["is_vice_captain"])
        lineup = Lineup(tuple(xi), tuple(bench), cap, vc)
        # A starter still to play can't be subbed off; a bench player still to play can't come on.
        played = {p: minutes.get(p, 0) > 0 or team_of[p] in pending_teams for p in xi}
        played |= {p: minutes.get(p, 0) > 0 for p in bench}
        chip = h["active_chip"]
        hit = h["entry_history"]["event_transfers_cost"]
        score[entry] = team_points(lineup, pts, played, pos, limits, chip) - hit
        subs = [] if chip == "bboost" else auto_subs(lineup, played, pos, limits)[1]
        if h["automatic_subs"]:  # FPL has applied them: its picks already show the new XI
            subs = [(s["element_out"], s["element_in"]) for s in h["automatic_subs"]]
        squad = ids if chip == "bboost" else xi
        still_to_play[entry] = sum(team_of[p] in pending_teams for p in squad)
        rows.append((entry, chip, hit, subs, h["entry_history"]["points"] - hit))

    # AVERAGE: final once the gameweek is finished, otherwise estimated (D49).
    running = ev["average_entry_score"]
    estimate = round(AVERAGE_SCALE * sum(own.get(p, 0.0) / 100 * v for p, v in pts.items()))
    average_final = bool(ev["finished"])
    score[None] = running if average_final else estimate

    stamp = now.strftime("%a %d %b %H:%M UTC")
    print(f"## GW{gw} live scores ({stamp})\n")
    print(
        f"Premier League matches: {done} of {len(fixtures)} finished, {live_now} in play, "
        f"{to_play} to play. Bonus worked out from BPS (not yet added by FPL) in {provisional}.\n"
    )
    print("| Team | Score | Still to play | Bench subs | Chip / hit | FPL's site shows |")
    print("|---|---|---|---|---|---|")
    for entry, chip, hit, subs, shown in sorted(rows, key=lambda r: -score[r[0]]):
        you = " (you)" if entry == settings.entry_id else ""
        sub_text = ", ".join(f"{name[o]} → {name[i]}" for o, i in subs) or "none"
        extra = chip_and_hit(chip, hit)
        print(
            f"| {table[entry]['entry_name']}{you} | {score[entry]} | {still_to_play[entry]} | "
            f"{sub_text} | {extra} | {shown} |"
        )
    if None in table:
        if average_final:
            print(f"| AVERAGE | {running} | – | – | FPL's final average | {running} |")
        else:
            print(
                f"| AVERAGE | ≈{estimate} (estimate) | – | – | FPL's running figure: {running} "
                f"(lags; GW17 read 42, ended 60) | {running} |"
            )

    print(f"\n## GW{gw} results\n")
    print("| Home | | | Away | |")
    print("|---|---|---|---|---|")
    uncalled: list[str] = []
    for m in matches:
        a, b = m["entry_1_entry"], m["entry_2_entry"]
        sa, sb = score[a], score[b]
        note, skip = "", False
        if (a is None or b is None) and not average_final:
            real = b if a is None else a
            margin = score[real] - estimate
            if abs(margin) <= CLOSE_TO_CALL:
                note = f"too close to call: depends on FPL's final average (≈{estimate} ± 5)"
                uncalled += [table[a]["entry_name"], table[b]["entry_name"]]
                skip = True
            else:
                note = f"against an estimated average (≈{estimate} ± 5)"
        if to_play or live_now:
            note = "; ".join(x for x in (note, "matches still to play") if x)
        ha, hb = (f"**{x}**" if w else x for x, w in ((sa, sa > sb), (sb, sb > sa)))
        na = m["entry_1_name"] if sa <= sb else f"**{m['entry_1_name']}**"
        nb = m["entry_2_name"] if sb <= sa else f"**{m['entry_2_name']}**"
        print(f"| {na} | {ha} | {hb} | {nb} | {note} |")
        if played_before == {gw - 1} and not skip:
            for e, p, q in ((a, sa, sb), (b, sb, sa)):
                r = table[e]
                r["total"] += 3 if p > q else int(p == q)
                r["matches_won"] += p > q
                r["matches_drawn"] += p == q
                r["matches_lost"] += p < q
                r["points_for"] += p
                r["matches_played"] += 1

    print(f"\n## Table after GW{gw} (provisional)\n")
    if played_before == {gw}:
        print("> FPL's table already counts this gameweek; shown as FPL has it.\n")
    elif played_before != {gw - 1}:
        counts = sorted(played_before)
        print(f"> FPL's table counts {counts} matches; it can't be updated for GW{gw}.\n")
    print("| # | Team | W-D-L | Pts | Points scored |")
    print("|---|---|---|---|---|")
    ordered = sorted(table.values(), key=lambda r: (-r["total"], -r["points_for"]))
    for i, r in enumerate(ordered, 1):
        you = " (you)" if r["entry"] == settings.entry_id else ""
        flag = " *" if r["entry_name"] in uncalled else ""
        print(
            f"| {i} | {r['entry_name']}{you}{flag} | {r['matches_won']}-{r['matches_drawn']}-"
            f"{r['matches_lost']} | {r['total']} | {r['points_for']} |"
        )
    if uncalled:
        print("\n\\* this match against AVERAGE isn't counted yet: too close to call.")
    print("\nTies on league points are broken by points scored.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
