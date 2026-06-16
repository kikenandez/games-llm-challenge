# Battleship — AI Opponent Release Notes (depth-3 → depth-5)

The computer opponent (`ComputerController` in `battleship.py`) ships as a
ladder of difficulty tiers. Tiers 1–4 are **frozen** heuristic levels; tier 5
is the **live ratchet target** that gets hardened as new LLM challenger bots
reveal weaknesses. This note summarizes the ladder from the human-default tier
(depth-3) up to the current top tier (depth-5).

Per-version detail lives in `CHANGELOG-depth4.md` and `CHANGELOG-depth5.md`.
Each `--depth N` result block carries a `depth_N_version` row so prior runs can
be told apart.

---

## depth-3 — human-friendly default (FROZEN)

Parity sweep + neighbor chase + reactive submarine relocation.

This is the default in human-vs-computer mode: a fair fight for a player who
knows the rules (target win-rate ~35–50%). It hunts on a checkerboard parity
to find ships efficiently, switches to chasing adjacent cells once it lands a
hit, and relocates its submarine once when fired cells crowd it
(`submarine_danger >= 5`). No probability map, no spread economy. Frozen — it
defines the human baseline and is never tuned by the ratchet.

## depth-4 — probability-map benchmark opponent (FROZEN)

The original LLM-benchmark tier. Adds, on top of depth-3:

- **Probability-map firing** with `hit_boost^covered` weighting and
  orientation-locked cluster chase (4.0).
- **EV-aware spread missiles** using a hit-distribution estimate and mine
  penalty (4.0).
- **Hybrid spread threshold** + **sub-reveal targeting** + a disclosed-sub
  relocation trigger (4.1).
- A **curated 4-entry placement table** (`_DEPTH4_LAYOUTS`) with the submarine
  on a board edge and mines orth-adjacent to ships, to survive rule-v2's
  forfeit-on-sink and bait opponent chase mode onto mines (4.1 → 4.2).

Depth-4 reached `DEPTH4_VERSION = 4.2`. It is now **frozen as a known-cracked
reference tier** (see below) — its layout table and firing code are not edited.

## depth-5 — randomized-placement ratchet tier (LIVE, v5.0)

**Why a new tier.** The 2026-06-11 challenger round exposed a white-box flaw in
depth-4, not a gap in play. Both `claude-fable-5` and `codex` reached **30/30
wins at 95.6%/100% hit rate** by mirroring depth-4's fixed `_DEPTH4_LAYOUTS`
table in source, identifying the live layout in 2–3 probes (fable: a
consistency filter over the 4 candidates; codex: replaying the harness RNG to
seed-mine the layout index), then firing only known ship cells — ~17 missiles
for 17 ship-cells, zero misses. Depth-4's firing engine was never the problem;
its *predictable placement* was.

**What changed.** Depth-5 reuses depth-4's firing and relocation engine
verbatim and replaces only **placement**. `_depth5_place` rejection-samples a
fresh valid ship/mine configuration every game on the seeded RNG, so there is
no enumerable table to mirror and the consistency-filter / table-copy attacks
have no finite candidate set to collapse onto. The two survivability
*principles* the curated table encoded are preserved stochastically: the
submarine starts on a board edge, and each mine is dropped orthogonally
adjacent to a ship cell.

**Effect (30 games, rule v2):**

| Challenger (best) | vs depth-4 (4.2) | vs depth-5 (5.0) |
|---|---|---|
| codex             | 30/30, hit 100.0% | 17/30, hit 34.3%, 39.5 missiles |
| claude-fable-5    | 30/30, hit 95.6%  | 15/30, hit 36.7%, 37.4 missiles |
| codex (seed 7)    | —                 | 23/30, hit 39.8%, 37.9 missiles |

The exploit signature (one missile per ship cell, no misses) is gone; both bots
fall back to honest ~35–40% search. Determinism preserved (identical
`--seed 42 --depth 5` runs produce byte-identical result blocks); frozen
depth-4 is unchanged (still 30/30, 100% against the same bots).

---

### Notes for the next round

- **Training target unchanged** (`--rule v2 --depth 3`). Evaluation is now
  `--depth 5`. Moving the training target to `--depth 4` (the new tier N-1) is
  a candidate change for the next round.
- **Residual leak:** the `"submarine relocated"` log event is still visible in
  `log_tail`. Its value is low now that placement is unknown, so it was left
  alone to keep the depth-5 change isolated.
