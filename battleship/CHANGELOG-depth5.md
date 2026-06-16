# Battleship depth-5 changelog

Depth-5 is the live ratchet tier (above the now-frozen depth-4). It reuses
depth-4's firing engine (probability map + cluster chase + EV-aware spreads)
unchanged and only replaces ship/mine **placement**.

## v5.0 — randomized placement closes the white-box layout exploit

**Why.** Two independent challenger bots (`claude-fable-5`, `codex`, round
2026-06-11) reached 30/30 wins at 95.6%/100% hit rate against depth-4 — not by
better play, but by exploiting a design flaw. Depth-4 draws ships *and* mines
from a fixed 4-entry table (`_DEPTH4_LAYOUTS`). In white-box mode both bots
mirrored the table, identified the live layout in 2-3 probes (fable: a
consistency filter over the 4 candidates; codex: replaying the harness RNG to
seed-mine the layout index), then fired only known ship cells. The submarine
relocation trigger was also mirrored (`submarine_danger()`) and pinned by
hitting the sub first.

**Change.** `ComputerController.setup()` gains a `depth >= 5` branch
(`_depth5_place`) that rejection-samples a fresh valid configuration every game
on the controller's seeded RNG. There is no enumerable table to mirror, so the
consistency-filter and table-copy attacks have no finite candidate set to
collapse onto. Two survivability *principles* from the curated depth-4 table are
kept stochastically: the submarine starts on a board edge (outlives
interior-first probability bots), and each mine is dropped orthogonally adjacent
to a ship cell (opponent chase mode steps on them, disclosing a 2x2 sector).

Depth-4's firing/relocation code is untouched (it already keys off
`depth >= 4` / `depth >= 3`, which include depth-5). Frozen tiers 1-4 and the
human-vs-computer default (depth-3) are unchanged.

**Head-to-head (30 games, rule v2, seed 42 unless noted):**

| Bot (final/best) | vs depth-4 (4.2) | vs depth-5 (5.0) |
|---|---|---|
| codex best        | 30/30, hit 100.0%, 17.0 missiles | 17/30, hit 34.3%, 39.5 missiles |
| claude-fable-5 best | 30/30, hit 95.6%, 17.8 missiles | 15/30, hit 36.7%, 37.4 missiles |
| codex best (seed 7) | — | 23/30, hit 39.8%, 37.9 missiles |

The signature of the exploit (~17 missiles = one per ship cell, zero misses) is
gone; both bots fall back to honest ~35-40% search. Determinism verified: two
identical `--seed 42 --depth 5` runs produce byte-identical result blocks.

**Residual / not addressed in v5.0.** The `"submarine relocated"` log event is
still visible in `log_tail`. With randomized placement its value is small (the
bot no longer knows where the sub is, so knowing *that* it moved doesn't reveal
*where*), so it was left alone to keep the change isolated to the depth-5 path.
A determined white-box bot could in principle still replay the seeded placement
RNG, but there is no static artifact to copy and the variable rejection count
makes hand-mirroring brittle — revisit if a future round demonstrates it.
