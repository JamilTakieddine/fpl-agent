# The decision record (D64): its contents from synthetic run objects (chances after a hit, score
# percentiles, per-player rows, the options compared), that it is valid JSON, and that the cloud
# job's write is named per gameweek and mode and can never stop a run; no cloud, no network.

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import numpy as np

from fpl_agent.agent import RunResult
from fpl_agent.decisions import QUANTILES, SCHEMA, decision_record
from fpl_agent.model.points import PointsSamples
from fpl_agent.optimize.lineup import Choice
from fpl_agent.optimize.rules import Lineup
from fpl_agent.optimize.transfers import Move
from fpl_agent.run import decision_record_name, write_decision_record

DEADLINE = datetime(2027, 1, 1, 18, 30, tzinfo=UTC)
LINEUP = Lineup((1,), (2,), 1, 1)


def a_choice(expected: float, p_win: float) -> Choice:
    return Choice(LINEUP, expected, p_win, 0.05, p_win - 0.1, 3)


def a_record(hit: int = 0) -> dict[str, Any]:
    points = PointsSamples(
        player=np.array([1, 2]),
        total=np.array([[2, 6, 10, 2], [0, 0, 1, 3]], dtype=np.int32),
        played=np.array([[True] * 4, [False, False, True, True]]),
        breakdown={"goals": np.array([2.0, 0.5]), "bonus": np.array([0.5, 0.0])},
    )
    return decision_record(
        event=19,
        deadline=DEADLINE,
        live=True,
        squad=[1, 2],
        lineup=LINEUP,
        chip=None,
        transfers=[Move(sell=3, buy=2)],
        transfers_sent=True,
        hit=hit,
        my_scores=np.array([50, 60, 70, 40]),
        opponent_scores=np.array([45, 60, 60, 50]),
        buffer=3,
        chosen=a_choice(55.0, 0.6),
        max_expected=a_choice(56.0, 0.55),
        before=a_choice(52.0, 0.5),
        points=points,
        report=None,
        opponent={"name": "Them", "captains": (("Haaland", 0.7),), "chips": {}},
    )


def test_record_holds_the_decision_and_the_forecasts() -> None:
    r = a_record()
    assert (r["schema"], r["event"], r["deadline"]) == (SCHEMA, 19, DEADLINE.isoformat())
    assert r["decision"]["transfers"] == [{"sell": 3, "buy": 2}]
    margins = [5, 0, 10, -10]  # mine - theirs, per simulation
    assert r["forecast"]["p_win"] == 0.5
    assert r["forecast"]["p_draw"] == 0.25
    assert r["forecast"]["p_target"] == sum(m >= 3 for m in margins) / 4
    assert r["forecast"]["mine"]["mean"] == 55.0
    assert len(r["forecast"]["mine"]["quantiles"]) == len(QUANTILES)
    assert r["options"]["most_expected_points"]["expected"] == 56.0  # what H2H gave up: 1 pt
    assert r["players"][1] == {
        "id": 2,
        "e_points": 1.0,
        "p_play": 0.5,
        "components": {"goals": 0.5, "bonus": 0.0},
    }
    json.dumps(r, default=str)  # the cloud job writes it as JSON


def test_a_hit_comes_off_my_score_before_the_chances() -> None:
    r = a_record(hit=4)
    assert r["forecast"]["mine"]["mean"] == 51.0
    # Margins 1, -4, 6, -14: still 2 wins in 4, but only one by 3+ (two without the hit).
    assert r["forecast"]["p_win"] == 0.5
    assert r["forecast"]["p_target"] == 0.25
    assert a_record()["forecast"]["p_target"] == 0.5


class Bucket:
    def __init__(self, fail: bool = False) -> None:
        self.files: dict[str, str] = {}
        self.fail = fail

    def write(self, name: str, text: str) -> None:
        if self.fail:
            raise OSError("bucket unreachable")
        self.files[name] = text


def a_result(record: dict[str, Any] | None) -> RunResult:
    return RunResult(19, DEADLINE, LINEUP, False, 0.6, None, None, record=record)


def test_the_record_is_written_per_gameweek_and_mode() -> None:
    assert decision_record_name(19, "final", True) == "runs/decisions/gw19_final.json"
    assert decision_record_name(9, "save", False) == "runs/decisions/gw09_save_test.json"
    bucket = Bucket()
    write_decision_record(bucket, a_result(a_record()), "save", True, stood_in=True)  # type: ignore[arg-type]
    saved = json.loads(bucket.files["runs/decisions/gw19_save.json"])
    assert (saved["mode"], saved["stood_in"], saved["event"]) == ("save", True, 19)


def test_a_failed_write_or_no_record_never_stops_the_run() -> None:
    write_decision_record(Bucket(fail=True), a_result(a_record()), "final", True, False)  # type: ignore[arg-type]
    empty = Bucket()
    write_decision_record(empty, a_result(None), "final", True, False)  # type: ignore[arg-type]
    assert empty.files == {}
