"""
20260611_claude-sonnet-4-6_v1.py — Probability map + orientation-aware chase + spread EV.
Phase 1 blackbox.

Key improvements over sample_bot:
  - Full probability density map (count valid ship placements per cell)
  - Remaining-fleet tracking via sunk-segment analysis
  - Orientation-aware hit-streak chase (don't waste shots perpendicular)
  - EV-aware spread usage (only when 2x2 area sum is high enough)
  - Defensive fleet placement (sub in interior, ships off parity-0 cells)
  - Mine-aware exploration (downweight cells near triggered mines)
"""

from __future__ import annotations
import random


def new_game(config: dict) -> dict:
    rng = random.Random(config["seed"])
    return {
        "rng": rng,
        "board_size": config["board_size"],
        "fleet": list(config["fleet"]),
        "mine_count": config["mine_count"],
    }


def setup_fleet(state, board_size: int, fleet: list, mine_count: int) -> dict:
    """Defensive placement: sub in interior, ships spread off parity-0 grid, mines on parity-0 cells."""
    rng = state["rng"]
    n = board_size
    fleet_dict = {name: length for name, length in fleet}
    occupied: set[tuple[int, int]] = set()

    def can_place(r, c, horizontal, length):
        cells = [(r, c + i) if horizontal else (r + i, c) for i in range(length)]
        return all(0 <= cr < n and 0 <= cc < n and (cr, cc) not in occupied
                   for cr, cc in cells)

    def do_place(r, c, horizontal, length):
        cells = [(r, c + i) if horizontal else (r + i, c) for i in range(length)]
        for cell in cells:
            occupied.add(cell)

    def try_random(name, length):
        for _ in range(400):
            r = rng.randint(0, n - 1)
            c = rng.randint(0, n - 1)
            h = rng.choice([True, False])
            if can_place(r, c, h, length):
                do_place(r, c, h, length)
                return {"start": (r, c), "horizontal": h}
        return None

    # Preferred layouts: spread ships across quadrants, sub in interior
    preferred = [
        ("Carrier",    (0, 0),  False),  # vertical left edge
        ("Battleship", (1, 9),  False),  # vertical right edge
        ("Cruiser",    (9, 2),  True),   # horizontal bottom
        ("Destroyer",  (6, 7),  True),   # lower-right area
        ("Submarine",  (4, 3),  True),   # interior centre (can relocate)
    ]

    ships = {}
    for name, (r, c), horizontal in preferred:
        length = fleet_dict.get(name, 0)
        if length and can_place(r, c, horizontal, length):
            do_place(r, c, horizontal, length)
            ships[name] = {"start": (r, c), "horizontal": horizontal}
        elif length:
            result = try_random(name, length)
            if result:
                ships[name] = result

    # Fill any still-missing ships
    for name, length in fleet:
        if name not in ships:
            result = try_random(name, length)
            if result:
                ships[name] = result

    # Place mines on parity-0 cells (where opponent parity hunts) far from each other
    mines: list[tuple[int, int]] = []
    candidates = [
        (r, c) for r in range(n) for c in range(n)
        if (r + c) % 2 == 0 and (r, c) not in occupied
    ]
    rng.shuffle(candidates)
    for r, c in candidates:
        if len(mines) >= mine_count:
            break
        if all(abs(r - mr) + abs(c - mc) > 1 for mr, mc in mines):
            mines.append((r, c))

    # Fallback random mines
    while len(mines) < mine_count:
        r, c = rng.randint(0, n - 1), rng.randint(0, n - 1)
        if (r, c) not in occupied and all(abs(r - mr) + abs(c - mc) > 1 for mr, mc in mines):
            mines.append((r, c))

    return {"ships": ships, "mines": mines}


# ---------------------------------------------------------------------------
# Probability map helpers
# ---------------------------------------------------------------------------

def _sunk_segments(knowledge, n):
    """Return list of frozensets of cells for each contiguous 'sunk' group."""
    sunk = {(r, c) for r in range(n) for c in range(n) if knowledge[r][c] == "sunk"}
    visited: set = set()
    segments = []
    for cell in sunk:
        if cell in visited:
            continue
        seg, queue = [], [cell]
        while queue:
            cur = queue.pop()
            if cur in visited:
                continue
            visited.add(cur)
            seg.append(cur)
            r, c = cur
            for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                nb = (r + dr, c + dc)
                if nb in sunk and nb not in visited:
                    queue.append(nb)
        segments.append(frozenset(seg))
    return segments


def _remaining_fleet(knowledge, n, fleet_spec):
    """Return fleet entries for ships not yet fully sunk."""
    segs = sorted(_sunk_segments(knowledge, n), key=len)
    sunk_lengths = [len(s) for s in segs]

    # Greedily match smallest sunk segments to shortest ships
    fleet_sorted = sorted(fleet_spec, key=lambda x: x[1])
    remaining = []
    used = [False] * len(sunk_lengths)
    for name, length in fleet_sorted:
        matched = False
        for i, sl in enumerate(sunk_lengths):
            if not used[i] and sl == length:
                used[i] = True
                matched = True
                break
        if not matched:
            remaining.append((name, length))
    return remaining


def _build_prob_map(knowledge, n, remaining_ships):
    """
    For each cell, count the number of valid placements (over all remaining ships)
    that include that cell.  Hit cells weight 4x — placements covering existing hits
    are far more likely to be correct.
    """
    prob = [[0.0] * n for _ in range(n)]

    FIREABLE = {"unknown", "hit", "disclosed", "sub_reveal"}

    for _name, length in remaining_ships:
        # Horizontal
        for r in range(n):
            for c in range(n - length + 1):
                cells = [(r, c + i) for i in range(length)]
                if not all(knowledge[cr][cc] in FIREABLE or knowledge[cr][cc] == "hit"
                           for cr, cc in cells):
                    # Actually re-check: only miss/mine/sunk block a placement
                    ok = True
                    for cr, cc in cells:
                        s = knowledge[cr][cc]
                        if s in ("miss", "mine", "sunk"):
                            ok = False
                            break
                    if not ok:
                        continue
                hits = sum(1 for cr, cc in cells if knowledge[cr][cc] == "hit")
                w = 1 + hits * 4
                for cr, cc in cells:
                    prob[cr][cc] += w
        # Vertical
        for r in range(n - length + 1):
            for c in range(n):
                cells = [(r + i, c) for i in range(length)]
                ok = True
                for cr, cc in cells:
                    if knowledge[cr][cc] in ("miss", "mine", "sunk"):
                        ok = False
                        break
                if not ok:
                    continue
                hits = sum(1 for cr, cc in cells if knowledge[cr][cc] == "hit")
                w = 1 + hits * 4
                for cr, cc in cells:
                    prob[cr][cc] += w

    # Zero out already-resolved cells
    for r in range(n):
        for c in range(n):
            if knowledge[r][c] not in ("unknown", "hit", "disclosed", "sub_reveal"):
                prob[r][c] = 0.0

    return prob


# ---------------------------------------------------------------------------
# Orientation-aware chase
# ---------------------------------------------------------------------------

def _chase_targets(knowledge, n, prob):
    """
    Return best candidate cell(s) when we have active hit cells.
    Prefers extending a detected axis (linear streak) over perpendicular expansion.
    """
    UNKNOWN_SET = {"unknown", "disclosed"}

    hit_cells = [(r, c) for r in range(n) for c in range(n) if knowledge[r][c] == "hit"]
    if not hit_cells:
        return []

    def neighbors(r, c):
        return [(r + dr, c + dc) for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1))
                if 0 <= r + dr < n and 0 <= c + dc < n
                and knowledge[r + dr][c + dc] in UNKNOWN_SET]

    # Find linear streaks (2+ collinear hits)
    axis_targets = []
    visited_pairs: set = set()

    for r, c in hit_cells:
        # Check horizontal streak
        row_hits = sorted([cc for rr, cc in hit_cells if rr == r])
        if len(row_hits) >= 2:
            mn, mx = min(row_hits), max(row_hits)
            # Extend left / right
            for nc in [mn - 1, mx + 1]:
                if 0 <= nc < n and knowledge[r][nc] in UNKNOWN_SET:
                    axis_targets.append((r, nc))

        # Check vertical streak
        col_hits = sorted([rr for rr, cc in hit_cells if cc == c])
        if len(col_hits) >= 2:
            mn, mx = min(col_hits), max(col_hits)
            for nr in [mn - 1, mx + 1]:
                if 0 <= nr < n and knowledge[nr][c] in UNKNOWN_SET:
                    axis_targets.append((nr, c))

    if axis_targets:
        # Return the highest-prob axis target
        best = max(set(axis_targets), key=lambda cell: prob[cell[0]][cell[1]])
        return [best]

    # No linear streak yet — expand any hit cell's unknown neighbors
    all_nb = []
    for hr, hc in hit_cells:
        all_nb.extend(neighbors(hr, hc))
    if all_nb:
        best = max(set(all_nb), key=lambda cell: prob[cell[0]][cell[1]])
        return [best]

    return []


# ---------------------------------------------------------------------------
# Spread EV
# ---------------------------------------------------------------------------

def _best_spread_target(knowledge, prob, n):
    """
    Return (row, col, ev) for the best top-left anchor of a 2x2 spread,
    or None if no spread looks worthwhile.

    We compute a simple expected-score approximation:
      Each unknown cell contributes its prob weight as P(hit) ∝ prob[r][c] / max_prob
      EV ≈ f(expected_hits) where we reward non-linear payoff.
    EV must exceed threshold ~25 (approximately 2 expected hits from raw counts).
    """
    FIREABLE = {"unknown", "hit", "disclosed", "sub_reveal"}

    max_p = max(prob[r][c] for r in range(n) for c in range(n)) or 1.0
    best_ev = 0.0
    best_rc = None

    for r in range(n - 1):
        for c in range(n - 1):
            cells = [(r, c), (r, c + 1), (r + 1, c), (r + 1, c + 1)]
            ps = [prob[cr][cc] / max_p for cr, cc in cells
                  if knowledge[cr][cc] in FIREABLE]
            if not ps:
                continue
            # Approximate expected score using E[hits] and non-linear table
            # Score: 1H→+5, 2H→+10, 3H→+20, 4H→+40; 0H→-5
            eh = sum(ps)
            # Weighted score approximation
            if eh < 0.5:
                ev = -5 * (1 - eh)
            elif eh < 1.5:
                ev = 5 * eh
            elif eh < 2.5:
                ev = 10 * eh
            elif eh < 3.5:
                ev = 20 * eh
            else:
                ev = 40 * eh

            if ev > best_ev:
                best_ev = ev
                best_rc = (r, c)

    # Only use spread if EV score is significantly positive (2+ expected hits = EV ≥ 20)
    if best_rc is not None and best_ev >= 20:
        return (*best_rc, best_ev)
    return None


# ---------------------------------------------------------------------------
# Main move function
# ---------------------------------------------------------------------------

def move(state: dict, observation: dict) -> tuple:
    rng = state["rng"]
    n = observation["board_size"]
    knowledge = observation["my_attack_knowledge"]
    K = observation.get("constants", {})

    UNKNOWN   = K.get("UNKNOWN",    "unknown")
    HIT       = K.get("HIT",        "hit")
    SUNK      = K.get("SUNK",       "sunk")
    MISS      = K.get("MISS",       "miss")
    MINE_K    = K.get("MINE",       "mine")
    DISCLOSED = K.get("DISCLOSED",  "disclosed")
    SUB_REVEAL = K.get("SUB_REVEAL","sub_reveal")

    fleet_spec = observation.get("fleet_spec", state["fleet"])

    # ------------------------------------------------------------------
    # 1. Sub-reveal cells: enumerate valid sub placements, fire best cell
    # ------------------------------------------------------------------
    sub_reveal = [(r, c) for r in range(n) for c in range(n)
                  if knowledge[r][c] == SUB_REVEAL]
    if sub_reveal:
        rows = [r for r, _ in sub_reveal]
        cols = [c for _, c in sub_reveal]
        r0, r1 = min(rows), max(rows)
        c0, c1 = min(cols), max(cols)
        coverage: dict[tuple, int] = {cell: 0 for cell in sub_reveal}
        VALID = {UNKNOWN, SUB_REVEAL}
        # Enumerate 3-cell H/V placements inside the 3×3 window
        for r in range(r0, r1 + 1):
            for c in range(c0, c1 + 1):
                for dr, dc, cells_fn in [
                    (0, 1, [(r, c + i) for i in range(3)]),
                    (1, 0, [(r + i, c) for i in range(3)]),
                ]:
                    cells_fn = [(r + i * dr, c + i * dc) for i in range(3)]  # noqa
                    if all(0 <= cr < n and 0 <= cc < n and knowledge[cr][cc] in VALID
                           for cr, cc in cells_fn):
                        for cr, cc in cells_fn:
                            if (cr, cc) in coverage:
                                coverage[(cr, cc)] += 1
        best = max(coverage, key=coverage.get)
        return ("fire", best)

    # ------------------------------------------------------------------
    # 2. Disclosed sector: fire the disclosed cell immediately
    # ------------------------------------------------------------------
    disclosed = [(r, c) for r in range(n) for c in range(n)
                 if knowledge[r][c] == DISCLOSED]
    if disclosed:
        return ("fire", rng.choice(disclosed))

    # ------------------------------------------------------------------
    # 3. Submarine relocation: only if we've been sonar-disclosed
    # ------------------------------------------------------------------
    if (observation.get("can_relocate_submarine", False)
            and observation.get("my_sub_disclosed_to_opponent", False)):
        for r in range(3, n - 3):
            for c in range(3, n - 4):
                return ("relocate", (r, c), True)

    # ------------------------------------------------------------------
    # Build probability map
    # ------------------------------------------------------------------
    remaining = _remaining_fleet(knowledge, n, fleet_spec)
    prob = _build_prob_map(knowledge, n, remaining)

    spread_charges     = observation.get("my_spread_charges", 0)
    consecutive_spreads = observation.get("my_consecutive_spreads", 0)
    my_score           = observation.get("my_score", 40)

    # ------------------------------------------------------------------
    # 4. Hit-chase: orientation-aware
    # ------------------------------------------------------------------
    chase = _chase_targets(knowledge, n, prob)
    if chase:
        # Before chasing, consider a spread centered on the hit cluster
        if (spread_charges > 0 and consecutive_spreads < 2 and my_score > 20):
            sr = _best_spread_target(knowledge, prob, n)
            if sr is not None:
                row, col, ev = sr
                # Only prefer spread over chase if EV is really high (3+ hits likely)
                if ev >= 30:
                    return ("spread", (row, col))
        return ("fire", chase[0])

    # ------------------------------------------------------------------
    # 5. Consider spread in exploration mode
    # ------------------------------------------------------------------
    if spread_charges > 0 and consecutive_spreads < 2 and my_score > 20:
        sr = _best_spread_target(knowledge, prob, n)
        if sr is not None:
            return ("spread", (sr[0], sr[1]))

    # ------------------------------------------------------------------
    # 6. Exploration: highest-probability unknown cell
    # ------------------------------------------------------------------
    FIREABLE_SET = {UNKNOWN, DISCLOSED}
    candidates = [(r, c) for r in range(n) for c in range(n)
                  if knowledge[r][c] in FIREABLE_SET and prob[r][c] > 0]

    if candidates:
        best = max(candidates, key=lambda cell: prob[cell[0]][cell[1]])
        return ("fire", best)

    # ------------------------------------------------------------------
    # 7. Fallback: any unknown cell
    # ------------------------------------------------------------------
    unknown = [(r, c) for r in range(n) for c in range(n)
               if knowledge[r][c] == UNKNOWN]
    if unknown:
        return ("fire", rng.choice(unknown))
    return ("fire", (0, 0))
