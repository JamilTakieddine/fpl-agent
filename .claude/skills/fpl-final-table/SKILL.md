---
name: fpl-final-table
description: Final head-to-head results and the official league table for an FPL gameweek that FPL has finalised. Shows FPL's own scores, the bench subs FPL made, each team's chip and hits, and FPL's official table, with nothing recomputed. Use whenever the user wants the final scores or results and the updated table once FPL has updated them ("show me the final scores and table", "check all the results from GW18", "updated table"), or asks about a past, finished gameweek. If the user isn't sure whether FPL has updated yet, run this first: it refuses when the gameweek isn't finalised, and then the fpl-live-table skill applies.
---

# Final H2H scores and table (FPL has finalised)

Once FPL marks a gameweek finished and data-checked, its own numbers are the truth: subs applied,
bonus confirmed, the final average for the AVERAGE team, and the league table updated. There is
nothing to compute, so this skill only fetches and lays out FPL's official data.

## Run it

From the repo root:

```bash
.venv/bin/python .claude/skills/fpl-final-table/scripts/final_table.py [GW]
```

- `GW` defaults to the latest gameweek FPL has finalised.
- It reads `FPL_ENTRY_ID` and `FPL_H2H_LEAGUE_ID` from `.env` and prints markdown: every team's
  official score with the bench subs FPL made and its chip or hit, the results, and FPL's table.
- **Exit code 2** means FPL hasn't finalised that gameweek yet: switch to the fpl-live-table skill.
- For an older gameweek, the results are that week's, but the table is FPL's current one (the script
  says so).

## Presenting it

Lead with the user's result and league position, then the tables as printed. Keep the framing short:

- The lead over 2nd, and the tie-break (points scored) when the gap is small.
- Chips that decided matches, and any notable subs.
- **If live numbers for this gameweek were given earlier in the conversation, compare them with
  these and correct any that changed, plainly.** FPL's average in particular moves a lot before it
  is final (GW17: 42 mid-week, 60 final, which flipped a result).
- These are FPL's official figures; say so, since earlier numbers may have been recomputed.

Afterwards, update the progress dashboard and project-status memory with the result.
