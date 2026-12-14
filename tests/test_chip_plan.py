# Placing chips (D54, D55): every legal chip schedule is tried, near-best placements are returned,
# and among placements of the SAME chips the one that wins more against the coming opponents is
# chosen; the email's plan lines. Synthetic squads and simulations, no network.

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from fpl_agent.agent import plan_note
from fpl_agent.data.models import Bootstrap
from fpl_agent.optimize.chip_plan import most_wins, outlook, same_chips
from fpl_agent.optimize.planner import Plan, chip_schedules, plan_options
from fpl_agent.optimize.rules import Limits
from fpl_agent.report import WeekAhead, body
from tests.test_planner import BASE, POS, squad
from tests.test_report import GW8


@pytest.fixture
def limits(bootstrap_json: Any) -> Limits:
    return Limits.from_bootstrap(Bootstrap.model_validate(bootstrap_json))


def plan_with(*chips: str | None) -> Plan:
    n = len(chips)
    return Plan(((),) * n, (1,) * (n + 1), 100.0, True, 0.0, 15, chips, (None,) * n)


def week(n: int = 400) -> Any:
    """A simulated week: every player scores his BASE points, and everyone plays."""
    ids = np.array(list(POS))
    total = np.repeat(np.array([[BASE[p]] for p in POS], dtype=np.int32), n, axis=1)
    played = np.ones_like(total, dtype=np.bool_)
    return SimpleNamespace(
        player=ids, total=total, played=played, expected=lambda: total.mean(axis=1)
    )


def test_schedules_cover_every_way_to_place_the_chips() -> None:
    free = chip_schedules({"bboost": [0, 1], "wildcard": [0, 1]})
    assert {} in free  # both kept
    assert len(free) == 1 + 2 + 2 + 2  # none, either alone (2 weeks each), both in different weeks
    forced = chip_schedules({"bboost": [0, 1], "wildcard": [0, 1]}, {"bboost", "wildcard"})
    assert sorted(map(sorted, (s.items() for s in forced))) == [
        [("bboost", 0), ("wildcard", 1)],
        [("bboost", 1), ("wildcard", 0)],
    ]


def test_near_best_placements_are_returned_best_first(limits: Limits) -> None:
    mine = squad()
    xps = [{**{p: float(v) for p, v in BASE.items()}, 14: x} for x in (6.0, 7.0, 1.0)]
    options = plan_options(
        mine,
        0,
        1,
        mine,
        xps,
        limits,
        weights=(1.0, 1.0, 1.0),
        chips={"3xc": [0, 1, 2]},
        must_play={"3xc"},
        near=1.5,
        most=6,
    )
    assert [o.chips.index("3xc") for o in options] == [1, 0]  # week 2 is more than 1.5 behind
    assert all(o.optimal for o in options)


def test_the_same_chips_go_where_they_win_more(limits: Limits) -> None:
    weeks = [week(), week()]
    mine = outlook(
        plan_with(None, None), list(POS), weeks, [np.zeros(400, dtype=np.int64)] * 2, POS, limits
    )
    score = int(mine[0].points)
    # An easy week, then an opponent two points ahead: only the Bench Boost beats him.
    opponents = [np.full(400, score - 20), np.full(400, score + 2)]
    first, second = plan_with("bboost", None), plan_with(None, "bboost")
    chosen, seen = most_wins([first, second], list(POS), weeks, opponents, POS, limits)
    assert chosen is second
    assert (seen[1].p_win, seen[1].p_win_without) == (1.0, 0.0)


def test_wins_alone_never_spend_an_extra_chip(limits: Limits) -> None:
    best, spends_one = plan_with(None, None), plan_with("bboost", None)
    assert same_chips([best, spends_one]) == [best]
    weeks, close = [week(), week()], [np.full(400, 10_000)] * 2
    chosen, _ = most_wins([best, spends_one], list(POS), weeks, close, POS, limits)
    assert chosen is best


def test_the_email_shows_the_plan_and_why() -> None:
    assert plan_note([plan_with(None)], plan_with(None), 15) == ""
    a, b = plan_with(None, "bboost"), replace(plan_with("bboost", None), objective=99.8)
    note = plan_note([a, b], a, 15)
    assert "Bench Boost GW15 (0.2 points apart)" in note
    ahead = (
        WeekAhead(16, "Close Rivals", "bboost", 0.89, 0.74, 11.5),
        WeekAhead(17, "Bottom FC", None, 0.81, 0.81, 0.0),
    )
    text = body(replace(GW8, ahead=ahead, ahead_note=note), ZoneInfo("UTC"))
    assert (
        "GW16 vs Close Rivals: BENCH BOOST, 89% to win (74% without it), +11.5 points that week"
        in text
    )
    assert "GW17 vs Bottom FC: no chip, 81% to win" in text
    assert "No week chosen yet: Triple Captain, Wildcard, Free Hit" in text
    assert "THE PLAN" not in body(GW8, ZoneInfo("UTC"))
