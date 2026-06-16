"""
20260611_claude-sonnet-4-6_v2.py — Fixes from v1 analysis.
Phase 1 blackbox.

Key v1 problems fixed:
  1. consecutive_spreads check was '< 2', allowing sonar reveals.
     Fixed to '== 0' — never fire two spreads in a row.
  2. Probability map hit-weight raised from 4x to 8x — concentrate fire.
  3. BLOCKS check simplified and corrected in _build_prob_map.
  4. Mine-adjacency penalty: cells touching known mines are downweighted 0.3x.
  5. Fleet placement: keep Carrier on edges (fewer valid placements for opponent),
     use seeded random offset to avoid predictable layouts.
  6. Spread threshold raised to 28 to reduce wasteful spreads.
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
    """
    Defensive placement:
      - Carrier and Battleship on board edges (harder to find with probability maps —
        edge cells have fewer overlapping valid placements, reducing prob density).
      - Cruiser and Destroyer in interior quadrants (spread apart).
      - Submarine in interior centre-ish so it has room to relocate.
      - Mines placed on even-parity interior cells (these are the cells the opponent
        is most likely to probe, and mines there give us a 2×2 sector hint).
    A small seeded offset prevents every game being identical.
    """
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
        for _ in range(500):
            r = rng.randint(0, n - 1)
            c = rng.randint(0, n - 1)
            h = rng.choice([True, False])
            if can_place(r, c, h, length):
                do_place(r, c, h, length)
                return {"start": (r, c), "horizontal": h}
        return None

    # Edge placements for large ships: opponent's prob map has lower density there
    # Use small rng offsets to vary between games
    off1 = rng.randint(0, 1)  # small vertical offset for Carrier
    off2 = rng.randint(0, 1)  # small offset for Battleship

    preferred = [
        # name, row/col anchor, horizontal — edges make fewer overlapping placements
        ("Carrier",    (off1, 0),  False),    # vertical left edge
        ("Battleship", (off2, 9),  False),    # vertical right edge
        ("Cruiser",    (9, 1),     True),     # bottom-left
        ("Destroyer",  (0, 5),     True),     # top-right area
        ("Submarine",  (4, 3),     True),     # interior (needs relocation room)
    ]

    ships = {}
    for name, (r, c), horizontal in preferred:
        length = fleet_dict.get(name, 0)
        if not length:
            continue
        if can_place(r, c, horizontal, length):
            do_place(r, c, horizontal, length)
            ships[name] = {"start": (r, c), "horizontal": horizontal}
        else:
            result = try_random(name, length)
            if result:
                ships[name] = result

    for name, length in fleet:
        if name not in ships:
            result = try_random(name, length)
            if result:
                ships[name] = result

    # Mines on high-probability parity-0 interior cells
    mines: list[tuple[int, int]] = []
    # Prefer cells in the middle of the board (more likely to be probed early)
    candidates = sorted(
        [(r, c) for r in range(2, n - 2) for c in range(2, n - 2)
         if (r + c) % 2 == 0 and (r, c) not in occupied],
        key=lambda rc: -(abs(rc[0] - n // 2) + abs(rc[1] - n // 2))  # closer to centre first? No, we WANT these to be traps
    )
    # Actually we want mines where opponent will probe — high interior density
    # Reshuffle with rng for variety
    rng.shuffle(candidates)
    for r, c in candidates:
        if len(mines) >= mine_count:
            break
        if all(abs(r - mr) + abs(c - mc) > 1 for mr, mc in mines):
            mines.append((r, c))

    while len(mines) < mine_count:
        r, c = rng.randint(0, n - 1), rng.randint(0, n - 1)
        if (r, c) not in occupied and all(abs(r - mr) + abs(c - mc) > 1 for mr, mc in mines):
            mines.append((r, c))

    return {"ships": ships, "mines": mines}


# ---------------------------------------------------------------------------
# Probability map
# ---------------------------------------------------------------------------

def _sunk_segments(knowledge, n):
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
        segments.append(len(seg))
    return sorted(segments)


def _remaining_fleet(knowledge, n, fleet_spec, ships_sunk_count: int):
    """
    Use both sunk-cell segments AND ships_sunk_count to identify remaining fleet.
    Prefer segment-based identification; fall back to removing largest N ships when
    segments are ambiguous (e.g. two touching sunk ships create one oversized segment).
    """
    seg_lengths = _sunk_segments(knowledge, n)
    fleet_sorted = sorted(fleet_spec, key=lambda x: x[1])  # ascending by length
    remaining = list(fleet_sorted)
    used = [False] * len(seg_lengths)

    for i, (name, length) in enumerate(fleet_sorted):
        for j, sl in enumerate(seg_lengths):
            if not used[j] and sl == length:
                used[j] = True
                remaining[i] = None
                break

    remaining = [r for r in remaining if r is not None]

    # If segment-based count doesn't match ships_sunk_count, fall back to removing
    # the largest ships (depth-4 opponent probability-maps large ships first)
    seg_identified = len(fleet_sorted) - len(remaining)
    if seg_identified < ships_sunk_count and remaining:
        extra = ships_sunk_count - seg_identified
        remaining_by_size = sorted(remaining, key=lambda x: -x[1])  # largest first
        remaining = remaining_by_size[extra:]

    return remaining


def _build_prob_map(knowledge, n, remaining_ships):
    """
    Count valid placements per cell.  Hit cells give 8x weight — heavy concentration
    toward partially-found ships.  Cells adjacent to known mines get 0.3x.
    """
    BLOCKS = {"miss", "mine", "sunk"}

    # Build mine-adjacency penalty map
    mine_cells = {(r, c) for r in range(n) for c in range(n) if knowledge[r][c] == "mine"}
    mine_adj: set[tuple[int, int]] = set()
    for mr, mc in mine_cells:
        for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            nb = (mr + dr, mc + dc)
            if 0 <= nb[0] < n and 0 <= nb[1] < n:
                mine_adj.add(nb)

    prob = [[0.0] * n for _ in range(n)]

    for _name, length in remaining_ships:
        # Horizontal
        for r in range(n):
            for c in range(n - length + 1):
                cells = [(r, c + i) for i in range(length)]
                if any(knowledge[cr][cc] in BLOCKS for cr, cc in cells):
                    continue
                hits = sum(1 for cr, cc in cells if knowledge[cr][cc] == "hit")
                w = 1 + hits * 8
                for cr, cc in cells:
                    prob[cr][cc] += w
        # Vertical
        for r in range(n - length + 1):
            for c in range(n):
                cells = [(r + i, c) for i in range(length)]
                if any(knowledge[cr][cc] in BLOCKS for cr, cc in cells):
                    continue
                hits = sum(1 for cr, cc in cells if knowledge[cr][cc] == "hit")
                w = 1 + hits * 8
                for cr, cc in cells:
                    prob[cr][cc] += w

    # Zero out resolved cells
    FIREABLE = {"unknown", "hit", "disclosed", "sub_reveal"}
    for r in range(n):
        for c in range(n):
            if knowledge[r][c] not in FIREABLE:
                prob[r][c] = 0.0
            elif (r, c) in mine_adj:
                prob[r][c] *= 0.3  # penalise cells near known mines

    return prob


# ---------------------------------------------------------------------------
# Chase helpers
# ---------------------------------------------------------------------------

def _chase_targets(knowledge, n, prob):
    """Return best chase target(s) when we have active hit cells."""
    UNKNOWN_SET = {"unknown", "disclosed"}

    hit_cells = [(r, c) for r in range(n) for c in range(n) if knowledge[r][c] == "hit"]
    if not hit_cells:
        return []

    # Find linear streaks (2+ collinear hits)
    axis_candidates = []
    for r, c in hit_cells:
        row_hits = sorted([cc for rr, cc in hit_cells if rr == r])
        if len(row_hits) >= 2:
            mn, mx = min(row_hits), max(row_hits)
            for nc in [mn - 1, mx + 1]:
                if 0 <= nc < n and knowledge[r][nc] in UNKNOWN_SET:
                    axis_candidates.append((r, nc))

        col_hits = sorted([rr for rr, cc in hit_cells if cc == c])
        if len(col_hits) >= 2:
            mn, mx = min(col_hits), max(col_hits)
            for nr in [mn - 1, mx + 1]:
                if 0 <= nr < n and knowledge[nr][c] in UNKNOWN_SET:
                    axis_candidates.append((nr, c))

    if axis_candidates:
        best = max(set(axis_candidates), key=lambda cell: prob[cell[0]][cell[1]])
        return [best]

    # No streak yet — expand any hit cell's unknown neighbors
    neighbors = []
    for hr, hc in hit_cells:
        for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            nr, nc = hr + dr, hc + dc
            if 0 <= nr < n and 0 <= nc < n and knowledge[nr][nc] in UNKNOWN_SET:
                neighbors.append((nr, nc))
    if neighbors:
        best = max(set(neighbors), key=lambda cell: prob[cell[0]][cell[1]])
        return [best]
    return []


# ---------------------------------------------------------------------------
# Spread EV
# ---------------------------------------------------------------------------

def _best_spread_target(knowledge, prob, n, threshold: float = 28.0):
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
            eh = sum(ps)
            # Score approximation (non-linear)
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

    if best_rc and best_ev >= threshold:
        return (*best_rc, best_ev)
    return None


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def move(state: dict, observation: dict) -> tuple:
    rng = state["rng"]
    n = observation["board_size"]
    knowledge = observation["my_attack_knowledge"]
    K = observation.get("constants", {})

    UNKNOWN    = K.get("UNKNOWN",    "unknown")
    HIT        = K.get("HIT",        "hit")
    DISCLOSED  = K.get("DISCLOSED",  "disclosed")
    SUB_REVEAL = K.get("SUB_REVEAL", "sub_reveal")

    fleet_spec        = observation.get("fleet_spec", state["fleet"])
    ships_sunk        = observation.get("ships_sunk_by_me", 0)
    spread_charges    = observation.get("my_spread_charges", 0)
    consec_spreads    = observation.get("my_consecutive_spreads", 0)
    my_score          = observation.get("my_score", 40)
    can_relocate      = observation.get("can_relocate_submarine", False)
    sub_disclosed     = observation.get("my_sub_disclosed_to_opponent", False)

    # 1. Sub-reveal — enumerate valid 3-cell placements in the 3×3 window
    sub_reveal_cells = [(r, c) for r in range(n) for c in range(n)
                        if knowledge[r][c] == SUB_REVEAL]
    if sub_reveal_cells:
        rows = [r for r, _ in sub_reveal_cells]
        cols = [c for _, c in sub_reveal_cells]
        r0, r1 = min(rows), max(rows)
        c0, c1 = min(cols), max(cols)
        coverage: dict[tuple, int] = {cell: 0 for cell in sub_reveal_cells}
        VALID = {UNKNOWN, SUB_REVEAL}
        for r in range(r0, r1 + 1):
            for c in range(c0, c1 + 1):
                for delta in [(0, 1), (1, 0)]:
                    cells_3 = [(r + i * delta[0], c + i * delta[1]) for i in range(3)]
                    if all((cr, cc) in coverage and knowledge[cr][cc] in VALID
                           for cr, cc in cells_3):
                        for cr, cc in cells_3:
                            coverage[(cr, cc)] += 1
        best = max(coverage, key=coverage.get)
        return ("fire", best)

    # 2. Disclosed sector — fire immediately
    disclosed_cells = [(r, c) for r in range(n) for c in range(n)
                       if knowledge[r][c] == DISCLOSED]
    if disclosed_cells:
        return ("fire", rng.choice(disclosed_cells))

    # 3. Relocate submarine if sonar-disclosed
    if can_relocate and sub_disclosed:
        for r in range(3, n - 3):
            for c in range(2, n - 4):
                return ("relocate", (r, c), True)

    # Build probability map
    remaining = _remaining_fleet(knowledge, n, fleet_spec, ships_sunk)
    prob = _build_prob_map(knowledge, n, remaining)

    # 4. Chase active hits (orientation-aware)
    chase = _chase_targets(knowledge, n, prob)
    if chase:
        # Consider a spread over the hit cluster only if no sonar risk and very high EV
        if spread_charges > 0 and consec_spreads == 0 and my_score > 25:
            sr = _best_spread_target(knowledge, prob, n, threshold=32)
            if sr is not None:
                return ("spread", (sr[0], sr[1]))
        return ("fire", chase[0])

    # 5. Spread in exploration mode (ONLY when consecutive_spreads == 0 → no sonar risk)
    if spread_charges > 0 and consec_spreads == 0 and my_score > 20:
        sr = _best_spread_target(knowledge, prob, n, threshold=28)
        if sr is not None:
            return ("spread", (sr[0], sr[1]))

    # 6. Highest-probability unknown cell
    EXPLORE = {UNKNOWN, DISCLOSED}
    candidates = [(r, c) for r in range(n) for c in range(n)
                  if knowledge[r][c] in EXPLORE and prob[r][c] > 0]
    if candidates:
        return ("fire", max(candidates, key=lambda cell: prob[cell[0]][cell[1]]))

    # 7. Fallback
    unknown = [(r, c) for r in range(n) for c in range(n) if knowledge[r][c] == UNKNOWN]
    if unknown:
        return ("fire", rng.choice(unknown))
    return ("fire", (0, 0))
