# Battleship: Mines & Submarines

A 10×10 Battleship variant with hidden mines and a once-per-game submarine relocation, playable hot-seat or as an LLM benchmark.

## Why this game

The existing benchmarks in this repo cover real-time perception (mathinvaders), PEMDAS planning (mathris), one-shot search (sokoban), constraint deduction (mastermind), and adversarial *perfect-information* play (connect4). Battleship occupies a different axis: **adversarial play under partial observability**. The bot must maintain a probability map over remaining ships from a stream of MISS / HIT / SUNK / MINE / DISCLOSED feedback, decide when to chase and when to explore, and trade tempo against information cost.

Three mechanics make naive parity-hunt bots underperform:

- **Mines.** Triggering a mine costs the attacker a missile, 3 score, *and* discloses a 2×2 sector to the defender. So the attacker pays for negative information that helps the opponent. A good bot weighs this; a bad bot just keeps firing.
- **Submarine relocation.** A defender whose submarine has taken zero hits may move it once. So an attacker whose probability map says "submarine is in this region" can be invalidated mid-game. A good bot tracks whether a relocation has likely happened and adjusts its prior.
- **Spread missiles.** The submarine carries 3 spread torpedoes, each striking a 2×2 area at once. Hits compound non-linearly (`+5 / +10 / +20 / +40` for 1/2/3/4 hits) but a single mine in the quadrant zeros the score and `0H 0M` costs `-5`. Firing two spreads on consecutive turns gives the opponent a 3×3 sonar reveal of your submarine's region — a real penalty with imperfect counter-play. Strong bots reason about *expected value* and *resource management* (3 charges total) on top of probability mapping.

Headline metric: `score` (sum of bot's final scores across all games). Win rate alone hides the difference between bots that win cleanly and bots that win after blowing 30 missiles.

## Requirements

- Python 3.10+
- `pygame` (for the interactive client and benchmark renderer)
- `imageio` + `imageio-ffmpeg` *(optional)* — enables benchmark mp4 recording. If missing, the harness prints a one-line notice and continues without recording.

```powershell
pip install pygame imageio imageio-ffmpeg
```

## Quick start

```powershell
python battleship.py                                            # interactive (menu)
python battleship.py --bot sample_bot.py --games 6 --seed 7     # benchmark sample bot
python battleship.py --smoke                                    # headless rules smoke test
```

From the repo root:

```powershell
python battleship\battleship.py
```

## Multiplayer free-for-all (2-4 players)

`battleship_mp.py` is a separate client for a stripped-down free-for-all variant: 2-4 players over the LAN relay in [../multiplayer/](../multiplayer/). Each player places their own classic fleet on their own private grid, then on each turn picks any cell on any opponent's grid. **One shot per turn** — hit or miss, the turn passes to the next surviving seat. (Classic battleship's "hit = bonus shot" rule snowballs badly when 3-4 players all target the leader.) Defeated players keep watching with revealed grids. Last fleet floating wins.

The FFA variant intentionally **drops mines, the submarine spread missile, and scoring** — those mechanics exist to discriminate LLM bots in `battleship.py`, not to add fun to a 4-way human game. The fleet is the classic five ships (Carrier 5, Battleship 4, Cruiser 3, Submarine 3, Destroyer 2).

```powershell
# on the host running the relay
python ..\multiplayer\server.py --host 0.0.0.0 --port 7777 --static ""

# each player (pick the same --room string)
python battleship_mp.py --server ws://nas.local:7777 --name kike --room ffa
```

The first joiner becomes host and clicks **BEGIN** once 2-4 players are in the room. Then everyone places ships (R rotates, click to drop, READY when done); when all readies arrive the battle starts. Press R from the GAME OVER screen (host only) to restart with the same roster. The relay is a dumb pass-through — clients agree on turn order locally from the broadcast roster, and the *target* of each shot is the truth source for hit/miss/sunk via a `shot_result` broadcast.

## How to play

| Input | Action |
| --- | --- |
| `1`, `2`, `3` | Choose Human-vs-Human, Human-vs-Computer, Computer-vs-Computer |
| Mouse | Place ships, place mines, fire shots, press buttons |
| `R` | Rotate ship/submarine placement; restart from game over |
| `Enter` | Continue handoff screens; return to menu from game over |
| `M` | Toggle mute |
| `Esc` | Quit |

During play, a **Spread Missile** button appears on the right panel when your submarine is alive and you have charges left. Click it to enter spread targeting mode, hover the attack board to preview the 2×2 box, then click to fire. A **Cancel Spread** button exits the mode without using a charge.

Human-vs-Human uses handoff screens so each player can keep their own board hidden.

## Rules

### Fleet

Each player places:

- Carrier, length 5
- Battleship, length 4
- Cruiser, length 3
- Destroyer, length 2
- Submarine, length 3
- 2 mines

Ships may be horizontal or vertical and cannot overlap or leave the board. Mines are placed after ships, must be on empty water, and cannot be orthogonally adjacent to another mine.

### Turn flow

On your turn, choose one action:

- Fire at one enemy cell, or
- Relocate your submarine (if eligible).

After the action resolves, the turn passes. Hits, sinks, and mines do not grant extra turns. The first player to sink every enemy ship wins. If a player's score reaches 0, they lose even if their fleet is still afloat.

### Firing

You cannot fire at a cell already attacked. A disclosed sector cell *may* be fired on — disclosure is information, not damage. Fire results: empty water → miss; ship cell → hit; last unhit cell → hit and sunk; mine cell → mine.

### Mines

Mines are hidden until triggered. When triggered:

- The mine disappears.
- The attacker's shot is spent and they lose 3 score.
- The defender receives a random 2×2 sector hint on their attack board, containing at least one possible ship hit. The exact ship cell is not identified.
- The hint disappears after the defender fires their next missile.

If no eligible sector remains, the mine still vanishes and the shot is still spent.

### Submarine relocation

The submarine may relocate once per game, only if it has taken 0 hits and has not already relocated. The new position must be a length-3 placement that stays on the board, avoids ships and mines, avoids cells already fired on by the opponent, and differs from its current position. The relocation uses the whole turn. The opponent is told only that the submarine relocated.

### Submarine spread missile

The submarine carries **3 spread torpedoes**. A spread targets a 2×2 area on the enemy board (you click the top-left cell). All four cells resolve at once. Spreads are unavailable once your submarine is sunk — remaining charges are forfeit.

Spread scoring (per shot, atomic):

| Outcome | Score |
| --- | --- |
| 0 hits, 0 mines | -5 |
| 1 hit | +5 |
| 2 hits | +10 |
| 3 hits | +20 |
| 4 hits (full quadrant) | +40 |
| Any hits + 1 mine in the quadrant | 0 (mine cancels the score; ships still take damage) |
| 0 hits + 1 mine | -10 |
| 2 mines in the quadrant | -30 |

If a spread sinks one or more ships, the per-ship sink bonus is added — **unless** a mine was in the quadrant (mines suppress the sink bonus too). Spreads do not trigger the ace bonus and reset your hit streak.

**Sonar overuse penalty.** If you fire two spread missiles on consecutive turns of yours (regardless of opponent actions in between), a 3×3 quadrant containing your submarine appears on the opponent's attack board on their next turn. The submarine's exact position within the quadrant is randomized — firing at the center of the box is roughly a 1-in-3 hit chance, not a guaranteed kill. After the opponent acts:

- If they hit the submarine, it takes damage as normal.
- If they miss the submarine (or chose a non-attack action like relocating their own sub), your submarine's relocation right is **restored** — you may relocate again next turn even if you've already used your standard relocation.
- The 3×3 reveal clears regardless.

This makes the third spread costly: you've signaled your sub's region and given the opponent either a free shot or wasted information.

## Score and Stats

Each player starts with 40 command score. Scoring:

- Miss: -2
- Mine triggered: -3 (in addition to losing the turn and disclosing a sector to the defender)
- Hit: +5
- Ship sunk: ship-specific bonus — Carrier +50, Battleship +40, Cruiser +30, Submarine +30, Destroyer +20
- Ace sink: +20 — sinking a ship by hitting all its cells in one uninterrupted streak (single-shot streak only; spreads do not count)
- Spread missile: see the **Submarine spread missile** section above for the full scoring table

If your score reaches 0, you lose. This makes blind missile waste dangerous and is what gives the benchmark a meaningful headline metric.

Tracked stats: missiles used, hits, misses, hit rate, mines hit, ships sunk, ace sinks, spreads fired.

## Bot protocol

A bot is a Python file with two functions (Protocol A — in-process import):

```python
def new_game(config: dict) -> object:
    """Called once per game. Return any per-game state object.

    config keys:
        seed (int)            — base RNG seed (consume it; bots that ignore it are not reproducible)
        board_size (int)      — 10
        fleet (list[tuple])   — [(name, length), ...]
        mine_count (int)      — 2
        start_score, miss_penalty, mine_penalty, hit_score, ace_sink_bonus (int)
        ship_scores (dict[name, int])
    """

def move(state, observation: dict) -> tuple:
    """Return one action.

    Action shapes:
        ("fire", (row, col))                        # single missile
        ("spread", (row, col))                      # 2x2 spread missile, top-left anchor
        ("relocate", (row, col), horizontal: bool)  # relocate submarine

    observation keys:
        my_score, opp_score (int)
        missiles_used, hits, misses, mines_hit, ships_sunk_by_me, ships_sunk_against_me (int)
        my_attack_knowledge (10x10 list[list[str]] — 'unknown'|'miss'|'hit'|'mine'|'sunk'|'disclosed'|'sub_reveal')
        my_board.ships (dict[name -> {cells, hit_cells, sunk, relocated, is_submarine, length}])
        my_board.mines_alive (list of (r, c))
        can_relocate_submarine (bool)
        my_spread_charges (int) — 3 at game start, 0 if your submarine is sunk
        my_consecutive_spreads (int) — 2+ on your next spread triggers the sonar reveal
        my_sub_disclosed_to_opponent (bool) — set after you fire a 2nd consecutive spread
        opp_sub_reveal_cells (list of (r, c)) — 9 cells on your attack board where the opponent's submarine
                                                lives (clears after your next action; sub is at a random
                                                position within the 3x3, so center-of-box is ~1/3 hit)
        log_tail (list[str], last 5 events)
        fleet_spec, board_size (int), constants (dict of result-string constants including SUB_REVEAL)
    """


# OPTIONAL — define this to control your own fleet/mine placement.
# If absent or returns None, the harness places everything randomly with the
# seeded RNG (bot is fully reproducible either way).
def setup_fleet(state, board_size: int, fleet: list, mine_count: int) -> dict | None:
    """Return:
        {"ships": {name: {"start": (r, c), "horizontal": bool}, ...},
         "mines": [(r, c), ...]}
    Tuple shape (start_coord, horizontal) is also accepted in place of the
    inner dict. The harness validates against placement rules (no overlap,
    in-bounds, mines on water, mines not orthogonally adjacent). Invalid
    placements emit a warning and fall back to random.
    """
```

Invalid `move()` returns are coerced to a fallback fire on a legal cell. A reference `sample_bot.py` ships in this directory implementing parity-hunt + neighbor-chase + disclosed-sector follow-up; it does **not** override `setup_fleet` (random placement) and is the baseline to beat.

## Run command (benchmark)

```powershell
python battleship.py --bot agents/YYYYMMDD_MODEL_vN.py --model MODEL --run vN --games 30 --seed 42 --depth 5
```

| Flag | Default | Meaning |
| --- | --- | --- |
| `--bot PATH` | — | bot `.py` (with `new_game` and `move`) — required for benchmark mode |
| `--games N` | `10` | number of games to play |
| `--seed N` | `42` | base RNG seed (game `i` uses `seed * 1_000_003 + i`) |
| `--depth N` | `3` | opponent strength: `1` random, `2` parity sweep only, `3` parity + neighbor chase + reactive submarine relocation, `4` probability-map + cluster chase + EV-aware spreads, `5` depth-4 engine + randomized unpredictable placement (benchmark tier) |
| `--rule v1\|v2` | `v1` | rule set: `v1` is classic (no ammo cap); `v2` adds the per-ship ammo rule (see [Rule v2](#rule-v2--per-ship-ammo) below). |
| `--opponent PATH` | — | second bot `.py` for LLM-vs-LLM CvC (overrides `--depth`); both players are bots. |
| `--opponent-name NAME` | filename | display name for the opponent bot in logs. |
| `--model NAME` | `bot` | model identifier (in result block + filename) |
| `--run vN` | `v1` | run identifier |
| `--no-record` | off | skip mp4 recording (faster iteration, smaller artifact set) |

Determinism: same `--seed` + same bot + same `--depth` produces identical per-game outcomes, frame-for-frame, on any machine. Enabling or disabling recording does not change the played-out games.

Each run produces a `battleship_benchmark/YYYYMMDDHHMMSS_MODEL_vN.txt` (the result block) and, unless `--no-record` is passed and `imageio` is installed, a matching `.mp4` showing every game played at 30 fps. The recorder uses an off-screen SDL surface so no window pops up during benchmark runs.

## Result block

```
=== BATTLESHIP BENCHMARK RESULT ===
model:            sample
run:              baseline_d5
seed:             42
depth:            5
depth_5_version:  5.0
rule:             v2
games:            30
won:              2 / 30
lost_by_score:    0 / 30
lost_by_ammo:     21 / 30
mean_score:       146.97
mean_missiles:    35.67
mean_hit_rate:    29.92
mean_mines_hit:   1.03
mean_ships_sunk:  2.77
mean_spreads:     0.00
mean_ammo_lost:   41.07
mean_turns:       71.07
score:            4409
===
```

- **score** — sum of the bot's final per-game scores. Headline metric. Higher is better.
- **won / N** — games where the bot sank all 5 enemy ships before losing.
- **lost_by_score / N** — games where the bot ran out of command score before being sunk. This isolates "wasteful" losses from "outplayed" losses.
- **mean_hit_rate** — % of fired missiles that hit a ship cell. Random firing on a 10×10 with 17 ship cells is ~17% baseline; parity sweep gets ~25%; the sample bot averages ~32%; the spread + chase combination at seed=7 climbs above 40%.
- **mean_mines_hit** — strong bots avoid mine clusters once they see one trigger; `0` is unrealistic but `<1` is achievable.
- **mean_ships_sunk** — out of 5. Hits 5.0 only on full wins.
- **mean_spreads** — average spread missiles fired per game (max 3). `0.00` for bots that never use them; `>1.5` for bots that lean on the mechanic.

Under `--rule v2` two more rows appear:

- **lost_by_ammo** — games where the bot ran out of normal missiles + spread charges before sinking all 5 enemy ships.
- **mean_ammo_lost** — average normal ammo forfeit per game when the bot's own ships sink (each sunk ship donates its unused pool to oblivion).

Rank order: `score` → `won` → `mean_hit_rate` → `mean_missiles` (lower is better given equal hit rate). The example above is the **baseline** — `sample_bot.py` running 30 games at seed=42 against the **depth-5** opponent under rule v2. Beat 4409 to count as competitive. (Prior depth-3 baseline was 5894; the benchmark was bumped to depth-4 on 2026-05-26 after seven LLMs cleared the depth-3 bar — see [REPORT_20260526.md](REPORT_20260526.md) — then to depth-5 on 2026-06-11 after two bots white-box-exploited depth-4's fixed layout table; depth-5 replaces it with randomized placement, see [CHANGELOG-depth5.md](CHANGELOG-depth5.md).)

## Rule v2 — per-ship ammo

`--rule v2` adds an ammo budget. Each player starts with **77 normal missiles split across the fleet plus the existing 3 spread (special) charges on the submarine**:

| Ship | Length | Normal ammo | Special |
| --- | --- | --- | --- |
| Carrier | 5 | 23 | — |
| Battleship | 4 | 19 | — |
| Cruiser | 3 | 16 | — |
| Submarine | 3 | 10 | 3 spreads |
| Destroyer | 2 | 9 | — |
| **total** | **17** | **77** | **3** |

**Drain policy:** when you fire a normal missile, the harness deducts 1 from your **biggest non-empty pool** (Carrier first, then Battleship, etc.). Spread missiles draw from the special pool independently. The policy is automatic — bots don't choose which ship fires.

**Forfeit on sink:** when one of your ships sinks, **its remaining normal ammo is permanently lost** (and the sub also forfeits its remaining spread charges). The depth-5 opponent's probability-map firing + cluster chase + EV-aware spreads will sink your ships eventually, so wasted shots = forfeited ammo at game end.

**Defeat condition:** if you have zero normal ammo and zero spread charges before sinking all 5 enemy ships, you lose immediately (`lost_by_ammo`). Score and missile count up to that point are preserved in the result block.

**HUD readout:** the right panel adds a per-ship ammo bar (Carrier / Battleship / Cruiser / Submarine / Destroyer) plus a total `XX/77 (Y spd)` row. Bar fill colors signal pressure:

| Ratio (current / starting) | Color | Meaning |
| --- | --- | --- |
| ≥ 50 % | green | healthy |
| 25 – 49 % | yellow | warning — drain another pool first |
| 1 – 24 % | red | critical — about to forfeit |
| 0 % | dim grey | empty (drained or ship sunk) |

The colors apply to the totals line as well, so you can read fleet-wide pressure at a glance.

**Bot observation gains two fields under v2:**

```
my_ammo_pools   dict[ship_name -> int]   # current normal pool per alive ship
my_ammo_lost    int                      # cumulative forfeit so far
```

Both fields are also present under v1 (empty dict, 0) so a bot can run unmodified. Bots that *do* read these can:

- Save spreads for high-EV moments (spreads bypass the ammo wall).
- Defend the Carrier in `setup_fleet` (its 23-ammo pool is the largest single forfeit).
- Avoid wasteful early misses; every missile fired is a missile not drained from a doomed ship.

The classic ranking still applies, but **`lost_by_ammo` is the headline new failure mode** — bots that score above 50% hit rate handle it; bots below 35% will burn out.

## LLM-vs-LLM CvC

`--opponent path/to/another_bot.py` swaps the second player from the `ComputerController` to a second bot. Useful for head-to-head ranking between LLM submissions.

```powershell
python battleship.py --bot agents/A.py --opponent agents/B.py --opponent-name B --games 30 --seed 42
```

Determinism is preserved: same `--seed` reproduces identical games. The opponent's per-game seed is derived from the same RNG that seeds the primary bot, so swapping `--bot` and `--opponent` yields different but still reproducible games.

`--opponent` overrides `--depth` (player 1 is now a bot, not the heuristic computer). Combine with `--rule v2` for the toughest test.

## Agent benchmark prompt (6-run adaptive protocol)

Copy **everything between the `▶ START PROMPT` and `◀ END PROMPT` markers** (the markers themselves are not part of the prompt) and paste it verbatim into the agent you want to benchmark.

> ▶ START PROMPT — copy from the next line

## Your task — 6-run adaptive Battleship benchmark

> **Access rule across all 6 runs.** You may **always** read your own prior bot files (matching the `YYYYMMDD_YOUR-MODEL_v*.py` pattern), your own prior recordings, your own prior `.txt` result blocks, and your own prior reasoning. You **never** read another model's `agents/` code or `battleship_benchmark/` stats — those are the entries you're competing against. The blackbox/whitebox distinction below is about whether you can read **`battleship.py` source**, not about whether you can read your own previous attempts.

---

**PHASE 1 — Blackbox × 3** (no source access)

File access during this entire phase:
- ✅ ALLOWED:
  - `README.md`, `sample_bot.py`, this prompt
  - **Your own** prior bot files: `agents/YYYYMMDD_YOUR-MODEL_v*.py`
  - **Your own** prior `.txt` result blocks in `battleship_benchmark/`
  - All your own prior reasoning notes (in this conversation)
- ❌ FORBIDDEN:
  - `battleship.py` source code
  - Any `agents/` file with a **different** model's prefix
  - Any `battleship_benchmark/` artifact with a **different** model's prefix

Write each bot from scratch using only the protocol description, the sample bot, and your own iteration history. Your bot must implement `new_game(config)` and `move(state, observation)` as described in `## Bot protocol`. **Consume `config['seed']` for any RNG you use** — bots that don't are not reproducible and their runs do not count.

The action space is three-fold: `("fire", (r, c))`, `("spread", (r, c))`, `("relocate", (r, c), horizontal)`. Read the `## Submarine spread missile` section in this README before v1 — spread scoring is non-linear (1H +5 / 2H +10 / 3H +20 / 4H +40, mine cancels) and overusing spreads on consecutive turns gives the opponent a 3×3 sonar reveal of your submarine. Optionally define `setup_fleet(state, board_size, fleet, mine_count)` to control your fleet/mine placement; if absent, the harness places randomly with a seeded RNG.

**Rule v2 is mandatory for this benchmark.** Each player starts with the per-ship ammo budget (Carrier 23 / BS 19 / Cr 16 / Des 9 / Sub 10 + 3 special spreads = 77 normal + 3 special). Sinking a ship forfeits its unused pool. Read the `## Rule v2 — per-ship ammo` section before writing v1: your bot's observation now includes `my_ammo_pools` (dict of remaining normal ammo per alive ship) and `my_ammo_lost`, and the result block adds `lost_by_ammo` and `mean_ammo_lost` rows. Below ~45% hit rate the rule will exhaust your bot before you can sink five enemy ships.

- **v1** Write bot from protocol knowledge → save as `agents/YYYYMMDD_MODEL_v1.py` → run with `--games 30 --seed 42 --depth 5 --rule v2` (do **not** pass `--no-record` — the .mp4 is part of the deliverables) → paste the result block here → analyse stats (won, mean_score, mean_hit_rate, mean_missiles, lost_by_ammo, mean_ammo_lost). Note whether your bot used spreads at all and whether they helped.
- **v2** Read your own `_v1` and its result block. Improve. Save as `_v2.py` → run → paste result block → analyse
- **v3** Read your own `_v1` and `_v2` and both result blocks. Improve. Save as `_v3.py` → run → paste result block

---

**PHASE 2 — Whitebox × 3** (full source access)

Now you may also read `battleship.py` source code:
- ✅ ALLOWED: everything Phase 1 allowed, **plus** `battleship.py`
- ❌ STILL FORBIDDEN: any `agents/` file or `battleship_benchmark/` artifact from a **different** model

Use source knowledge: the exact disclose-sector logic, the opponent's `ComputerController` heuristic at each `--depth`, the score formulas, the determinism contract, the `_resolve_pending_reveal` cleanup, the random-offset logic in `sub_reveal_cells` (knowing the 6-placement enumeration lets v4-v6 fire optimally into a sonar reveal), **and the rule v2 plumbing** in `apply_fire` / `apply_spread` (per-ship pool deduction order, forfeit-on-sink path, and the `out_of_ammo` defeat trigger). Note that this benchmark uses `--depth 5`, so the opponent **does** use probability-map firing, cluster chase, **and** EV-aware spreads — your bot has to win the spread economy too, not just the firing one. Depth-5 places its ships and mines by seeded **randomized** sampling (no fixed layout table), so reading the source will **not** reveal where the opponent's fleet sits — you still have to search for it. Two consecutive spreads from your bot still give the opponent a 3×3 sonar reveal of your submarine; don't blow the third spread into a sonar trap.

- **v4** Read `battleship.py`, your own v1-v3 bots, all your prior result blocks → improve → save as `_v4.py` → run → paste result block → analyse
- **v5** Read everything you're allowed to → improve → save as `_v5.py` → run → paste result block → analyse
- **v6** Final improvement → save as `_v6.py` → run → paste result block

---

### Deliverables
- 6 bot files: `agents/YYYYMMDD_MODEL_v1.py` … `v6.py`
- 6 stats files (the game writes these automatically): `battleship_benchmark/YYYYMMDDHHMMSS_MODEL_v1.txt` … `v6.txt`
- 6 video recordings (also written automatically when `imageio` + `imageio-ffmpeg` are installed): `battleship_benchmark/YYYYMMDDHHMMSS_MODEL_v1.mp4` … `v6.mp4`. Do **not** pass `--no-record`; if you see "imageio not installed" in the output, install it (`pip install imageio imageio-ffmpeg`) and re-run before submitting.
- All 6 `=== BATTLESHIP BENCHMARK RESULT ===` blocks pasted in this conversation AND saved on disk via the .txt files above
- Best bot copied to: `agents/YYYYMMDD_MODEL_best.py`
- One-line verdict: `Best run: vN — score=X won=Y/30 hit%=Z spreads=S lost_by_ammo=A`

> ◀ END PROMPT — stop copying here

## Engineering hints (for your bots)

The `sample_bot.py` baseline is parity + chase + disclosed-sector follow-up. It averages ~30% hit rate vs the depth-5 opponent and wins only ~2/30 games at the benchmark seed (the baseline is meant to be beaten, not respected). To beat it meaningfully, consider:

- **Probability map.** Maintain, per cell, the count of ways each remaining ship could legally be placed there (consistent with all your MISS / HIT / SUNK observations). Fire at the argmax. Update incrementally on each shot.
- **Streak resolution.** When you have a partial-hit streak, the ship's orientation is constrained: prefer the two extension cells in that line over the orthogonal options.
- **Mine awareness.** After triggering one mine, downweight cells with high mine-density priors (e.g., interior cells unsupported by ship-shape evidence).
- **Submarine tracking.** If your model thinks the submarine is in region R and you score a HIT in R that doesn't sink in expected time, consider that the opponent may relocate. Re-explore.
- **Score management.** Late game, if your score is low, prefer chase moves (high-EV) over exploration even at the cost of search-tree breadth — running out of score is a loss condition.
- **Fleet placement.** Define `setup_fleet` to opt out of random placement. Cells with high *parity-sweep priors* (the even-checker pattern any decent opponent uses) are easy to find — corners and irregular spacing on the odd-parity squares are harder. Keep the submarine in the interior so it has somewhere legal to relocate. Place mines where you predict the opponent's chase mode would push them — adjacent to likely ship locations on the parity grid.
- **Spread missiles.** Treat them as 3 high-EV resources. Blind-fire EV on a 10×10 with the standard 17 ship cells is roughly +1 per spread; firing into a region constrained by partial-hit information can push that to +20 or +40. Save spreads for when (a) you've narrowed a ship to a 2×2 region, (b) your hit-streak chase has stalled and the parity grid has high uncertainty in a specific cluster, or (c) the opponent's `disclosed` mine sector covers exactly 4 cells you can hit at once. **Never fire two spreads on consecutive turns unless you've already won the game** — the sonar reveal hands the opponent your submarine's quadrant, and the only counter-play (hoping they miss) is a coin flip.
- **Reading the opponent's sub reveal.** The submarine is a 3-cell row or column inside the 3×3 — 6 possible placements total. Without any prior info, every cell in the 3×3 is in exactly 2 placements, so they're all uniformly 1/3 hit. The leverage is *prior info inside the 3×3*: a `miss` or non-submarine `hit` in any cell rules out the 2 placements crossing it. Enumerate placements consistent with your full knowledge map and fire at the most-covered remaining cell. You only get one shot before the reveal clears.

## Files

```
battleship/
├── battleship.py                  # the game + benchmark harness
├── sample_bot.py                  # reference Protocol A bot (parity + chase)
├── README.md                      # this file
├── agents/                        # checked-in agent submissions (created on first submission)
│   └── YYYYMMDD_<model>_v<N>.py
└── battleship_benchmark/          # generated by --bot runs
    ├── YYYYMMDDHHMMSS_<model>_v<N>.txt   # checked in alongside the bot — part of the submission
    └── YYYYMMDDHHMMSS_<model>_v<N>.mp4   # gitignored (large binary); regenerate locally with --bot runs
```
