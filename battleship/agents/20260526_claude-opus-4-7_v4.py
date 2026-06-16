"""Battleship bot — claude-opus-4-7 v4 (whitebox, first pass).

Whitebox insights baked in (battleship.py):
  * `disclose_ship_sector` picks 2x2 sectors with EXACTLY 1 eligible ship cell
    (tie-break: fewer sub cells), then returns None if no candidate exists.
    => Place mines so their 4 surrounding 2x2s contain NO ship cells.
    Opp's mine trigger then gives opp nothing.
  * Rule v2 deducts normal ammo BEFORE validating the fire cell, so an
    invalid action wastes 1 ammo. Defend against this by guaranteeing the
    fire cell is UNKNOWN/DISCLOSED/SUB_REVEAL.
  * Depth-3 opp: disclosed-fire > neighbor-chase > parity > random; no
    spreads; relocates own sub when submarine_danger >= 5.
  * `_resolve_pending_reveal`: if I got sonar-revealed and opp's next action
    misses my sub, my relocation right is restored. Don't relocate eagerly
    when revealed — wait one opp turn to see if they miss.
  * Spread at a DISCLOSED 2x2 = 1-2 expected hits, +5 to +10 score, no
    normal-ammo drain. Strong play when I have charges and no mine nearby.
  * `_apply_custom_setup` validates strictly — fall back to a safe random
    placement if any layout fails.

v3 -> v4 deltas:
  * Hand-validated layouts (4 of them, sub at edges, mines isolated).
  * Spread-at-disclosed: use a spread if we have charges, no consec risk,
    and disclosed sector area is mine-free.
  * Stronger pre-flight validation on all fire/spread/relocate outputs.
"""

from __future__ import annotations

import random

FLEET_LEN = {"Carrier": 5, "Battleship": 4, "Cruiser": 3, "Submarine": 3, "Destroyer": 2}


# Hand-validated layouts: ships on edges with parity bias, mines isolated
# so the 4 surrounding 2x2s contain no ship cells (=> opp gets no disclosed
# sector when triggering them). Verified manually for each layout.
LAYOUTS = [
    {
        "ships": {
            "Carrier":    {"start": (0, 0), "horizontal": True},   # row 0 c0-4
            "Battleship": {"start": (0, 9), "horizontal": False},  # col 9 r0-3
            "Cruiser":    {"start": (9, 0), "horizontal": True},   # row 9 c0-2
            "Destroyer":  {"start": (9, 8), "horizontal": True},   # row 9 c8-9
            "Submarine":  {"start": (5, 5), "horizontal": False},  # col 5 r5-7
        },
        "mines": [(6, 0), (3, 6)],
    },
    {
        "ships": {
            "Carrier":    {"start": (5, 0), "horizontal": False},  # col 0 r5-9
            "Battleship": {"start": (0, 5), "horizontal": True},   # row 0 c5-8
            "Cruiser":    {"start": (3, 9), "horizontal": False},  # col 9 r3-5
            "Destroyer":  {"start": (0, 0), "horizontal": True},   # row 0 c0-1
            "Submarine":  {"start": (6, 6), "horizontal": True},   # row 6 c6-8
        },
        "mines": [(2, 2), (9, 5)],
    },
    {
        "ships": {
            "Carrier":    {"start": (0, 9), "horizontal": False},  # col 9 r0-4
            "Battleship": {"start": (6, 0), "horizontal": True},   # row 6 c0-3
            "Cruiser":    {"start": (9, 7), "horizontal": True},   # row 9 c7-9
            "Destroyer":  {"start": (0, 0), "horizontal": False},  # col 0 r0-1
            "Submarine":  {"start": (3, 3), "horizontal": True},   # row 3 c3-5
        },
        "mines": [(8, 4), (1, 5)],
    },
    {
        "ships": {
            "Carrier":    {"start": (9, 0), "horizontal": True},   # row 9 c0-4
            "Battleship": {"start": (0, 0), "horizontal": False},  # col 0 r0-3
            "Cruiser":    {"start": (0, 7), "horizontal": True},   # row 0 c7-9
            "Destroyer":  {"start": (5, 9), "horizontal": False},  # col 9 r5-6
            "Submarine":  {"start": (4, 2), "horizontal": True},   # row 4 c2-4
        },
        "mines": [(7, 6), (2, 4)],
    },
]


def new_game(config: dict) -> dict:
    rng = random.Random(config["seed"])
    return {
        "rng": rng,
        "board_size": config["board_size"],
        "fleet": list(config["fleet"]),
        "last_action_was_spread": False,
        "mine_cells": [],
        "layout_idx": rng.randrange(len(LAYOUTS)),
    }


def setup_fleet(state, board_size, fleet, mine_count):
    # Use one of our hand-validated layouts.
    return LAYOUTS[state["layout_idx"]]


# -------- helpers ---------------------------------------------------------

def _sunk_lengths(knowledge, n, K):
    SUNK = K["SUNK"]
    visited = [[False] * n for _ in range(n)]
    lengths = []
    for r in range(n):
        for c in range(n):
            if knowledge[r][c] != SUNK or visited[r][c]:
                continue
            run_h = [(r, c)]
            cc = c + 1
            while cc < n and knowledge[r][cc] == SUNK and not visited[r][cc]:
                run_h.append((r, cc))
                cc += 1
            run_v = [(r, c)]
            rr = r + 1
            while rr < n and knowledge[rr][c] == SUNK and not visited[rr][c]:
                run_v.append((rr, c))
                rr += 1
            run = run_h if len(run_h) >= len(run_v) else run_v
            for cell in run:
                visited[cell[0]][cell[1]] = True
            lengths.append(len(run))
    return lengths


def _remaining_ship_lengths(knowledge, n, K, fleet_spec):
    sunk = sorted(_sunk_lengths(knowledge, n, K), reverse=True)
    all_lens = sorted([L for _, L in fleet_spec], reverse=True)
    remaining = list(all_lens)
    for L in sunk:
        if L in remaining:
            remaining.remove(L)
    return remaining


def _is_blocked(cell_state, K):
    return cell_state in (K["MISS"], K["MINE"], K["SUNK"])


def _build_prob_map(knowledge, n, K, remaining_lengths, mine_cells):
    prob = [[0.0] * n for _ in range(n)]
    HIT = K["HIT"]
    DISC = K["DISCLOSED"]
    hit_cells = {(r, c) for r in range(n) for c in range(n) if knowledge[r][c] == HIT}
    disc_cells = {(r, c) for r in range(n) for c in range(n) if knowledge[r][c] == DISC}
    has_hits = len(hit_cells) > 0

    mine_penalty = {}
    for mr, mc in mine_cells:
        for dr in (-1, 0, 1):
            for dc in (-1, 0, 1):
                if dr == 0 and dc == 0:
                    continue
                rr, cc = mr + dr, mc + dc
                if 0 <= rr < n and 0 <= cc < n:
                    weight = 1.0 if (dr == 0 or dc == 0) else 0.5
                    mine_penalty[(rr, cc)] = mine_penalty.get((rr, cc), 0.0) + weight

    for L in remaining_lengths:
        for r in range(n):
            for c in range(n - L + 1):
                cells = [(r, c + i) for i in range(L)]
                ok = True
                covers_hit = 0
                covers_disc = 0
                penalty = 0.0
                for rr, cc in cells:
                    if _is_blocked(knowledge[rr][cc], K):
                        ok = False
                        break
                    if (rr, cc) in hit_cells:
                        covers_hit += 1
                    if (rr, cc) in disc_cells:
                        covers_disc += 1
                    penalty += mine_penalty.get((rr, cc), 0.0)
                if not ok:
                    continue
                w = 1.0
                if covers_hit > 0:
                    w *= 1.0 + 80.0 * (covers_hit ** 1.5)
                elif has_hits:
                    w *= 0.1
                if covers_disc > 0:
                    w *= 1.0 + 3.0 * covers_disc
                if penalty > 0:
                    w *= 0.5 ** penalty
                for rr, cc in cells:
                    prob[rr][cc] += w
        for c in range(n):
            for r in range(n - L + 1):
                cells = [(r + i, c) for i in range(L)]
                ok = True
                covers_hit = 0
                covers_disc = 0
                penalty = 0.0
                for rr, cc in cells:
                    if _is_blocked(knowledge[rr][cc], K):
                        ok = False
                        break
                    if (rr, cc) in hit_cells:
                        covers_hit += 1
                    if (rr, cc) in disc_cells:
                        covers_disc += 1
                    penalty += mine_penalty.get((rr, cc), 0.0)
                if not ok:
                    continue
                w = 1.0
                if covers_hit > 0:
                    w *= 1.0 + 80.0 * (covers_hit ** 1.5)
                elif has_hits:
                    w *= 0.1
                if covers_disc > 0:
                    w *= 1.0 + 3.0 * covers_disc
                if penalty > 0:
                    w *= 0.5 ** penalty
                for rr, cc in cells:
                    prob[rr][cc] += w
    return prob


def _hit_extension_targets(knowledge, n, K):
    HIT = K["HIT"]
    UNK = K["UNKNOWN"]
    in_line = []
    orthogonal = []
    seen_hits = [[False] * n for _ in range(n)]
    for r in range(n):
        for c in range(n):
            if knowledge[r][c] != HIT or seen_hits[r][c]:
                continue
            cc = c
            while cc > 0 and knowledge[r][cc - 1] == HIT:
                cc -= 1
            c_left = cc
            cc = c
            while cc < n - 1 and knowledge[r][cc + 1] == HIT:
                cc += 1
            c_right = cc
            h_len = c_right - c_left + 1
            rr = r
            while rr > 0 and knowledge[rr - 1][c] == HIT:
                rr -= 1
            r_top = rr
            rr = r
            while rr < n - 1 and knowledge[rr + 1][c] == HIT:
                rr += 1
            r_bot = rr
            v_len = r_bot - r_top + 1
            for i in range(h_len):
                seen_hits[r][c_left + i] = True
            for i in range(v_len):
                seen_hits[r_top + i][c] = True
            if h_len >= 2:
                if c_left - 1 >= 0 and knowledge[r][c_left - 1] == UNK:
                    in_line.append((r, c_left - 1))
                if c_right + 1 < n and knowledge[r][c_right + 1] == UNK:
                    in_line.append((r, c_right + 1))
            if v_len >= 2:
                if r_top - 1 >= 0 and knowledge[r_top - 1][c] == UNK:
                    in_line.append((r_top - 1, c))
                if r_bot + 1 < n and knowledge[r_bot + 1][c] == UNK:
                    in_line.append((r_bot + 1, c))
            if h_len == 1 and v_len == 1:
                for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    nr, nc = r + dr, c + dc
                    if 0 <= nr < n and 0 <= nc < n and knowledge[nr][nc] == UNK:
                        orthogonal.append((nr, nc))
    return in_line, orthogonal


def _sub_reveal_best(knowledge, n, K, reveal_cells):
    if not reveal_cells:
        return None
    cells = list(reveal_cells)
    rs = sorted(set(r for r, _ in cells))
    cs = sorted(set(c for _, c in cells))
    if len(rs) != 3 or len(cs) != 3:
        for r, c in cells:
            if knowledge[r][c] == K["UNKNOWN"] or knowledge[r][c] == K["SUB_REVEAL"]:
                return (r, c)
        return cells[0]
    r0, c0 = rs[0], cs[0]
    placements = []
    for i in range(3):
        placements.append([(r0 + i, c0 + j) for j in range(3)])
        placements.append([(r0 + j, c0 + i) for j in range(3)])
    valid = []
    for p in placements:
        ok = True
        for r, c in p:
            s = knowledge[r][c]
            if s == K["MISS"] or s == K["MINE"] or s == K["SUNK"]:
                ok = False
                break
        if ok:
            valid.append(p)
    if not valid:
        valid = placements
    counts = {}
    for p in valid:
        for cell in p:
            counts[cell] = counts.get(cell, 0) + 1
    best = None
    best_c = -1
    for cell, ct in counts.items():
        r, c = cell
        s = knowledge[r][c]
        if s in (K["MISS"], K["MINE"], K["SUNK"]):
            continue
        if ct > best_c:
            best_c = ct
            best = cell
    return best


def _track_mines(state, observation, K):
    n = observation["board_size"]
    knowledge = observation["my_attack_knowledge"]
    found = []
    for r in range(n):
        for c in range(n):
            if knowledge[r][c] == K["MINE"]:
                found.append((r, c))
    state["mine_cells"] = found


def _legal_fire(knowledge, n, K, coord):
    r, c = coord
    if not (0 <= r < n and 0 <= c < n):
        return False
    s = knowledge[r][c]
    return s in (K["UNKNOWN"], K["DISCLOSED"], K["SUB_REVEAL"])


def _find_relocation(observation, n, K):
    """Pick a safe relocation: max edge distance, away from fired cells."""
    my_board = observation.get("my_board", {})
    ships = my_board.get("ships", {})
    sub = ships.get("Submarine", {})
    if not sub or sub.get("sunk"):
        return None
    sub_cells = set(tuple(c) for c in sub.get("cells", []))
    mines = set(tuple(c) for c in my_board.get("mines_alive", []))
    # Collect all cells occupied by other ships
    other_ship_cells = set()
    for name, sh in ships.items():
        if name == "Submarine":
            continue
        for c in sh.get("cells", []):
            other_ship_cells.add(tuple(c))
    # We don't have direct opp-fire info; assume the safest placement is
    # the one farthest from current sub position (which was just revealed).
    candidates = []
    for horiz in (True, False):
        for r in range(n):
            for c in range(n):
                cells = []
                ok = True
                for i in range(3):
                    rr, cc = (r, c + i) if horiz else (r + i, c)
                    if not (0 <= rr < n and 0 <= cc < n):
                        ok = False
                        break
                    if (rr, cc) in other_ship_cells or (rr, cc) in mines:
                        ok = False
                        break
                    cells.append((rr, cc))
                if not ok:
                    continue
                if set(cells) == sub_cells:
                    continue
                # Distance from current sub center
                if sub_cells:
                    sr = sum(x for x, _ in sub_cells) / len(sub_cells)
                    sc = sum(x for _, x in sub_cells) / len(sub_cells)
                    nr = sum(x for x, _ in cells) / 3
                    nc = sum(x for _, x in cells) / 3
                    dist = abs(nr - sr) + abs(nc - sc)
                else:
                    dist = 0
                candidates.append((dist, r, c, horiz))
    if not candidates:
        return None
    candidates.sort(reverse=True)
    _, r, c, horiz = candidates[0]
    return ((r, c), horiz)


# -------- main move -------------------------------------------------------

def move(state: dict, observation: dict) -> tuple:
    rng = state["rng"]
    n = observation["board_size"]
    knowledge = observation["my_attack_knowledge"]
    K = observation["constants"]
    fleet_spec = observation.get("fleet_spec", [(name, length) for name, length in FLEET_LEN.items()])
    UNK = K["UNKNOWN"]
    DISC = K["DISCLOSED"]
    SUB_R = K["SUB_REVEAL"]
    HIT = K["HIT"]
    spread_charges = observation.get("my_spread_charges", 0)
    consec_spreads = observation.get("my_consecutive_spreads", 0)
    sub_disclosed = observation.get("my_sub_disclosed_to_opponent", False)
    can_relocate = observation.get("can_relocate_submarine", False)
    reveal_cells = observation.get("opp_sub_reveal_cells", []) or []
    ammo_pools = observation.get("my_ammo_pools", {})
    total_ammo = sum(ammo_pools.values()) if ammo_pools else 77
    ships_sunk_by_me = observation.get("ships_sunk_by_me", 0)
    ships_left_enemy = 5 - ships_sunk_by_me

    _track_mines(state, observation, K)

    # 1) Sub reveal — best 1 shot
    if reveal_cells:
        target = _sub_reveal_best(knowledge, n, K, reveal_cells)
        if target is not None and _legal_fire(knowledge, n, K, target):
            state["last_action_was_spread"] = False
            return ("fire", target)

    remaining = _remaining_ship_lengths(knowledge, n, K, fleet_spec)
    prob = _build_prob_map(knowledge, n, K, remaining, state["mine_cells"])

    # 2) Disclosed sector — first consider spread there, then single fire.
    disclosed = [(r, c) for r in range(n) for c in range(n) if knowledge[r][c] == DISC]
    if disclosed:
        # Group disclosed cells by their 2x2 (defender always discloses a 2x2).
        rs = sorted(set(r for r, _ in disclosed))
        cs = sorted(set(c for _, c in disclosed))
        # Compute the 2x2 top-left from min(r), min(c) (assuming one disclosed sector)
        if rs and cs:
            tl_r, tl_c = rs[0], cs[0]
            # Verify 2x2 sector cells
            sector = [(tl_r, tl_c), (tl_r, tl_c + 1), (tl_r + 1, tl_c), (tl_r + 1, tl_c + 1)]
            # Check all cells are bound & disclosed-eligible (DISCLOSED or otherwise inferable).
            sector_valid = all(0 <= r < n and 0 <= c < n for r, c in sector)
            if sector_valid:
                # Check no mines in adjacent cells (safer spread).
                near_mine = any(
                    abs(mr - tl_r) <= 2 and abs(mc - tl_c) <= 2
                    for mr, mc in state["mine_cells"]
                )
                # Eligible to spread the sector?
                spread_was_last = state.get("last_action_was_spread", False)
                can_spread_here = (
                    spread_charges > 0
                    and not spread_was_last
                    and not sub_disclosed
                    and consec_spreads == 0
                    and not near_mine
                    # At least one disclosed cell still in our 2x2 (so worth firing)
                    and any(knowledge[r][c] == DISC for r, c in sector)
                    # Not all 4 already-fired (we'd waste the action)
                    and not all(knowledge[r][c] in (K["MISS"], K["HIT"], K["SUNK"], K["MINE"]) for r, c in sector)
                )
                if can_spread_here:
                    state["last_action_was_spread"] = True
                    return ("spread", (tl_r, tl_c))
        # Fallback: single-fire the highest-prob disclosed cell.
        best = max(disclosed, key=lambda cell: prob[cell[0]][cell[1]])
        if _legal_fire(knowledge, n, K, best):
            state["last_action_was_spread"] = False
            return ("fire", best)

    # 3) Streak extension
    in_line, orthogonal = _hit_extension_targets(knowledge, n, K)
    if in_line:
        in_line = [c for c in in_line if _legal_fire(knowledge, n, K, c)]
        if in_line:
            best = max(in_line, key=lambda cell: prob[cell[0]][cell[1]])
            state["last_action_was_spread"] = False
            return ("fire", best)
    if orthogonal:
        orthogonal = [c for c in orthogonal if _legal_fire(knowledge, n, K, c)]
        if orthogonal:
            best = max(orthogonal, key=lambda cell: prob[cell[0]][cell[1]])
            state["last_action_was_spread"] = False
            return ("fire", best)

    # 4) Endgame spread dump: if my sub has damage but isn't sunk, spreads
    #    are about to be forfeit. Burn them aggressively on top prob 2x2.
    my_ships = observation.get("my_board", {}).get("ships", {})
    sub_info = my_ships.get("Submarine", {})
    sub_hit_count = len(sub_info.get("hit_cells", []))
    sub_in_danger = (sub_hit_count >= 1 and not sub_info.get("sunk", False))

    spread_was_last = state.get("last_action_was_spread", False)
    can_spread = (
        spread_charges > 0
        and not spread_was_last
        and not sub_disclosed
        and consec_spreads == 0
    )
    if can_spread:
        best_tl = None
        best_val = 0.0
        for r in range(n - 1):
            for c in range(n - 1):
                bad = False
                s = 0.0
                cells_2x2 = [(r, c), (r, c + 1), (r + 1, c), (r + 1, c + 1)]
                # Don't spread on a 2x2 that's mostly already-resolved.
                resolved = 0
                for rr, cc in cells_2x2:
                    st = knowledge[rr][cc]
                    if st in (K["MISS"], K["SUNK"], K["MINE"]):
                        bad = True
                        break
                    if st in (K["HIT"], K["DISCLOSED"]):
                        resolved += 0  # not penalized
                    s += prob[rr][cc]
                if bad:
                    continue
                near_mine = any(
                    abs(r - mr) <= 1 and abs(c - mc) <= 1 or
                    abs(r + 1 - mr) <= 1 and abs(c + 1 - mc) <= 1
                    for mr, mc in state["mine_cells"]
                )
                if near_mine:
                    s *= 0.4
                if s > best_val:
                    best_val = s
                    best_tl = (r, c)
        total_prob = sum(sum(row) for row in prob)
        unk_count = sum(1 for r in range(n) for c in range(n) if knowledge[r][c] == UNK)
        if best_tl is not None and unk_count > 0:
            avg_prob = total_prob / max(unk_count, 1)
            mult = {3: 1.7, 2: 1.3, 1: 1.0}.get(spread_charges, 1.5)
            threshold = 4.0 * avg_prob * mult
            if ships_left_enemy <= 2:
                threshold *= 0.65
            if sub_in_danger:
                threshold *= 0.55
            if best_val >= threshold:
                state["last_action_was_spread"] = True
                return ("spread", best_tl)

    # 5) Best UNKNOWN cell by prob; tiebreaker prefers even-parity then center.
    best = None
    best_key = None
    for r in range(n):
        for c in range(n):
            if knowledge[r][c] != UNK:
                continue
            p = prob[r][c]
            center_score = -(abs(r - 4.5) + abs(c - 4.5))
            par = 1 if (r + c) % 2 == 0 else 0
            key = (p, par, center_score)
            if best_key is None or key > best_key:
                best_key = key
                best = (r, c)
    state["last_action_was_spread"] = False
    if best is None:
        # Pick any legal unknown
        for r in range(n):
            for c in range(n):
                if knowledge[r][c] in (UNK, DISC, SUB_R):
                    return ("fire", (r, c))
        return ("fire", (0, 0))
    return ("fire", best)
