---
name: game-bot-benchmarks
description: Use when writing or modifying a bot/agent for one of the benchmark games, when designing a new benchmark game, when interpreting result blocks or comparing model performance across games, or when explaining what specific LLM weakness a given game tests. Triggers on requests like "write a bot for X", "improve agents/...", "add a new benchmark", "compare these runs", "why does my bot score badly on Y", or any work touching `sample_bot.py`, the `agents/` folder, or `<game>_benchmark/` output.
---

# Bot benchmarks — purpose & protocols

Each game in this repo doubles as an **LLM benchmark**: a model is asked to
write a bot that plays well under a hard resource constraint, the bot runs
deterministically against a fixed opponent, and the score becomes a probe for
capabilities that function-completion benchmarks miss. Each game is chosen to
stress a *different* failure mode of language models, so the suite as a whole
exposes weaknesses no single game would.

The currently published challenge is **battleship** — adversarial play under
partial observability (maintain a probability map over remaining ships from a
MISS / HIT / SUNK / MINE / DISCLOSED feedback stream, decide when to chase vs.
explore, and manage a finite ammo budget). More games join as each is proved
to discriminate; when adding one, follow the conventions below so its harness,
result block, and prompt match the existing shape.

---

## The two harness protocols

A benchmark bot talks to the harness one of two ways. Pick the one that fits
the game's tempo.

### Protocol A — in-process Python import

The bot is a `.py` file the harness `import`s and calls directly. Used by
turn-based and one-shot-plan games (battleship is one). Typical entry points:

```python
def new_game(config: dict) -> object:
    """Called once per game. config carries seed + game params.
       Return any state object the harness passes back to the move hook."""

def move(state, observation) -> action:
    """Called each turn with the current observation; return the action."""
```

Pros: zero IPC overhead, full Python access. Cons: bot must be Python.

### Protocol B — subprocess + line-delimited JSON

The harness launches the bot as a child process and exchanges one JSON line
per tick. Used by real-time games where a language-agnostic bot is desirable:

```
game  → bot stdin :  {"frame":12,"score":30,"state":[...], ...}\n
bot   → game stdout:  42\n          ← submit answer 42
                      \n            ← skip this tick
```

- **Default timeout: 5 s per reply** (`--external-timeout=N` to tune).
- Empty reply or timeout → skipped tick.
- The game **pauses while waiting for the reply** — fairness across fast and
  slow models. A slow LLM takes longer wall-clock but doesn't lose to game
  movement during its turn.

Pros: language-agnostic (Node, shell, anything that does line I/O). Cons:
per-tick JSON serialization cost.

---

## Determinism contract (non-negotiable)

Same `--seed` + same bot = identical run, frame-for-frame, on any
machine. This is what makes v1..v6 comparable.

- Game seeds every RNG with `random.Random(seed)`.
- Game passes `seed` to the bot via `config['seed']` or a JSON field —
  bots that use RNG **must** consume it or their runs are not
  reproducible.
- Engine search is **fixed-depth**, never time-bounded. Time-bounded
  search is non-deterministic across machines.
- Gameplay never reads `time.time()` — only frame counters. (Wall
  clock is only used by the recorder.)

---

## CLI flags (uniform across all bot games)

```
python <game>.py --bot <path>          # bot file or executable
                 --model <name>        # label for output files
                 --run <tag>           # e.g. v1, v2, best
                 --games <N>           # number of games
                 --seed <int>          # RNG seed
                 --no-record           # skip mp4 recording
                 --depth <N>           # opponent strength (adversarial games)
                 --external-timeout=N  # subprocess (Protocol B) games only
```

A run produces two artifacts in `<game>_benchmark/`:

- `YYYYMMDDHHMMSS_<model>_<run>.txt` — structured result block.
- `YYYYMMDDHHMMSS_<model>_<run>.mp4` — recording (skipped if `--no-record`
  or imageio missing).

---

## The result block (machine-parseable)

Every benchmark emits a fixed-width block to stdout *and* writes it
verbatim to the `.txt`. The aggregator depends on this exact shape:

```
=== <GAME> BENCHMARK RESULT ===
model:            claude-opus-4-7
run:              v3
seed:             42
games:            50
won:              47 / 50
mean_<metric>:    5.84
score:            4940
===
```

Rules:
- Keys are lowercase, snake_case, end with `:`.
- Values start at column 18 (so `key:` + spaces + value aligns).
- No trailing punctuation on values.
- Per-game extra fields are fine, but the four anchors (`model`, `run`,
  `seed`, `score`) are mandatory and must keep these names.

---

## Adaptive 6-run benchmark protocol

Each benchmark game's README ships a copy-pasteable prompt block that
asks the runner LLM to produce 6 versions of a bot (`v1`..`v6`),
running each, examining the result block, and iterating. The prompt is
identical in shape across games — only the rules differ. When adding
a new benchmark game, generate this section by adapting an existing
README's "Agent benchmark prompt" verbatim.

The convention: `<model>_best.py` is a copy of whichever vN scored
highest, kept around as the canonical entry for that model.

The protocol splits access into two phases — **blackbox** (v1–v3, spec +
sample bot only) then **whitebox** (v4–v6, full game source) — to separate
*reasoning from spec* from *exploitation of implementation*. A model may read
its own prior bots and results, but never another model's.

---

## Where to look

- Per-game protocol details: each game's `README.md` has a "Bot
  protocol" section.
- Reference bots: every bot game has a `sample_bot.py` at the root of
  its directory — start by copying that, not by writing from scratch.
- Existing agent submissions: each game's `agents/` folder has
  successful runs from real models you can study.
- The top opponent's improvement loop: see the **ai-opponent-ratchet**
  skill.

## When proposing a new benchmark

Before writing code, answer:

1. **Which LLM weakness does it target that existing games don't cover?**
2. **Which protocol does it use** (A in-process, or B subprocess+JSON)?
3. **What's the headline metric?** Wins are rarely enough — combine
   with something like "mean turns", "% optimal", "inconsistent count",
   "score" so weak and strong bots are distinguishable.
4. **Is the game deterministic given a seed?** If not, redesign it
   until it is.

If you can't answer (1) cleanly, the new benchmark is likely
redundant — pick a different game.
