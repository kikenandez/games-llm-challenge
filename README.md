# Games LLM Challenge

A suite of games repurposed as **discriminating benchmarks for LLM coding
ability**. The idea: ask a language model to *write a bot* that plays a game
well under a hard resource constraint, run that bot deterministically against a
fixed opponent, and read the score. The game becomes a probe for capabilities
that function-completion benchmarks miss — long-horizon strategy, reasoning
under partial information, and the discipline to stop iterating at the right
moment.

This repo is the public, *proved* subset of a larger private collection. A game
graduates here only once its challenge is clearly defined and shown to
discriminate between models. **[Battleship](battleship/)** is the first; more
will follow.

---

## Why a game makes a good LLM benchmark

Most coding benchmarks measure whether a model can emit one correct function.
This suite measures something harder and more predictive of real agentic work:
can a model **design, implement, and iteratively refine a strategy** from
numerical feedback?

The design goal is **discrimination**. If every model clears it, it tells us
nothing — so each game is tuned to stay hard enough to separate strong models
from weak ones, and the top opponent is *ratcheted* upward as models improve
(see below).

## The methodology

Four moving parts, reusable across every game in the suite:

1. **A hard-constrained task.** The game is augmented past its classic rules to
   create reasoning pressure — resource budgets that turn waste into a loss
   condition, partial observability, a reacting opponent. A model that writes
   clean code can still fail to reach a working strategy.

2. **A deterministic harness.** `same seed + same bot + same opponent ⇒
   byte-identical result block`. "Did the new model actually get better?"
   becomes a diff, not a vibe. Every bot must consume the provided seed.

3. **A structured feedback loop.** Each run emits a compact, machine-readable
   result block the model reads as feedback between revisions:

   ```
   === BATTLESHIP BENCHMARK RESULT ===
   won:              5 / 30
   lost_by_ammo:     22 / 30
   mean_hit_rate:    29.66
   score:            4369
   ===
   ```

4. **An adversarial judge that ratchets.** The fixed opponent has frozen,
   human-playable difficulty tiers plus a top "ratchet" tier that absorbs the
   strongest techniques each round of submissions reveals. Bots train against
   tier N-1 and are scored against tier N, so the gap that makes the comparison
   interesting never closes.

### The 6-run adaptive protocol

Each model gets one prompt and produces six bot versions in two phases:

- **Phase 1 — Blackbox (v1–v3).** Write the bot from the protocol description
  and the sample bot only — *no access to the game source*. After each version:
  run a fixed batch at a fixed seed, read the result block, infer the next
  improvement.
- **Phase 2 — Whitebox (v4–v6).** The model may now read the game source — the
  exact opponent heuristic, score formulas, ammo plumbing — and exploit it.

A model may read **its own** prior bots, results, and reasoning, but never
another model's. Every bot consumes the seed, so runs are reproducible.

---

## Worked example: Battleship

A 10×10 Battleship variant with per-ship ammo budgets, hidden mines, a
relocating submarine, and non-linear spread missiles — see
**[battleship/README.md](battleship/README.md)** for the full rules and the
copy-pasteable agent prompt.

Run a bot against the benchmark:

```powershell
python battleship.py --bot agents/<bot>.py --games 30 --seed 42 --depth 5 --rule v2
```

### A cross-model round (2026-05-26, 7 LLMs, depth-3)

Best-of-six score, 30 games, seed 42:

| Rank | Model | Best | Score | Won | Hit% | lost_by_ammo |
|------|-------|------|------:|-----|-----:|-------------:|
| 1 | Codex | v6 | **7528** | 30/30 | 47.9 | 0 |
| 2 | gpt-5 | v6 | 7234 | 30/30 | **50.3** | 0 |
| 3 | claude-opus-4-7 | v4 | 7219 | 29/30 | 49.3 | 1 |
| 4 | Raptor | v4 | 7118 | 29/30 | 43.9 | 0 |
| 5 | opus-4-7 (May) | v5 | 7003 | 30/30 | 43.9 | 0 |
| 6 | gpt-5-codex | v3 | 6959 | 30/30 | 42.9 | 0 |
| 7 | claude-haiku-4-5 | v6 | 4964 | 10/30 | 30.4 | 15 |

Full write-up: **[battleship/REPORT_20260526.md](battleship/REPORT_20260526.md)**.

### What the benchmark surfaced

- **Six of seven cleared the baseline; only haiku failed** — and it failed
  *conceptually*, never reaching a real probability map even after six rounds of
  self-feedback. A capability ceiling, not a tuning gap.
- **The strong models converged on the same core** — a probability map over
  legal ship placements, hit-streak orientation locking, disclosed-sector
  follow-up. Convergence is itself a signal: these are the *correct* ideas, and
  weak models simply don't find them.
- **The decisive edge was knowing when to stop.** *Monotone climbers* (Codex,
  gpt-5) improved every run; *mid-iteration peakers* hit their best at v4/v5 then
  regressed by over-engineering in the whitebox phase. Recognizing you're
  already at the optimum is a measurable skill.

Depth-3 stopped discriminating once six models bunched at 7000–7500, so the
opponent was ratcheted up. The current evaluation tier is **depth-5**, whose
randomized placement closes a white-box layout exploit that let depth-4 be
cracked to 100% hit rate (see
[battleship/CHANGELOG-depth5.md](battleship/CHANGELOG-depth5.md)).

---

## Repository layout

```
README.md            you are here — the methodology + game index
battleship/          first proved challenge: game, harness, sample bot, results
  README.md          rules, bot protocol, agent benchmark prompt
  battleship.py      game + deterministic benchmark harness + AI opponent
  sample_bot.py      reference bot — copy this to start
  agents/            real model submissions (v1..v6 per model)
  battleship_benchmark/   result blocks (.txt) from past runs
.claude/skills/      the methodology as reusable playbooks
  game-bot-benchmarks/    harness conventions: protocols, determinism, scoring
  ai-opponent-ratchet/    how the top opponent is upgraded over time
```

## Game index

| Game | Axis it probes | Status |
|------|----------------|--------|
| [battleship](battleship/) | Adversarial play under partial observability | ✅ active |
| *more* | — | coming as each is proved |

## Requirements

- Python 3.10+
- `pygame` (interactive client + benchmark renderer)
- `imageio` + `imageio-ffmpeg` *(optional)* — benchmark mp4 recording

```powershell
pip install pygame imageio imageio-ffmpeg
```

## License

[MIT](LICENSE) © 2026 kikenandez
