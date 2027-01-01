---
name: fpl-live-table
description: Live head-to-head scores and the provisional league table for an FPL gameweek that FPL hasn't finalised yet. Scores every team in the user's H2H league from live player points, with the bench subs FPL will make, bonus worked out from BPS, and a careful AVERAGE estimate. Use whenever the user asks how the gameweek went or is going, to check the table, compute the scores of all games, bring in the subs, who won, or where they stand, while matches are live or FPL hasn't updated its scores and table yet (FPL's site lags mid-week). If FPL has already finalised the gameweek, use fpl-final-table instead; if unsure, the script says which applies.
---

# Live H2H scores and table (FPL not finalised yet)

During a gameweek FPL's own numbers are unreliable: team totals update in batches (one team showed 16
when its players had scored 61), bench subs are only applied after the last match, bonus arrives
an hour or so after each match, and the "average" that the AVERAGE team scores lags badly (GW17 read
42 mid-week and ended at 60). So every team is scored here from FPL's live player points with the
agent's own rules engine, the same code the agent is tested against.

## Run it

From the repo root:

```bash
.venv/bin/python .claude/skills/fpl-live-table/scripts/live_table.py [GW]
```

- `GW` defaults to the latest gameweek whose deadline has passed.
- It reads `FPL_ENTRY_ID` and `FPL_H2H_LEAGUE_ID` from `.env`, makes about 15 polite requests to the
  public FPL API (one per manager, a second apart), and prints three markdown sections: every team's
  score with its subs, the results, and the provisional table.
- If it prints "FPL has finalised GWn", stop and use the fpl-final-table skill: official numbers
  beat recomputed ones.

## What the script handles (so you don't redo it by hand)

- **Bench subs:** a starter with 0 minutes whose match is over is replaced by the first bench player
  who played and keeps the formation legal (bench order, not points); the keeper swap is separate;
  the vice-captain takes the armband if the captain didn't play; Bench Boost counts all 15.
- **Matches not over:** a starter whose match is still to play is never subbed off, and a bench
  player whose match is still to play can't come on yet. "Still to play" counts those players.
- **Bonus:** where FPL hasn't added it, 3/2/1 from BPS with FPL's tie rules (tested: on GW18 with the
  bonus removed, it reproduced every team's official score).
- **AVERAGE:** final only once FPL marks the gameweek finished. Before that, the script estimates it
  from ownership x points x 0.976 (D49), which is good to about +/-5, and won't call a match within 5
  points of the estimate: that match is left out of the table and starred.

## Presenting it

Lead with the user's result and league position, then the tables as printed. Keep the framing short
and honest:

- Say how complete the picture is: matches still to play, whether any bonus is provisional, and that
  the table is provisional until FPL finalises.
- Name the subs for each team; the user cares about who came on and why. If asked about one team,
  walk through its lineup (minutes, bench order) the way the rule above plays out.
- Never present a match against AVERAGE as decided from FPL's running figure. Use the script's
  wording: estimated, or too close to call.
- If a number differs from FPL's site, say why (FPL hasn't applied subs or bonus yet) rather than
  leaving the user to wonder.
- Ties on league points are broken by points scored: mention it when the top two are close.
- State what was checked against what (this project requires every claim to be backed by data).
  The script's scores come from FPL's player data and the repo's rules; FPL's final numbers can still
  differ slightly after its data check. Hand-check the user's own team if anything looks off.

Afterwards, update the progress dashboard and project-status memory if the result changes where the
season stands.
