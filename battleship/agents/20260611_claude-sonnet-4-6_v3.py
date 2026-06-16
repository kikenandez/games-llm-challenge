"""
20260611_claude-sonnet-4-6_v3.py — Parity-first search + orientation-locked probability map.
Phase 1 blackbox.

Key v2 problems fixed:
  1. Parity-first exploration: when no active hits, fire at parity-0 cells only.
     Every ship of length ≥ 2 must include at least one parity-0 cell, so this
     guarantees touching every ship within 50 shots instead of up to 100.
  2. Orientation-locked probability map: hit groups whose cells are all in the
     same row/column restrict placement counting to that axis only.  Eliminates
     cross-axis noise from the probability map.
  3. Hit-cell weight raised to 12x (was 8x) for sharper targeting.
  4. Mine adjacency penalty removed — it was raising mine hits, not lowering them.
  5. Remaining fleet uses ships_sunk_by_me as primary count, segment analysis
     as the tie-breaker for which ships were sunk.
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
    Defensive layout: edge ships (harder to find — fewer valid placements for the
    opponent's probability map), sub interior (room to relocate), mines on parity-0
    interior cells (where the opponent's probability map is highest).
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
        for i in range(length):
            occupied.add((r, c + i) if horizontal else (r + i, c))

    def try_random(length):
        for _ in range(500):
            r, c = rng.randint(0, n - 1), rng.randint(0, n - 1)
            h = rng.choice([True, False])
            if can_place(r, c, h, length):
                do_place(r, c, h, length)
                return {"start": (r, c), "horizontal": h}
        return None

    # Edge placements: low probability in opponent's prob-map → found last
    preferred = [
        ("Carrier",    (0, 0),  False),   # vertical, left edge
        ("Battleship", (1, 9),  False),   # vertical, right edge
        ("Cruiser",    (9, 1),  True),    # horizontal, bottom edge
        ("Destroyer",  (0, 6),  True),    # horizontal, top edge
        ("Submarine",  (5, 4),  True),    # interior — can relocate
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
            result = try_random(length)
            if result:
                ships[name] = result

    for name, length in fleet:
        if name not in ships:
            result = try_random(length)
            if result:
                ships[name] = result

    # Mines on parity-0 interior cells — trap opponent's high-density fire zones
    mines: list[tuple[int, int]] = []
    candidates = [
        (r, c) for r in range(2, n - 2) for c in range(2, n - 2)
        if (r + c) % 2 == 0 and (r, c) not in occupied
    ]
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
# Hit-group finding
# ---------------------------------------------------------------------------

def _find_hit_groups(knowledge, n) -> list[list[tuple[int, int]]]:
    """Return connected components of 'hit' cells."""
    hit_set = {(r, c) for r in range(n) for c in range(n) if knowledge[r][c] == "hit"}
    visited: set = set()
    groups = []
    for cell in hit_set:
        if cell in visited:
            continue
        group, queue = [], [cell]
        while queue:
            cur = queue.pop()
            if cur in visited:
                continue
            visited.add(cur)
            group.append(cur)
            r, c = cur
            for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                nb = (r + dr, c + dc)
                if nb in hit_set and nb not in visited:
                    queue.append(nb)
        groups.append(group)
    return groups


# ---------------------------------------------------------------------------
# Probability map with orientation locking
# ---------------------------------------------------------------------------

def _sunk_lengths(knowledge, n) -> list[int]:
    """Segment lengths for contiguous 'sunk' cells."""
    sunk = {(r, c) for r in range(n) for c in range(n) if knowledge[r][c] == "sunk"}
    visited: set = set()
    lengths = []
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
        lengths.append(len(seg))
    return sorted(lengths)


def _remaining_fleet(knowledge, n, fleet_spec, ships_sunk_count: int):
    """
    Use sunk-cell segments for identification; fall back to removing largest ships
    when segment count < ships_sunk_count (merged segments from touching sunk ships).
    """
    seg_lens = _sunk_lengths(knowledge, n)
    fleet_sorted = sorted(fleet_spec, key=lambda x: x[1])  # ascending
    remaining = list(fleet_sorted)
    used_segs = [False] * len(seg_lens)
    sunk_flags = [False] * len(fleet_sorted)

    for i, (name, length) in enumerate(fleet_sorted):
        for j, sl in enumerate(seg_lens):
            if not used_segs[j] and sl == length:
                used_segs[j] = True
                sunk_flags[i] = True
                break

    # If segment count < ships_sunk_count, remove largest unmatched ships
    identified = sum(sunk_flags)
    if identified < ships_sunk_count:
        extra = ships_sunk_count - identified
        unmatched = [(i, name, length) for i, (name, length) in enumerate(fleet_sorted)
                     if not sunk_flags[i]]
        unmatched_desc = sorted(unmatched, key=lambda x: -x[2])  # largest first
        for k in range(min(extra, len(unmatched_desc))):
            sunk_flags[unmatched_desc[k][0]] = True

    return [(name, length) for i, (name, length) in enumerate(fleet_sorted)
            if not sunk_flags[i]]


def _build_prob_map(knowledge, n, remaining_ships):
    """
    Count valid placements per cell.
    For each hit group, if orientation is determined (all same row/col), ONLY count
    placements in that orientation through all group cells.
    For unmatched remaining ships, exclude cells already covered by hit groups.
    """
    BLOCKS = {"miss", "mine", "sunk"}
    prob = [[0.0] * n for _ in range(n)]

    hit_groups = _find_hit_groups(knowledge, n)
    # Sort groups largest first for greedy assignment
    hit_groups_sorted = sorted(hit_groups, key=len, reverse=True)

    # Determine orientation for each group
    group_infos = []
    for group in hit_groups_sorted:
        rows = [r for r, c in group]
        cols = [c for r, c in group]
        orientation = ("H" if len(set(rows)) == 1 else
                       "V" if len(set(cols)) == 1 else "X")
        group_infos.append({
            "cells": set(group), "rows": rows, "cols": cols,
            "orientation": orientation, "size": len(group),
        })

    # Greedy assignment: each group → smallest remaining ship that can contain it
    assigned_ship_indices: set[int] = set()
    group_ship_pairs = []
    for gi in group_infos:
        best_idx = None
        for i, (name, length) in enumerate(remaining_ships):
            if i in assigned_ship_indices:
                continue
            if length >= gi["size"]:
                if best_idx is None or length < remaining_ships[best_idx][1]:
                    best_idx = i
        if best_idx is not None:
            assigned_ship_indices.add(best_idx)
            group_ship_pairs.append((gi, best_idx))

    all_hit_cells = {cell for gi in group_infos for cell in gi["cells"]}

    # Build prob for each assigned (group, ship)
    for gi, ship_idx in group_ship_pairs:
        name, length = remaining_ships[ship_idx]
        gcells = gi["cells"]
        orientation = gi["orientation"]
        min_r, max_r = min(gi["rows"]), max(gi["rows"])
        min_c, max_c = min(gi["cols"]), max(gi["cols"])

        if orientation == "H":
            r = gi["rows"][0]
            for c0 in range(max(0, max_c - length + 1), min(n - length + 1, min_c + 1)):
                cells = [(r, c0 + i) for i in range(length)]
                if any(knowledge[cr][cc] in BLOCKS for cr, cc in cells):
                    continue
                if not gcells.issubset(set(cells)):
                    continue
                hits = sum(1 for cr, cc in cells if knowledge[cr][cc] == "hit")
                w = 1 + hits * 12
                for cr, cc in cells:
                    prob[cr][cc] += w

        elif orientation == "V":
            c = gi["cols"][0]
            for r0 in range(max(0, max_r - length + 1), min(n - length + 1, min_r + 1)):
                cells = [(r0 + i, c) for i in range(length)]
                if any(knowledge[cr][cc] in BLOCKS for cr, cc in cells):
                    continue
                if not gcells.issubset(set(cells)):
                    continue
                hits = sum(1 for cr, cc in cells if knowledge[cr][cc] == "hit")
                w = 1 + hits * 12
                for cr, cc in cells:
                    prob[cr][cc] += w

        else:
            # Length-1 or mixed: count all placements through each hit cell
            for hr, hc in gi["cells"]:
                for horiz in [True, False]:
                    for start in range(length):
                        if horiz:
                            cells = [(hr, hc - start + i) for i in range(length)]
                        else:
                            cells = [(hr - start + i, hc) for i in range(length)]
                        if any(not (0 <= cr < n and 0 <= cc < n) for cr, cc in cells):
                            continue
                        if any(knowledge[cr][cc] in BLOCKS for cr, cc in cells):
                            continue
                        hits = sum(1 for cr, cc in cells if knowledge[cr][cc] == "hit")
                        w = 1 + hits * 12
                        for cr, cc in cells:
                            prob[cr][cc] += w

    # For unassigned remaining ships: standard enumeration, skip hit cells
    for i, (name, length) in enumerate(remaining_ships):
        if i in assigned_ship_indices:
            continue
        for r in range(n):
            for c in range(n - length + 1):
                cells = [(r, c + j) for j in range(length)]
                if any(knowledge[cr][cc] in BLOCKS for cr, cc in cells):
                    continue
                if any((cr, cc) in all_hit_cells for cr, cc in cells):
                    continue  # Hit cells belong to other ships — don't double-count
                for cr, cc in cells:
                    prob[cr][cc] += 1

        for r in range(n - length + 1):
            for c in range(n):
                cells = [(r + j, c) for j in range(length)]
                if any(knowledge[cr][cc] in BLOCKS for cr, cc in cells):
                    continue
                if any((cr, cc) in all_hit_cells for cr, cc in cells):
                    continue
                for cr, cc in cells:
                    prob[cr][cc] += 1

    # Zero out resolved cells
    FIREABLE = {"unknown", "hit", "disclosed", "sub_reveal"}
    for r in range(n):
        for c in range(n):
            if knowledge[r][c] not in FIREABLE:
                prob[r][c] = 0.0

    return prob


# ---------------------------------------------------------------------------
# Chase
# ---------------------------------------------------------------------------

def _chase_targets(knowledge, n, prob):
    UNKNOWN_SET = {"unknown", "disclosed"}
    hit_cells = [(r, c) for r in range(n) for c in range(n) if knowledge[r][c] == "hit"]
    if not hit_cells:
        return []

    axis_candidates = []
    for r, c in hit_cells:
        row_hits = sorted([cc for rr, cc in hit_cells if rr == r])
        if len(row_hits) >= 2:
            for nc in [min(row_hits) - 1, max(row_hits) + 1]:
                if 0 <= nc < n and knowledge[r][nc] in UNKNOWN_SET:
                    axis_candidates.append((r, nc))
        col_hits = sorted([rr for rr, cc in hit_cells if cc == c])
        if len(col_hits) >= 2:
            for nr in [min(col_hits) - 1, max(col_hits) + 1]:
                if 0 <= nr < n and knowledge[nr][c] in UNKNOWN_SET:
                    axis_candidates.append((nr, c))

    if axis_candidates:
        return [max(set(axis_candidates), key=lambda cell: prob[cell[0]][cell[1]])]

    neighbors = []
    for hr, hc in hit_cells:
        for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            nr, nc = hr + dr, hc + dc
            if 0 <= nr < n and 0 <= nc < n and knowledge[nr][nc] in UNKNOWN_SET:
                neighbors.append((nr, nc))
    if neighbors:
        return [max(set(neighbors), key=lambda cell: prob[cell[0]][cell[1]])]
    return []


# ---------------------------------------------------------------------------
# Spread
# ---------------------------------------------------------------------------

def _best_spread_target(knowledge, prob, n, threshold=28.0):
    FIREABLE = {"unknown", "hit", "disclosed", "sub_reveal"}
    max_p = max(prob[r][c] for r in range(n) for c in range(n)) or 1.0
    best_ev, best_rc = 0.0, None
    for r in range(n - 1):
        for c in range(n - 1):
            cells = [(r, c), (r, c + 1), (r + 1, c), (r + 1, c + 1)]
            ps = [prob[cr][cc] / max_p for cr, cc in cells
                  if knowledge[cr][cc] in FIREABLE]
            if not ps:
                continue
            eh = sum(ps)
            ev = (-5 * (1 - eh) if eh < 0.5 else
                  5 * eh if eh < 1.5 else
                  10 * eh if eh < 2.5 else
                  20 * eh if eh < 3.5 else 40 * eh)
            if ev > best_ev:
                best_ev, best_rc = ev, (r, c)
    return (*best_rc, best_ev) if best_rc and best_ev >= threshold else None


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def move(state: dict, observation: dict) -> tuple:
    rng = state["rng"]
    n = observation["board_size"]
    knowledge = observation["my_attack_knowledge"]
    K = observation.get("constants", {})

    UNKNOWN    = K.get("UNKNOWN",    "unknown")
    DISCLOSED  = K.get("DISCLOSED",  "disclosed")
    SUB_REVEAL = K.get("SUB_REVEAL", "sub_reveal")

    fleet_spec     = observation.get("fleet_spec", state["fleet"])
    ships_sunk     = observation.get("ships_sunk_by_me", 0)
    spread_charges = observation.get("my_spread_charges", 0)
    consec         = observation.get("my_consecutive_spreads", 0)
    my_score       = observation.get("my_score", 40)
    can_relocate   = observation.get("can_relocate_submarine", False)
    sub_disclosed  = observation.get("my_sub_disclosed_to_opponent", False)

    # 1. Sub-reveal: enumerate valid 3-cell placements inside 3×3
    sub_reveal = [(r, c) for r in range(n) for c in range(n)
                  if knowledge[r][c] == SUB_REVEAL]
    if sub_reveal:
        rows = [r for r, _ in sub_reveal]
        cols = [c for _, c in sub_reveal]
        r0, r1, c0, c1 = min(rows), max(rows), min(cols), max(cols)
        coverage: dict[tuple, int] = {cell: 0 for cell in sub_reveal}
        VALID = {UNKNOWN, SUB_REVEAL}
        for r in range(r0, r1 + 1):
            for c in range(c0, c1 + 1):
                for dr, dc in [(0, 1), (1, 0)]:
                    cells_3 = [(r + i * dr, c + i * dc) for i in range(3)]
                    if all((cr, cc) in coverage and knowledge[cr][cc] in VALID
                           for cr, cc in cells_3):
                        for cr, cc in cells_3:
                            coverage[(cr, cc)] += 1
        return ("fire", max(coverage, key=coverage.get))

    # 2. Disclosed sector
    disclosed = [(r, c) for r in range(n) for c in range(n)
                 if knowledge[r][c] == DISCLOSED]
    if disclosed:
        return ("fire", rng.choice(disclosed))

    # 3. Relocate if sonar-disclosed
    if can_relocate and sub_disclosed:
        for r in range(3, n - 3):
            for c in range(2, n - 4):
                return ("relocate", (r, c), True)

    # Build probability map
    remaining = _remaining_fleet(knowledge, n, fleet_spec, ships_sunk)
    prob = _build_prob_map(knowledge, n, remaining)

    spread_threshold_chase = 35
    spread_threshold_explore = 28

    # 4. Chase active hits
    chase = _chase_targets(knowledge, n, prob)
    if chase:
        if spread_charges > 0 and consec == 0 and my_score > 25:
            sr = _best_spread_target(knowledge, prob, n, spread_threshold_chase)
            if sr:
                return ("spread", (sr[0], sr[1]))
        return ("fire", chase[0])

    # 5. Spread in exploration (never consecutive)
    if spread_charges > 0 and consec == 0 and my_score > 20:
        sr = _best_spread_target(knowledge, prob, n, spread_threshold_explore)
        if sr:
            return ("spread", (sr[0], sr[1]))

    # 6. Parity-first exploration: parity-0 cells only (guarantees touching all ships ≥ len 2)
    EXPLORE = {UNKNOWN, DISCLOSED}
    parity_cands = [(r, c) for r in range(n) for c in range(n)
                    if knowledge[r][c] in EXPLORE and prob[r][c] > 0 and (r + c) % 2 == 0]
    if parity_cands:
        return ("fire", max(parity_cands, key=lambda cell: prob[cell[0]][cell[1]]))

    # 7. All remaining candidates if no parity-0 cells left
    all_cands = [(r, c) for r in range(n) for c in range(n)
                 if knowledge[r][c] in EXPLORE and prob[r][c] > 0]
    if all_cands:
        return ("fire", max(all_cands, key=lambda cell: prob[cell[0]][cell[1]]))

    unknown = [(r, c) for r in range(n) for c in range(n) if knowledge[r][c] == UNKNOWN]
    if unknown:
        return ("fire", rng.choice(unknown))
    return ("fire", (0, 0))
