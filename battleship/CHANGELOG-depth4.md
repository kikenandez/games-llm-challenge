# Depth 4 ComputerController — changelog

The depth-4 algorithm in `battleship.py` is a live target that gets
upgraded as new rounds of LLM bot submissions reveal techniques worth
porting. See `.claude/skills/battleship-ratchet/SKILL.md` for the upgrade
workflow.

The current version is the `DEPTH4_VERSION` constant near the top of
`battleship.py`; it appears in every depth-4 result block as
`depth_4_version` so prior runs can be told apart.

---

## 4.2 — sub on edge

**Changed.** Rewrote all 4 layouts in `_DEPTH4_LAYOUTS` so the submarine
sits on a board edge (row 0/9 or column 0/9) instead of the center.

**Why.** Rule v2's forfeit-on-sink instantly destroys the sub's 10-ammo
pool **plus all 3 spread charges** when the sub dies. Earlier interior
placements (sub at row 5 cols 4-6, etc.) put the sub in the cells
probability-map opponents fire first, so the sub sank by turn 3 and
depth 4 lost its entire spread economy before chase clusters even
formed. Edge placement buys ~10 turns of survivability.

**Numbers (30 games, seed 42, --rule v2):**
| bot           | wins for bot before | wins for bot after | atk hit% Δ |
|---------------|---------------------|--------------------|------------|
| Codex_best    | 29/30               | 22/30              | 49.2 → 41.0 |
| opus-4-7_best | 29/30               | 22/30              | 44.7 → 39.4 |
| Raptor_best   | 10/30               | 10/30              | unchanged   |

Depth 4's own internals: spreads fired 0.20 → 1.50 / game; relocations
0 → 5 / 10 games; chase hit rate 69.7% → 74.0%.

---

## 4.1 — hybrid spread, sub-reveal targeting, chase-bait setup

**Added.**
- Hybrid spread EV threshold: in chase mode, `max(single_fire_ev, 2.0)`;
  blind, `4.5`. Cluster-boosted 2x2 EVs trigger spreads more often.
- Sub-reveal targeting: when the opponent fires two consecutive spreads
  the 3x3 region of their sub is marked SUB_REVEAL on our board;
  `_choose_sub_reveal_target` enumerates the 6 length-3 placements
  inside the box, eliminates any crossing miss/sunk cells, fires at the
  cell covered by the most survivors.
- Disclosed-sub relocation trigger (in addition to `submarine_danger >= 5`).
- First chase-bait `_DEPTH4_LAYOUTS`: 4 hand-validated layouts with
  mines orth-adjacent to ship cells.

**Numbers (30 games, seed 42, --rule v2):** Codex 30/30 → 29/30,
opus-4-7 30/30 → 29/30, Raptor 30/30 → 10/30. Top-tier bots' spread
economy still dominated; the chase-bait punished spread-light bots
heavily.

---

## 4.0 — initial probability-map opponent

**Added.** First implementation of depth=4 in `ComputerController`.
- Probability map with hit_boost^covered weighting and orientation-locked
  cluster constraint.
- EV-aware spread missiles using poly hit-distribution and mine penalty.
- Cross-turn tracking of sunk ship lengths.
- Reactive submarine relocation inherited from depth 3 (sub_danger ≥ 5).
- Random fleet placement (no `setup_fleet` override yet).

Commit: `battleship: rule v2 ammo budget, depth 4 opponent, LLM-vs-LLM CvC`.
