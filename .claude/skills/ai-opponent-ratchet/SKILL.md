---
name: ai-opponent-ratchet
description: Use when iterating on a benchmark game's top-tier AI opponent — the "live target" that gets ratcheted up against new LLM bot submissions over time. Triggers on requests like "improve depth N", "ratchet up", "review the new LLM submissions for <game>", "bump <game> AI to vX.Y", "add a new game with LLM challenge", or anything that changes the top-difficulty AI opponent in a benchmark game. Currently active for `battleship` (`--depth 5`). New games can opt in by adding an entry to the per-game registry below. Skip this skill for purely visual changes, frozen lower-tier AI code paths, one-off bug fixes, or single-player games where there is no opponent to ratchet.
---

# AI-opponent ratchet — long-running improvement loop

Some games in this repo ship an AI opponent split into two parts:

* **Frozen tiers (1..N-1).** Heuristic difficulty levels that stay
  fixed forever. Humans pick whichever suits their skill. The highest
  *frozen* tier is **hard-but-fair** — a skilled human (regular player
  who knows the rules) should win ~30-50% of games against it, an
  absolute beginner ~10-20%. We measure this empirically once per
  game during design and lock it.

* **Ratchet tier N.** A live target that gets upgraded as new rounds
  of LLM submissions reveal techniques worth porting. The objective:
  tier N converges on the strongest play we have ever encountered,
  generalised across multiple bots.

The ratchet tier is **the judge**, not the LLMs' training opponent.
LLM submissions train against tier N-1 (the highest frozen tier) and
are *evaluated* against tier N. Letting bots train against tier N
directly would close the gap that makes the comparison interesting.

## Trigger

Use this skill when:

- A new round of LLM bot submissions has arrived in a game's `agents/`
  folder and the user wants to harvest techniques.
- The user asks "improve depth N", "ratchet up", "make the computer
  harder", or "review the new submissions" for a ratcheted game.
- A diagnostic shows the top tier losing badly against new bots and the
  user wants the gap closed.
- A new benchmark game is being added and needs to opt into the ratchet
  pattern (see "Adding a new game" below).
- The user asks to **freeze the ratchet** for a game that has plateaued.

## Human difficulty preservation — non-negotiable rule

The ratchet must NEVER come at the cost of human play feel. Concretely:

1. **Never ratchet a frozen tier.** Lower tiers (1..N-1) are read-only
   from this skill's perspective. If a change would also touch them
   (refactor, etc.), confirm with the user first.

2. **The ratchet tier is opt-in.** The default difficulty in
   human-vs-computer mode should NOT be tier N. Default to the highest
   frozen tier so casual players get a fair fight without choosing
   anything.

3. **Document the human-friendly tier.** Each game's per-game registry
   entry below must list which tier is "hard-but-fair-for-humans" and
   the rough win-rate target.

4. **Test play feel after every bump.** Before committing a new tier-N
   version, the user should be able to play one or two human-vs-tier-N
   games. If the experience is "I can't even land a hit", that's fine
   for a ratchet (it's optional). But if a tier-N change accidentally
   changes how tier N-1 plays, that's a regression — reject and narrow.

5. **Tier N reaches "near-optimal" not "unbeatable."** A skilled human
   with patience may still win occasionally against tier N. We are
   matching the best LLM bot, not adding cheats (no peeking at hidden
   information, no extra ammo, no rule violations).

## Workflow

1. **Inventory the round.** List `<game>/agents/*.py` files with
   timestamps from the new round. Match against
   `<game>/<game>_benchmark/*.txt` to get a power ranking by `score`
   and `won`.

2. **Spawn an Explore agent on the top 2-3 final-version bots.**
   Hand-write the prompt; do not delegate the brief. Required output:
   - For each bot, list distinctive techniques.
   - Identify techniques used by **≥ 2 independent bots** (the "common
     core") vs single-bot quirks.
   - Citations with line numbers so we can verify before porting.

3. **Apply the "≥ 2 bots" rule strictly.** Only port a technique if it
   shows up in at least two bots, OR if it is a clearly general
   principle (e.g., "argmax of probability", "lock orientation when
   you have 2 collinear hits"). Single-bot quirks stay out — they
   often overfit. Past examples (battleship):
   - Hybrid spread threshold (low in chase, high blind) — adopted, ≥ 2
     bots had it.
   - "Mines always on even-parity cells" — rejected; only one bot did
     it, and it doesn't generalise.

4. **Validate against prior rounds before committing.** Every change
   must NOT regress on bots from earlier rounds. Checklist:
   - Run tier N against this round's best bot (target).
   - Run against the previous round's best bot (regression-1).
   - Run against the round-before-that's best bot (regression-2),
     if archived.
   - If any prior round drops by more than 2 wins / 30, reject the
     change or narrow it.

5. **Bump the version constant.** Use semver-ish: `N.X` for a major
   upgrade, `N.X.Y` for a patch. Add one line to that game's
   `CHANGELOG-depth<N>.md` describing what changed and the
   head-to-head deltas. Create that file on the first bump if it
   doesn't exist.

6. **Commit with the new version in the title.** Convention:
   `<game>: depth N vX.Y — <one-sentence what changed>`. Body lists
   head-to-head numbers vs each tracked bot.

## Anti-overfit guardrails

- **Don't memorise specific layouts/openings an LLM used.** Adopt the
  *principle*, not byte-for-byte coordinates. If our config mirrors
  one bot's exactly, the next round will find and exploit that
  fingerprint.
- **Don't tune thresholds to a single seed.** When a threshold change
  shifts win rate by ±1 game / 30 at seed=42, treat as noise unless
  you've also run at seed=7, seed=99, etc.
- **Don't grow setup tables (layouts, openings, presets) past ~6
  entries.** More entries = each is exercised by fewer test seeds
  during validation = brittle.
- **Don't break determinism.** Every change must preserve "same seed +
  same bot + same depth = identical outcome". Test by running the
  same command twice and diffing the result blocks.
- **Don't change the LLM training prompt.** If the prompt currently
  says `--depth N-1`, leave it. Bots that train against tier N would
  invalidate the head-to-head comparison.

## Stop condition

The ratchet plateaus when **two consecutive rounds bring no portable
new techniques** (everything either fails the ≥-2-bots test or
regresses prior rounds in validation). At that point:

- Set the version constant to a stable major (e.g., `5.5-stable`).
- Document the techniques in this skill's per-game registry section.
- The benchmark's interesting comparison shifts from "win rate" to
  *score margin* against tier N, or graduates to a tighter rule
  (e.g., a smaller ammo budget) to reopen the ceiling.

## Adding a new game to the ratchet

When a benchmark game first acquires an LLM challenge:

1. **Confirm the game has multi-tier AI.** Single-player games do
   **not** fit the ratchet — skip them. Adversarial games (battleship,
   connect4) and role-asymmetric games (mastermind code-maker) do.

2. **Lock the frozen tiers.** Make sure tiers 1..N-1 are heuristic
   and *never get touched* by ratcheting. Document the
   highest-frozen tier's human win-rate target.

3. **Introduce a version constant** in the game's main module
   (e.g., `DEPTH<N>_VERSION = "<N>.0"`).

4. **Surface the version in the result block** so prior runs can be
   distinguished. Add a row like
   `_format_kv("depth_<N>_version", DEPTH<N>_VERSION)` when
   `args.depth >= N` and not running LLM-vs-LLM.

5. **Seed `<game>/CHANGELOG-depth<N>.md`** with the initial v<N>.0
   description.

6. **Add an entry to the per-game registry below.**

7. **Make sure the agent benchmark prompt in
   `<game>/README.md` targets tier N-1**, not tier N.

## Per-game registry

### battleship — ACTIVE

- Ratchet tier: `--depth 5`, `ComputerController` class in
  `battleship/battleship.py`. (Was `--depth 4`; the 2026-06-11 round
  showed depth-4's fixed `_DEPTH4_LAYOUTS` table was fully white-box
  exploitable — two bots hit 30/30 at 95-100% hit rate by mirroring
  the table and identifying the live layout in 2-3 probes. Depth-5
  reuses depth-4's firing engine but replaces the table with
  full-space randomized placement; see `CHANGELOG-depth5.md`.)
- **Depth-4 is now FROZEN** — a known-cracked tier kept for
  regression reference. Do not edit its layout table or firing code.
- Version constant: `DEPTH5_VERSION` (currently `5.0`); appears as
  `depth_5_version` in result blocks when `--depth 5` and no
  `--opponent`. (Depth-4 still emits `depth_4_version` = `4.2`.)
- **Human-friendly tier:** `--depth 3` (parity sweep + neighbor chase
  + reactive submarine relocation). Skilled human win-rate target:
  ~35-50%. This is the human-vs-computer default.
- Per-version changelog: `battleship/CHANGELOG-depth5.md` (depth-5),
  `battleship/CHANGELOG-depth4.md` (frozen depth-4 history).
- LLM training prompt: `battleship/README.md` `## Agent benchmark
  prompt` mandates `--rule v2 --depth 3` (unchanged). Evaluation is
  now against `--depth 5`.
- Placement: depth-5 uses randomized full-space rejection sampling
  (`_depth5_place`) — there is intentionally NO enumerable layout
  table. The old `≤ 6 entries in _DEPTH4_LAYOUTS` limit applies only
  to the frozen depth-4 tier; do not add a table to depth-5.
- Determinism check: `python battleship.py --bot <path>
  --games 30 --seed 42 --depth 5 --rule v2`; same arguments must
  reproduce the same result block byte-for-byte.

## Output expected from this skill

When invoked, produce in order:

1. A short ranked list of candidate techniques harvested from the new
   round (≤ 6 items, each with bot citations).
2. The shortlist after applying the ≥-2-bots filter and the human-
   difficulty guardrail (anything that regresses the human-friendly
   tier is rejected here).
3. A patch plan listing the 2-4 changes you intend to make to the
   tier-N code (not the diff yet — the plan).
4. Wait for user approval before writing code, then implement.
5. Run validation against prior rounds. Report deltas.
6. If validation passes, bump the version constant and prepare commit.

If validation fails, report which prior bot regressed and propose a
narrower change (or recommend rejecting the technique).
