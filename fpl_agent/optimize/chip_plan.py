"""The chip plan against the opponents really coming up (D55).

The planner places chips by expected points. Several placements are usually within a point of each
other, so among those the agent takes the one that wins the most matches: a Bench Boost is worth
more against a close rival than against the bottom team. The same numbers fill the email's chip
plan. Each week uses a quick lineup (most expected points), not the full lineup search: that runs
for the coming week only.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from fpl_agent.data.models import PositionCode
from fpl_agent.model.points import PointsSamples
from fpl_agent.optimize.planner import Plan
from fpl_agent.optimize.rules import GOALKEEPER, Limits, Lineup
from fpl_agent.optimize.scoring import POSITIONS, score_lineup, squad_sims

NEAR_POINTS = 1.0  # placements this close in points are tied (the lineup picker's guard, D28)
MAX_OPTIONS = 6  # placements compared


@dataclass(frozen=True)
class WeekOutlook:
    """One week of a plan, against that week's opponent."""

    chip: str | None
    p_win: float
    p_win_without: float  # the same week without its chip (the squad as it was before it)
    points: float
    points_without: float


def quick_lineup(
    xp: Mapping[int, float],
    squad: Sequence[int],
    positions: Mapping[int, PositionCode],
    limits: Limits,
) -> Lineup:
    """The XI with the most expected points, bench in the same order, the best two captains."""
    ranked = {
        pos: sorted((p for p in squad if positions[p] == pos), key=lambda p: -xp.get(p, 0.0))
        for pos in POSITIONS
    }
    xi = [p for pos in POSITIONS for p in ranked[pos][: limits.min_play[pos]]]
    spare = [
        p for pos in POSITIONS for p in ranked[pos][limits.min_play[pos] : limits.max_play[pos]]
    ]
    xi += sorted(spare, key=lambda p: -xp.get(p, 0.0))[: limits.starters - len(xi)]
    rest = [p for p in squad if p not in xi]
    bench = [p for p in rest if positions[p] == GOALKEEPER]
    bench += sorted((p for p in rest if p not in bench), key=lambda p: -xp.get(p, 0.0))
    captain, vice = sorted(xi, key=lambda p: -xp.get(p, 0.0))[:2]
    return Lineup(tuple(xi), tuple(bench), captain, vice)


def outlook(
    plan: Plan,
    squad: Sequence[int],
    weeks: Sequence[PointsSamples],
    opponents: Sequence[NDArray[np.int64]],
    positions: Mapping[int, PositionCode],
    limits: Limits,
) -> list[WeekOutlook]:
    """Each week's win chance and points under `plan`, with and without its chip."""

    def score(t: int, players: Sequence[int], chip: str | None = None) -> tuple[float, float]:
        xp = {int(p): float(e) for p, e in zip(weeks[t].player, means[t], strict=True)}
        lineup = quick_lineup(xp, players, positions, limits)
        mine = score_lineup(squad_sims(weeks[t], players), lineup, positions, limits, chip)
        return float((mine > opponents[t]).mean()), float(mine.mean())

    means = [w.expected() for w in weeks]
    now, out = list(squad), []
    for t, (moves, chip) in enumerate(zip(plan.weeks, plan.chips, strict=True)):
        before = now
        sold = {m.sell: m.buy for m in moves}
        now = [sold.get(p, p) for p in now]
        one_week = plan.free_hit[t] if chip == "freehit" else None
        team_chip = chip if chip in ("bboost", "3xc") else None
        with_chip = score(t, one_week or now, team_chip)
        without = with_chip if chip is None else score(t, before if chip == "wildcard" else now)
        out.append(WeekOutlook(chip, with_chip[0], without[0], with_chip[1], without[1]))
    return out


def same_chips(options: Sequence[Plan]) -> list[Plan]:
    """The options that play the same chips as the best plan, in other weeks. Wins alone would
    always spend another chip now: they don't count what keeping it is worth; the planner does."""
    best = sorted(c for c in options[0].chips if c)
    return [o for o in options if sorted(c for c in o.chips if c) == best]


def most_wins(
    options: Sequence[Plan],
    squad: Sequence[int],
    weeks: Sequence[PointsSamples],
    opponents: Sequence[NDArray[np.int64]],
    positions: Mapping[int, PositionCode],
    limits: Limits,
) -> tuple[Plan, list[WeekOutlook]]:
    """Of the options playing the same chips as the best plan (the first), the one expected to win
    the most matches over the horizon; the best plan if tied."""
    scored = [
        (o, outlook(o, squad, weeks, opponents, positions, limits)) for o in same_chips(options)
    ]
    return max(scored, key=lambda s: sum(w.p_win for w in s[1]))
