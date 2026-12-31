"""A structured record of each gameweek run: what it decided and what it forecast (D64).

The email (D46) says these things in words; this is the copy code can read, so the model can be
checked against what happened afterwards without rebuilding anything:
- every player's expected points (and each scoring component's share) and chance of playing:
  the expected-points and minutes checks;
- both teams' simulated score spread and the win chances: are the chances calibrated, and was
  the spread right;
- the lineup the H2H objective chose beside the one with the most expected points: what chasing
  the head-to-head win cost in points (overall rank).
A pure function of the run's own objects; the cloud job writes it to the bucket
(runs/decisions/). No later run reads it, so a failed write never matters to the agent (D58).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

import numpy as np
from numpy.typing import NDArray

from fpl_agent.model.points import PointsSamples
from fpl_agent.optimize.lineup import Choice
from fpl_agent.optimize.rules import Lineup
from fpl_agent.optimize.transfers import Move
from fpl_agent.report import GameweekReport

SCHEMA = 1
QUANTILES = tuple(range(5, 100, 5))  # percentiles of each simulated score


def lineup_ids(lineup: Lineup) -> dict[str, Any]:
    return {
        "starters": list(lineup.starters),
        "bench": list(lineup.bench),
        "captain": lineup.captain,
        "vice_captain": lineup.vice_captain,
    }


def choice(c: Choice) -> dict[str, Any]:
    return {
        "lineup": lineup_ids(c.lineup),
        "expected": round(c.expected, 3),
        "p_win": round(c.p_win, 4),
        "p_draw": round(c.p_draw, 4),
        "p_target": round(c.p_target, 4),
        "buffer": c.buffer,
    }


def spread(scores: NDArray[np.int64]) -> dict[str, Any]:
    """A simulated score's mean, standard deviation and percentiles (QUANTILES)."""
    values = np.asarray(scores, dtype=float)
    return {
        "mean": round(float(values.mean()), 3),
        "sd": round(float(values.std()), 3),
        "quantiles": [round(float(q), 2) for q in np.percentile(values, QUANTILES)],
    }


def chances(mine: NDArray[np.int64], theirs: NDArray[np.int64], buffer: int) -> dict[str, float]:
    """Win / draw / win-by-buffer chances from paired simulations (the same draws)."""
    margin = np.asarray(mine, dtype=np.int64) - np.asarray(theirs, dtype=np.int64)
    return {
        "p_win": round(float((margin > 0).mean()), 4),
        "p_draw": round(float((margin == 0).mean()), 4),
        "p_target": round(float((margin >= buffer).mean()), 4),
    }


def player_rows(points: PointsSamples) -> list[dict[str, Any]]:
    """Every player with a match this gameweek: expected points, chance of any minutes, and the
    expected points from each scoring component."""
    expected = points.total.mean(axis=1)
    played = points.played.mean(axis=1)
    rows = []
    for i, pid in enumerate(points.player):
        rows.append(
            {
                "id": int(pid),
                "e_points": round(float(expected[i]), 3),
                "p_play": round(float(played[i]), 4),
                "components": {k: round(float(v[i]), 3) for k, v in points.breakdown.items()},
            }
        )
    return rows


def decision_record(
    *,
    event: int,
    deadline: datetime,
    live: bool,
    squad: Sequence[int],
    lineup: Lineup,
    chip: str | None,
    transfers: Sequence[Move],
    transfers_sent: bool,
    hit: int,
    my_scores: NDArray[np.int64],
    opponent_scores: NDArray[np.int64],
    buffer: int,
    chosen: Choice,
    max_expected: Choice,
    before: Choice,
    points: PointsSamples,
    report: GameweekReport | None,
    opponent: Mapping[str, Any],
) -> dict[str, Any]:
    """The record, JSON-ready. `my_scores`: the chosen lineup's points per simulation with the
    chip played (before any hit); `chosen` / `max_expected` / `before`: the lineup step's options
    without a chip, as it compared them."""
    after_hit = np.asarray(my_scores, dtype=np.int64) - hit
    return {
        "schema": SCHEMA,
        "event": event,
        "deadline": deadline.isoformat(),
        "live": live,
        "decision": {
            "squad": list(squad),
            **lineup_ids(lineup),
            "chip": chip,
            "transfers": [{"sell": m.sell, "buy": m.buy} for m in transfers],
            "transfers_sent": transfers_sent,
            "hit": hit,
        },
        "forecast": {
            "mine": spread(after_hit),
            "opponent": spread(opponent_scores),
            **chances(after_hit, opponent_scores, buffer),
            "buffer": buffer,
        },
        "options": {
            "chosen": choice(chosen),
            "most_expected_points": choice(max_expected),
            "before_this_run": choice(before),
        },
        "opponent": dict(opponent),
        "players": player_rows(points),
        "report": dataclasses.asdict(report) if report is not None else None,
    }
