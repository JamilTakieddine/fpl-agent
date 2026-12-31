"""Predicted lineups, baseline: per-player chances of starting / a cameo / no minutes.

The agent runs ~15 min before the deadline, before confirmed lineups exist, so minutes decisions
rest on predictions. This baseline uses only FPL's own data (see docs/decisions.md D13):

- Availability: an explicit chance_of_playing_next_round wins (75 -> 0.75); with no flag, the
  status decides (available 1.0; injured/suspended/unavailable/not in squad 0.0).
- Role: start and substitute-appearance rates over the team's matches in the last WINDOW_GWS
  finished gameweeks, counted PER MATCH (a blank gameweek isn't "benched"; a double is two
  matches), from /event/{gw}/live/ (one request per gameweek for all players).
- Shrinkage: one pseudo-match of season-long behaviour (a Dirichlet prior worth PRIOR_MATCHES)
  so thin recent data can't produce a 0% or 100% role.
- Surprise non-starts: even an unflagged ever-present starter misses some starts (late knocks,
  illness, rotation). Every start probability is scaled by (1 - SURPRISE_NON_START), or
  (1 - GOALKEEPER_SURPRISE_NON_START) for keepers, who are rarely rotated (D50); the removed
  share goes to "no minutes" (slightly conservative).

- Excused matches (D14, D33): if the player carried a flag below 100% (out or doubtful) at a
  gameweek's deadline and didn't play, that gameweek's matches are dropped from his history
  instead of counting as "unused". The flag comes from that gameweek's snapshot, or, before
  snapshots existed, from today's flag if it was set before that deadline and is unchanged.
- Top-up (D19): per team and position, expected starters are topped back up to what that team
  actually fielded over the window. Without it, surprise non-starts and absences removed starts
  that nobody inherited (~9.2 expected starters per team instead of 11), underrating replacements
  like a backup goalkeeper.
Turning these probabilities into minute distributions is Phase 2's job.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass

from fpl_agent.data.calendar import Calendar
from fpl_agent.data.client import FplClient
from fpl_agent.data.models import EventLive, LiveElement, Player
from fpl_agent.data.snapshots import FlagSnapshot, PlayerFlag, SnapshotStore

# The lineup model's memory. Tuned out of sample (D27): on the 2025/26 back-test start predictions
# improved steadily as the window shrank (Brier 0.0974 at 6 -> 0.0868 at 2, with prior 1), and the
# held-out 2026/27 GW2-5 confirmed it (0.0957 -> 0.0894). Roles change fast (signings, dropped
# players, formation switches), so older matches mostly add stale information.
WINDOW_GWS = 2
PRIOR_MATCHES = 1.0  # best with the short window: 0.5 over-reacts, 2-4 drags back to stale roles
# How much live data is loaded for FITTING (minutes distributions, the bonus model). Separate from
# WINDOW_GWS: those fits want more data, while lineup roles want recency.
HISTORY_GWS = 6
UNAVAILABLE_STATUSES = frozenset({"i", "s", "u", "n"})
DOUBTFUL_NO_PERCENT = 0.5  # status "d" without a percentage (rare)
# Measured 2026-09-26: of 130 currently-unflagged players who started all their team's GW1-4
# matches, 13 (10.0%) didn't start GW5. One gameweek, so roughly +/-3 points: re-measure as the
# season goes on (Phase 2 calibration).
SURPRISE_NON_START = 0.10
# Keepers (D50): with real flags (GW6-10 snapshots) 1 of 91 unflagged ever-present keepers didn't
# start, against 50 of 553 outfielders, who are calibrated at 0.10. In 2025/26 (no flags, so both
# include injuries) keepers missed 4.9% and outfielders 14.0%: ratio 0.35, times 0.10.
GOALKEEPER_SURPRISE_NON_START = 0.035
GOALKEEPER = 1  # element_type

# GW16 review (D60-D63), measured on the agent's own GW6-18 snapshots. Each is a correction to
# how a player's chance of playing splits between starting and coming off the bench; with the
# neutral values (share 0, factor 1, rule off) the model is exactly the D50 one.
# D60: an unflagged regular starter who doesn't start usually still plays: of the starts the
# surprise rate removes, this share are cameos instead of no minutes (by element_type).
SURPRISE_CAMEO_SHARE: dict[int, float] = {1: 0.0, 2: 1.0, 3: 1.0, 4: 1.0}
# D61: doubtful at the deadline (0 < chance < 100%): starts are scaled by DOUBTFUL_START and
# DOUBTFUL_CAMEO x the start rate is added as cameos (eased back in, or kept on the bench).
DOUBTFUL_START = 0.45
DOUBTFUL_CAMEO = 0.2
# D62: back from injury (every window match excused). The role comes from before the injury
# (the last HISTORY_GWS gameweeks with injured matches excused), and the first match back is
# mostly from the bench: start rate = pre-injury rate x RETURN_START, plus RETURN_CAMEO.
RETURN_RULE = True
RETURN_START = 0.45
RETURN_CAMEO = 0.35


@dataclass(frozen=True)
class RoleHistory:
    """What a player did in his team's finished matches over the window."""

    team_matches: int  # matches that count (excused ones already removed)
    starts: int
    sub_appearances: int  # came on, didn't start
    excused: int = 0  # matches skipped because he was flagged out before the deadline

    @property
    def unused(self) -> int:
        return self.team_matches - self.starts - self.sub_appearances


@dataclass(frozen=True)
class LineupPrediction:
    player_id: int
    p_available: float
    p_start: float
    p_cameo: float  # on as a substitute
    history: RoleHistory
    topped_up: float = 0.0  # start probability added by top_up_starters (replacement share)

    @property
    def p_no_minutes(self) -> float:
        return 1.0 - self.p_start - self.p_cameo


def availability_of(status: str, chance_of_playing_next_round: int | None) -> float:
    """Probability of being available, from FPL's flag fields (today's or a snapshot's)."""
    if chance_of_playing_next_round is not None:
        return chance_of_playing_next_round / 100
    if status in UNAVAILABLE_STATUSES:
        return 0.0
    if status == "d":
        return DOUBTFUL_NO_PERCENT
    return 1.0


def availability(player: Player) -> float:
    return availability_of(player.status, player.chance_of_playing_next_round)


def team_matches_in(calendar: Calendar, team: int, events: list[int]) -> set[int]:
    """Fixture ids of the team's FINISHED matches in these gameweeks."""
    return {
        f.id
        for gw in events
        if gw in calendar.gameweeks
        for f in calendar.get(gw).fixtures
        if f.finished and team in (f.team_h, f.team_a)
    }


def role_history(team_matches: set[int], lives: list[LiveElement], excused: int = 0) -> RoleHistory:
    """Starts and substitute appearances in the given team matches.

    `lives` are this player's entries from each gameweek's live data. Only matches of his
    CURRENT team count, so games for a previous club (a mid-season transfer) are ignored.
    """
    appearances = 0
    starts = 0
    for live in lives:
        played_here = [x for x in live.explain if x.fixture in team_matches]
        appearances += sum(1 for x in played_here if x.minutes() > 0)
        if played_here:
            starts += min(live.stats.starts, len(played_here))
    starts = min(starts, appearances)
    return RoleHistory(
        team_matches=len(team_matches),
        starts=starts,
        sub_appearances=appearances - starts,
        excused=excused,
    )


def season_start_rate(player: Player, team_finished_matches: int) -> float:
    if team_finished_matches == 0:
        return 0.0
    return min(player.starts / team_finished_matches, 1.0)


def predict(player: Player, history: RoleHistory, prior_start_rate: float) -> LineupPrediction:
    """Blend recent role with one pseudo-match of season-long behaviour, times availability.

    `prior_start_rate` is the season-long rate, or for a player back from injury his rate from
    before it (predict_all, D62)."""
    n = history.team_matches + PRIOR_MATCHES
    base = (history.starts + PRIOR_MATCHES * prior_start_rate) / n
    cameo_rate = history.sub_appearances / n
    p_avail = availability(player)
    if RETURN_RULE and history.team_matches == 0 and history.excused > 0 and p_avail == 1.0:
        base, cameo_rate = prior_start_rate * RETURN_START, RETURN_CAMEO  # first match back
    surprise = (
        GOALKEEPER_SURPRISE_NON_START if player.element_type == GOALKEEPER else SURPRISE_NON_START
    )
    start_rate = base * (1 - surprise)
    cameo_rate += base * surprise * SURPRISE_CAMEO_SHARE.get(player.element_type, 0.0)
    if 0.0 < p_avail < 1.0:  # doubtful (D61)
        cameo_rate += start_rate * DOUBTFUL_CAMEO
        start_rate *= DOUBTFUL_START
    cameo_rate = min(cameo_rate, 1.0 - start_rate)
    return LineupPrediction(
        player_id=player.id,
        p_available=p_avail,
        p_start=p_avail * start_rate,
        p_cameo=p_avail * cameo_rate,
        history=history,
    )


def window_events(event: int, n: int | None = None) -> list[int]:
    """The last n gameweeks before `event` (default WINDOW_GWS, read at call time)."""
    size = WINDOW_GWS if n is None else n
    return list(range(max(1, event - size), event))


def history_events(event: int) -> list[int]:
    """The last HISTORY_GWS gameweeks before `event`: live data to load for fitting (D27)."""
    return window_events(event, max(HISTORY_GWS, WINDOW_GWS))


def flag_at(
    player: Player, gw: int, calendar: Calendar, snapshots: dict[int, FlagSnapshot]
) -> PlayerFlag | None:
    """The player's flag at gameweek `gw`'s deadline: the snapshot's if one was saved; otherwise
    today's flag if it was set before that deadline and hasn't changed since (`news_added` is when
    FPL last set or changed it), so it was already in force then (D33)."""
    snap = snapshots.get(gw)
    if snap is not None:
        return snap.flags.get(player.id)
    if player.news_added is None or gw not in calendar.gameweeks:
        return None
    if player.news_added >= calendar.get(gw).deadline:
        return None
    return PlayerFlag(
        status=player.status,
        chance_of_playing_next_round=player.chance_of_playing_next_round,
        news=player.news,
        news_added=player.news_added,
    )


def excused_matches(
    calendar: Calendar,
    player: Player,
    lives: list[LiveElement],
    snapshots: dict[int, FlagSnapshot],
    window: list[int],
) -> set[int]:
    """Team matches to skip: the player carried a flag below 100% (out OR doubtful, D33) at that
    gameweek's deadline AND didn't play. If he played anyway, the match counts as usual."""
    played = {x.fixture for live in lives for x in live.explain if x.minutes() > 0}
    excused: set[int] = set()
    for gw in window:
        flag = flag_at(player, gw, calendar, snapshots)
        if flag is not None and availability_of(flag.status, flag.chance_of_playing_next_round) < 1:
            excused |= team_matches_in(calendar, player.team, [gw]) - played
    return excused


def pre_injury_rate(
    calendar: Calendar,
    player: Player,
    lives: list[LiveElement],
    snapshots: dict[int, FlagSnapshot],
    gameweeks: list[int],
) -> float | None:
    """His start rate over these gameweeks with injured matches excused (D62): the role he had
    before the injury, which the season rate understates (it counts injured matches as
    non-starts). None if every match was excused."""
    excused = excused_matches(calendar, player, lives, snapshots, gameweeks)
    matches = team_matches_in(calendar, player.team, gameweeks) - excused
    if not matches:
        return None
    history = role_history(matches, lives)
    return history.starts / history.team_matches


def predict_all(
    players: list[Player],
    calendar: Calendar,
    lives_by_event: dict[int, EventLive],
    event: int,
    snapshots: dict[int, FlagSnapshot] | None = None,
    available_as: Mapping[int, Player] | None = None,
) -> dict[int, LineupPrediction]:
    """Predictions for every player for `event`, from already-fetched live data and any flag
    snapshots for the window's gameweeks.

    `available_as`: the players as they'll stand in a LATER gameweek (data/injuries.py, D32).
    Only their availability comes from there; history is always judged with today's real flags
    (D33), or a recovered player would lose the excuse for the matches he missed injured."""
    window = [gw for gw in window_events(event) if gw in lives_by_event]
    window_snaps = {gw: s for gw, s in (snapshots or {}).items() if gw in window}
    by_player: dict[int, list[LiveElement]] = {}
    for gw in window:
        for el in lives_by_event[gw].elements:
            by_player.setdefault(el.id, []).append(el)
    # The longer history, for the role before an injury (D62).
    longer = [gw for gw in history_events(event) if gw in lives_by_event]
    by_player_longer: dict[int, list[LiveElement]] = {}
    if RETURN_RULE:
        for gw in longer:
            for el in lives_by_event[gw].elements:
                by_player_longer.setdefault(el.id, []).append(el)

    all_past = [gw for gw in calendar.gameweeks if gw < event]
    predictions = {}
    for p in players:
        lives = by_player.get(p.id, [])
        excused = excused_matches(calendar, p, lives, window_snaps, window)
        matches = team_matches_in(calendar, p.team, window) - excused
        history = role_history(matches, lives, excused=len(excused))
        prior = season_start_rate(p, len(team_matches_in(calendar, p.team, all_past)))
        if RETURN_RULE and history.excused > 0:
            before = pre_injury_rate(
                calendar, p, by_player_longer.get(p.id, []), snapshots or {}, longer
            )
            prior = prior if before is None else before
        predictions[p.id] = predict((available_as or {}).get(p.id, p), history, prior)

    team_matches = {t: len(team_matches_in(calendar, t, window)) for t in {p.team for p in players}}
    return top_up_starters(predictions, players, team_matches)


def starter_targets(
    predictions: dict[int, LineupPrediction],
    players: list[Player],
    team_matches: dict[int, int],
) -> dict[tuple[int, int], float]:
    """(team, element_type) -> starters per match that team actually fielded in the window."""
    starts: dict[tuple[int, int], int] = {}
    for p in players:
        key = (p.team, p.element_type)
        starts[key] = starts.get(key, 0) + predictions[p.id].history.starts
    return {k: v / team_matches[k[0]] for k, v in starts.items() if team_matches.get(k[0])}


def _water_fill(amount: float, weights: list[float], caps: list[float]) -> list[float]:
    """Share `amount` in proportion to `weights`, never giving anyone more than their cap; what a
    capped player can't take is re-shared among the others."""
    given = [0.0] * len(weights)
    active = [i for i, (w, c) in enumerate(zip(weights, caps, strict=True)) if w > 0 and c > 0]
    while amount > 1e-12 and active:
        total_w = sum(weights[i] for i in active)
        still = []
        spent = 0.0
        for i in active:
            share = amount * weights[i] / total_w
            room = caps[i] - given[i]
            take = min(share, room)
            given[i] += take
            spent += take
            if room - take > 1e-12:
                still.append(i)
        amount -= spent
        if len(still) == len(active):
            break  # nobody hit a cap: everything was handed out
        active = still
    return given


def top_up_starters(
    predictions: dict[int, LineupPrediction],
    players: list[Player],
    team_matches: dict[int, int],
) -> dict[int, LineupPrediction]:
    """Restore each team's expected starters per position to what it actually fielded.

    The shortfall goes to that team's players at that position in proportion to headroom
    (p_available - p_start) times involvement ((starts + sub apps + 1) / (matches + 1)), capped at
    p_available. Cameo chances shrink so start + cameo never exceeds availability. Surpluses are
    left alone: this only restores starts that nobody inherited, it never removes any.
    """
    targets = starter_targets(predictions, players, team_matches)
    groups: dict[tuple[int, int], list[Player]] = {}
    for p in players:
        groups.setdefault((p.team, p.element_type), []).append(p)

    result = dict(predictions)
    for key, members in groups.items():
        target = targets.get(key)
        if target is None:
            continue
        shortfall = target - sum(predictions[p.id].p_start for p in members)
        if shortfall <= 1e-9:
            continue
        members = sorted(members, key=lambda p: p.id)
        preds = [predictions[p.id] for p in members]
        caps = [max(pr.p_available - pr.p_start, 0.0) for pr in preds]
        weights = [
            cap
            * (pr.history.starts + pr.history.sub_appearances + 1)
            / (pr.history.team_matches + 1)
            for cap, pr in zip(caps, preds, strict=True)
        ]
        for pr, extra in zip(preds, _water_fill(shortfall, weights, caps), strict=True):
            if extra <= 0:
                continue
            p_start = pr.p_start + extra
            result[pr.player_id] = dataclasses.replace(
                pr,
                p_start=p_start,
                p_cameo=min(pr.p_cameo, pr.p_available - p_start),
                topped_up=extra,
            )
    return result


def load_predictions(
    client: FplClient,
    calendar: Calendar,
    event: int,
    snapshots: SnapshotStore | None = None,
) -> dict[int, LineupPrediction]:
    """Fetch the window's live data (one request per gameweek) and predict every player.

    Reads snapshots only; recording this run's snapshot is the caller's job (record_snapshot).
    """
    window = window_events(event)
    lives = {gw: client.event_live(gw) for gw in window}
    snaps: dict[int, FlagSnapshot] = {}
    if snapshots is not None:
        for gw in window:
            snap = snapshots.load(gw)
            if snap is not None:
                snaps[gw] = snap
    return predict_all(client.bootstrap().elements, calendar, lives, event, snaps)
