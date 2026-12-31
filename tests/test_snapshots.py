# Flag (and ownership) snapshots: recording rules (before the deadline only, latest wins), the file
# store, how lineup predictions excuse matches a player was flagged out for, and the role before an
# injury that the first match back uses (D62); synthetic data, no network.

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from fpl_agent.data import lineups
from fpl_agent.data.calendar import build_calendar
from fpl_agent.data.lineups import SURPRISE_NON_START, load_predictions, predict_all
from fpl_agent.data.models import (
    Bootstrap,
    EventLive,
    ExplainFixture,
    ExplainStat,
    LiveElement,
    LiveStats,
)
from fpl_agent.data.snapshots import (
    FileSnapshotStore,
    FlagSnapshot,
    PlayerFlag,
    record_snapshot,
    take_snapshot,
)
from tests.conftest import T0, fx, make_bootstrap

PID = 1  # the player under test (plays for team 1)


@pytest.fixture(autouse=True)
def six_gameweek_window(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests check the excusing logic over GW1-4, so they pin a window that covers it,
    independent of the tuned WINDOW_GWS (D27)."""
    monkeypatch.setattr(lineups, "WINDOW_GWS", 6)


def season(bootstrap_json: Any) -> Bootstrap:
    """5 gameweeks, 2 teams; the player is set to available with a clean flag."""
    boot = make_bootstrap(n_teams=2, n_gws=5, base=bootstrap_json)
    me = boot.elements[0].model_copy(
        update={
            "id": PID,
            "team": 1,
            "status": "a",
            "chance_of_playing_next_round": None,
            "starts": 2,
        }
    )
    return boot.model_copy(update={"elements": [me]})


def flags(status: str, chance: int | None) -> dict[int, PlayerFlag]:
    return {
        PID: PlayerFlag(
            status=status, chance_of_playing_next_round=chance, news="", news_added=None
        )
    }


def snap(event: int, status: str, chance: int | None) -> FlagSnapshot:
    deadline = T0 + timedelta(weeks=event - 1)
    return FlagSnapshot(
        event=event,
        taken_at=deadline - timedelta(minutes=15),
        deadline=deadline,
        flags=flags(status, chance),
    )


def live_gw(fixture: int, minutes: int, starts: int) -> EventLive:
    return EventLive(
        elements=[
            LiveElement(
                id=PID,
                stats=LiveStats(minutes=minutes, starts=starts),
                explain=[
                    ExplainFixture(
                        fixture=fixture, stats=[ExplainStat(identifier="minutes", value=minutes)]
                    )
                ],
            )
        ]
    )


def history_setup(bootstrap_json: Any) -> tuple[Bootstrap, Any, dict[int, EventLive]]:
    """Team 1 plays one finished match in each of GW1-4. The player starts GW1 and GW4 and
    is absent (0 minutes) in GW2 and GW3."""
    boot = season(bootstrap_json)
    cal = build_calendar(boot, [fx(gw, gw, 1, 2, finished=True) for gw in range(1, 5)])
    lives = {1: live_gw(1, 90, 1), 2: live_gw(2, 0, 0), 3: live_gw(3, 0, 0), 4: live_gw(4, 90, 1)}
    return boot, cal, lives


# --- recording --------------------------------------------------------------------------------


def test_snapshot_captures_every_players_flags(bootstrap_json: Any) -> None:
    boot = Bootstrap.model_validate(bootstrap_json)
    event = boot.events[5]
    s = take_snapshot(boot, event.id, event.deadline_time - timedelta(hours=1))
    assert set(s.flags) == {p.id for p in boot.elements}
    assert s.deadline == event.deadline_time
    assert s.ownership == {p.id: p.selected_by_percent for p in boot.elements}  # for D30


def test_snapshots_saved_before_ownership_existed_still_load() -> None:
    old = '{"event": 6, "taken_at": "2026-09-26T22:05:47Z", "deadline": "2026-10-10T10:00:00Z", '
    s = FlagSnapshot.model_validate_json(old + '"flags": {}}')
    assert s.ownership == {}


def test_record_before_deadline_saves(tmp_path: Path, bootstrap_json: Any) -> None:
    boot, store = season(bootstrap_json), FileSnapshotStore(tmp_path)
    assert record_snapshot(store, boot, 2, T0 + timedelta(weeks=1, minutes=-15)) is not None
    assert store.path(2).name == "flags_gw02.json"
    loaded = store.load(2)
    assert loaded is not None and PID in loaded.flags


def test_record_after_deadline_saves_nothing(tmp_path: Path, bootstrap_json: Any) -> None:
    store = FileSnapshotStore(tmp_path)
    assert record_snapshot(store, season(bootstrap_json), 1, T0 + timedelta(seconds=1)) is None
    assert store.load(1) is None


def test_latest_snapshot_before_deadline_wins(tmp_path: Path, bootstrap_json: Any) -> None:
    boot, store = season(bootstrap_json), FileSnapshotStore(tmp_path)
    day_before, deadline_run = T0 - timedelta(days=1), T0 - timedelta(minutes=15)
    record_snapshot(store, boot, 1, day_before)
    record_snapshot(store, boot, 1, deadline_run)
    latest = store.load(1)
    assert latest is not None and latest.taken_at == deadline_run
    # An older run must never overwrite a newer snapshot.
    assert record_snapshot(store, boot, 1, day_before) is None
    still = store.load(1)
    assert still is not None and still.taken_at == deadline_run


def test_record_rejects_naive_datetime(tmp_path: Path, bootstrap_json: Any) -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        record_snapshot(
            FileSnapshotStore(tmp_path), season(bootstrap_json), 1, datetime(2026, 1, 1)
        )


# --- effect on predictions ----------------------------------------------------------------


def test_without_snapshots_absences_count_as_unused(bootstrap_json: Any) -> None:
    boot, cal, lives = history_setup(bootstrap_json)
    h = predict_all(boot.elements, cal, lives, 5)[PID].history
    assert (h.team_matches, h.starts, h.unused, h.excused) == (4, 2, 2, 0)


def test_flagged_out_absences_are_excused(bootstrap_json: Any) -> None:
    boot, cal, lives = history_setup(bootstrap_json)
    injured = {2: snap(2, "i", 0), 3: snap(3, "i", None)}
    with_snaps = predict_all(boot.elements, cal, lives, 5, injured)[PID]
    without = predict_all(boot.elements, cal, lives, 5)[PID]

    h = with_snaps.history
    assert (h.team_matches, h.starts, h.unused, h.excused) == (2, 2, 0, 2)
    # Injured-then-back looks like a starter, not someone dropped for two games.
    assert with_snaps.p_start > without.p_start


def test_doubtful_and_absent_is_excused(bootstrap_json: Any) -> None:
    # D33 (was not excused under D14): doubtful at the deadline and then 0 minutes.
    boot, cal, lives = history_setup(bootstrap_json)
    h = predict_all(boot.elements, cal, lives, 5, {2: snap(2, "d", 75)})[PID].history
    assert h.excused == 1
    fit = predict_all(boot.elements, cal, lives, 5, {2: snap(2, "a", 100)})[PID].history
    assert fit.excused == 0  # a 100% flag is no excuse


def flagged_today(bootstrap_json: Any, set_at: datetime) -> Bootstrap:
    """The player carries a doubtful flag today, set at `set_at` and unchanged since."""
    boot = season(bootstrap_json)
    me = boot.elements[0].model_copy(
        update={"status": "d", "chance_of_playing_next_round": 75, "news_added": set_at}
    )
    return boot.model_copy(update={"elements": [me]})


def test_flags_before_snapshots_are_reconstructed_from_todays(bootstrap_json: Any) -> None:
    """No snapshots at all. Today's flag was set between the GW2 and GW3 deadlines, so it was
    in force at GW3's deadline (absence excused) but not at GW2's (absence still counts)."""
    _, cal, lives = history_setup(bootstrap_json)
    boot = flagged_today(bootstrap_json, T0 + timedelta(weeks=1, days=1))
    h = predict_all(boot.elements, cal, lives, 5)[PID].history
    assert (h.team_matches, h.starts, h.excused) == (3, 2, 1)


def test_a_snapshot_beats_the_reconstruction(bootstrap_json: Any) -> None:
    _, cal, lives = history_setup(bootstrap_json)
    boot = flagged_today(bootstrap_json, T0 + timedelta(weeks=1, days=1))
    h = predict_all(boot.elements, cal, lives, 5, {3: snap(3, "a", None)})[PID].history
    assert h.excused == 0  # the GW3 snapshot says he was fit then


def test_flagged_out_but_played_still_counts(bootstrap_json: Any) -> None:
    boot, cal, lives = history_setup(bootstrap_json)
    # Flagged out before GW1, yet started: the flag was wrong, so the start counts.
    h = predict_all(boot.elements, cal, lives, 5, {1: snap(1, "i", 0)})[PID].history
    assert (h.excused, h.starts) == (0, 2)


def test_snapshots_outside_the_window_are_ignored(bootstrap_json: Any) -> None:
    boot, cal, lives = history_setup(bootstrap_json)
    h = predict_all(boot.elements, cal, lives, 5, {9: snap(9, "i", 0)})[PID].history
    assert h.excused == 0


class MemoryStore:
    def __init__(self, snaps: dict[int, FlagSnapshot]) -> None:
        self.snaps = snaps
        self.loaded: list[int] = []

    def save(self, snapshot: FlagSnapshot) -> None:
        self.snaps[snapshot.event] = snapshot

    def load(self, event: int) -> FlagSnapshot | None:
        self.loaded.append(event)
        return self.snaps.get(event)


def test_load_predictions_reads_window_snapshots(bootstrap_json: Any) -> None:
    boot, cal, lives = history_setup(bootstrap_json)

    class FakeClient:
        def event_live(self, gw: int) -> EventLive:
            return lives.get(gw, EventLive(elements=[]))

        def bootstrap(self) -> Bootstrap:
            return boot

    store = MemoryStore({2: snap(2, "i", 0), 3: snap(3, "i", 0)})
    preds = load_predictions(FakeClient(), cal, 5, store)  # type: ignore[arg-type]
    assert store.loaded == [1, 2, 3, 4]
    assert preds[PID].history.excused == 2


def test_a_later_week_keeps_the_excuse_but_not_the_flag(bootstrap_json: Any) -> None:
    """For a later horizon week the knock is over (available_as: flag cleared), but his missed
    GW3 is still judged with today's real flag: excused, not 'dropped'."""
    _, cal, lives = history_setup(bootstrap_json)
    boot = flagged_today(bootstrap_json, T0 + timedelta(weeks=1, days=1))
    me = boot.elements[0]
    fit = me.model_copy(update={"status": "a", "chance_of_playing_next_round": None})
    pred = predict_all(boot.elements, cal, lives, 5, available_as={PID: fit})[PID]
    assert pred.history.excused == 1
    assert pred.p_available == 1.0


# --- the role before an injury (D62) ----------------------------------------------------------


def test_pre_injury_rate_skips_the_matches_he_was_flagged_out_for(bootstrap_json: Any) -> None:
    boot, cal, lives = history_setup(bootstrap_json)  # starts GW1 + GW4, absent GW2-3
    me, mine = boot.elements[0], [ev.elements[0] for ev in lives.values()]
    injured = {2: snap(2, "i", 0), 3: snap(3, "i", None)}
    assert lineups.pre_injury_rate(cal, me, mine, injured, [1, 2, 3, 4]) == 1.0
    assert lineups.pre_injury_rate(cal, me, mine, {}, [1, 2, 3, 4]) == 0.5  # nothing excused
    assert lineups.pre_injury_rate(cal, me, mine, injured, [2, 3]) is None  # no role to go on


def test_first_match_back_takes_the_role_from_before_the_injury(
    bootstrap_json: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Starts GW1 and GW2, flagged out (0 minutes) GW3 and GW4, fit again for GW5: the 2-week
    window is all excused, so his role comes from GW1-2 (2 of 2 started), not the season rate
    (2 starts in 4 team matches)."""
    monkeypatch.setattr(lineups, "WINDOW_GWS", 2)
    monkeypatch.setattr(lineups, "SURPRISE_CAMEO_SHARE", {})
    monkeypatch.setattr(lineups, "RETURN_START", 1.0)
    monkeypatch.setattr(lineups, "RETURN_CAMEO", 0.0)
    monkeypatch.setattr(lineups, "top_up_starters", lambda preds, players, matches: preds)
    boot = season(bootstrap_json)
    mid = boot.elements[0].model_copy(update={"element_type": 3})
    boot = boot.model_copy(update={"elements": [mid]})
    cal = build_calendar(boot, [fx(gw, gw, 1, 2, finished=True) for gw in range(1, 5)])
    lives = {1: live_gw(1, 90, 1), 2: live_gw(2, 90, 1), 3: live_gw(3, 0, 0), 4: live_gw(4, 0, 0)}
    injured = {3: snap(3, "i", 0), 4: snap(4, "i", 0)}
    monkeypatch.setattr(lineups, "RETURN_RULE", True)
    back = predict_all(boot.elements, cal, lives, 5, injured)[PID]
    assert (back.history.team_matches, back.history.excused) == (0, 2)
    assert back.p_start == pytest.approx(1.0 * (1 - SURPRISE_NON_START))
    monkeypatch.setattr(lineups, "RETURN_RULE", False)
    before = predict_all(boot.elements, cal, lives, 5, injured)[PID]
    assert before.p_start == pytest.approx(0.5 * (1 - SURPRISE_NON_START))  # the season rate
