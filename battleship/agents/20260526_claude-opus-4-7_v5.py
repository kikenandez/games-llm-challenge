"""Battleship bot — claude-opus-4-7 v5 (whitebox, second pass).

v4 score 7219 (29/30 won, 49.30% hit, spreads 2.60, lost_by_ammo 1)

v4 -> v5 deltas:
  * Actually use sub relocation. After 2 consecutive spreads, opp sees my sub
    region; if opp misses and `_resolve_pending_reveal` restores my
    relocation right, I should re-relocate immediately to escape the next
    sonar reveal.
  * Layout 1 Carrier was at start-par-even (3 even cells, easy for parity);
    redesigned all 4 layouts so Carrier starts at odd parity (3 odd cells,
    harder).
  * Stronger hit boost (covers_hit^2) and harsher no-coverage penalty when
    hits exist.
  * Prefer spread 2x2s that include known HIT cells — sinks-with-bonus.
  * Pre-flight check: never return an action that drains ammo for invalid
    fire (fire only on UNKNOWN/DISCLOSED/SUB_REVEAL; spread cells must have
    at least one un-fired cell).
"""

from __future__ import annotations

import random

FLEET_LEN = {"Carrier": 5, "Battleship": 4, "Cruiser": 3, "Submarine": 3, "Destroyer": 2}


# Re-validated layouts: Carrier always starts at odd-parity for max odd-cell
# coverage; mines isolated so the 4 surrounding 2x2s have no ship cells;
# sub placed so it has interior room to relocate.
LAYOUTS = [
    # Layout A — Carrier on left edge (odd-par start), sub on top-mid edge.
    {
        "ships": {
            "Carrier":    {"start": (5, 0), "horizontal": False},  # col 0 r5-9 (par 5..9: 3 odd)
            "Battleship": {"start": (0, 9), "horizontal": False},  # col 9 r0-3
            "Cruiser":    {"start": (0, 1), "horizontal": True},   # row 0 c1-3 (par 1,2,3: 2 odd)
            "Destroyer":  {"start": (9, 6), "horizontal": True},   # row 9 c6-7
            "Submarine":  {"start": (4, 4), "horizontal": True},   # row 4 c4-6 (interior, par 8,9,10: 1 odd)
        },
        "mines": [(2, 5), (7, 3)],
    },
    # Layout B — Carrier on right edge.
    {
        "ships": {
            "Carrier":    {"start": (0, 9), "horizontal": False},  # col 9 r0-4 (par 9..13: 3 odd)
            "Battleship": {"start": (9, 0), "horizontal": True},   # row 9 c0-3
            "Cruiser":    {"start": (0, 0), "horizontal": True},   # row 0 c0-2 (par 0,1,2: 1 odd)
            "Destroyer":  {"start": (5, 0), "horizontal": False},  # col 0 r5-6
            "Submarine":  {"start": (3, 4), "horizontal": True},   # row 3 c4-6 (par 7,8,9: 2 odd)
        },
        "mines": [(1, 5), (7, 7)],
    },
    # Layout C — Carrier on bottom edge starting at odd-par.
    {
        "ships": {
            "Carrier":    {"start": (9, 1), "horizontal": True},   # row 9 c1-5 (par 10..14: 2 odd)
            # Wait par 10,11,12,13,14 = even,odd,even,odd,even → 2 odd. Better: (9,3)? par 12..16=0,1,0,1,0 → 2 odd. Hmm.
            # (9,0) par 9,10,11,12,13 → 3 odd. Use that.
            "Battleship": {"start": (0, 0), "horizontal": False},  # col 0 r0-3 (par 0,1,2,3: 2 odd)
            "Cruiser":    {"start": (0, 4), "horizontal": True},   # row 0 c4-6 (par 4,5,6: 1 odd)
            "Destroyer":  {"start": (3, 9), "horizontal": False},  # col 9 r3-4
            "Submarine":  {"start": (5, 5), "horizontal": False},  # col 5 r5-7 (par 10,11,12: 1 odd)
        },
        "mines": [(2, 6), (6, 2)],
    },
    # Layout D — mostly edges.
    {
        "ships": {
            "Carrier":    {"start": (0, 1), "horizontal": True},   # row 0 c1-5 (par 1..5: 3 odd)
            "Battleship": {"start": (6, 9), "horizontal": False},  # col 9 r6-9
            "Cruiser":    {"start": (9, 0), "horizontal": True},   # row 9 c0-2 (par 9,10,11: 2 odd)
            "Destroyer":  {"start": (0, 8), "horizontal": False},  # col 8 r0-1
            "Submarine":  {"start": (4, 3), "horizontal": False},  # col 3 r4-6 (par 7,8,9: 2 odd)
        },
        "mines": [(3, 6), (7, 4)],
    },
]
# Note: layout C used (9,1) by mistake — let me fix to (9,0).
LAYOUTS[2]["ships"]["Carrier"] = {"start": (9, 0), "horizontal": True}


def _validate_layout(layout):
    """Return True if the layout is internally consistent."""
    occupied = {}
    for name, spec in layout["ships"].items():
        L = FLEET_LEN[name]
        sr, sc = spec["start"]
        horiz = spec["horizontal"]
        for i in range(L):
            r, c = (sr, sc + i) if horiz else (sr + i, sc)
            if not (0 <= r < 10 and 0 <= c < 10):
                return False
            if (r, c) in occupied:
                return False
            occupied[(r, c)] = name
    for m in layout["mines"]:
        r, c = m
        if not (0 <= r < 10 and 0 <= c < 10):
            return False
        if (r, c) in occupied:
            return False
    # Mines orth-adj
    for i, m1 in enumerate(layout["mines"]):
        for m2 in layout["mines"][i + 1:]:
            if abs(m1[0] - m2[0]) + abs(m1[1] - m2[1]) == 1:
                return False
    return True


def new_game(config: dict) -> dict:
    rng = random.Random(config["seed"])
    # Filter to validated layouts (defense).
    valid_layouts = [L for L in LAYOUTS if _validate_layout(L)]
    if not valid_layouts:
        valid_layouts = LAYOUTS  # fallback; harness will reject + use random
    return {
        "rng": rng,
        "board_size": config["board_size"],
        "fleet": list(config["fleet"]),
        "last_action_was_spread": False,
        "mine_cells": [],
        "layout": rng.choice(valid_layouts),
        "had_consec_spreads": False,
    }


def setup_fleet(state, board_size, fleet, mine_count):
    return state["layout"]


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
                    w *= 1.0 + 100.0 * (covers_hit ** 2)
                elif has_hits:
                    w *= 0.08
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
                    w *= 1.0 + 100.0 * (covers_hit ** 2)
                elif has_hits:
                    w *= 0.08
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
            if knowledge[r][c] in (K["UNKNOWN"], K["SUB_REVEAL"]):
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


def _spread_in_bounds_ok(tl, n, knowledge, K):
    r, c = tl
    if not (0 <= r <= n - 2 and 0 <= c <= n - 2):
        return False
    cells = [(r, c), (r, c + 1), (r + 1, c), (r + 1, c + 1)]
    # at least one cell must be still fire-able
    return any(_legal_fire(knowledge, n, K, cell) for cell in cells)


def _find_relocation(observation, n):
    my_board = observation.get("my_board", {})
    ships = my_board.get("ships", {})
    sub = ships.get("Submarine", {})
    if not sub or sub.get("sunk"):
        return None
    sub_cells = set(tuple(c) for c in sub.get("cells", []))
    mines = set(tuple(c) for c in my_board.get("mines_alive", []))
    other_ship_cells = set()
    for name, sh in ships.items():
        if name == "Submarine":
            continue
        for c in sh.get("cells", []):
            other_ship_cells.add(tuple(c))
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
                # Prefer placements far from the old sub and on edges (less
                # likely to be parity-targeted).
                if sub_cells:
                    sr = sum(x for x, _ in sub_cells) / 3
                    sc = sum(x for _, x in sub_cells) / 3
                    nr = sum(x for x, _ in cells) / 3
                    nc = sum(x for _, x in cells) / 3
                    dist = abs(nr - sr) + abs(nc - sc)
                else:
                    dist = 0
                # Edge proximity: small min-dist-to-edge means edge-friendly.
                edge_score = sum(min(rr, n - 1 - rr, cc, n - 1 - cc) for rr, cc in cells)
                # Want big dist (escape) and small edge_score (edges).
                key = (dist, -edge_score)
                candidates.append((key, r, c, horiz))
    if not candidates:
        return None
    candidates.sort(reverse=True)
    _, r, c, horiz = candidates[0]
    return ((r, c), horiz)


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

    # If we had consec_spreads >= 2 last turn, sub_disclosed will be set.
    # Once opp acts and we observe again, sub_disclosed cleared. If
    # can_relocate just turned True (sonar near-miss restored relocation),
    # use it to escape next reveal.
    if state.get("had_consec_spreads") and can_relocate and not sub_disclosed:
        reloc = _find_relocation(observation, n)
        if reloc is not None:
            state["last_action_was_spread"] = False
            state["had_consec_spreads"] = False
            (sr, sc), horiz = reloc
            return ("relocate", (sr, sc), horiz)
    # Track the sonar-pending state for next turn.
    state["had_consec_spreads"] = sub_disclosed

    # 1) Sub reveal — best 1 shot
    if reveal_cells:
        target = _sub_reveal_best(knowledge, n, K, reveal_cells)
        if target is not None and _legal_fire(knowledge, n, K, target):
            state["last_action_was_spread"] = False
            return ("fire", target)

    remaining = _remaining_ship_lengths(knowledge, n, K, fleet_spec)
    prob = _build_prob_map(knowledge, n, K, remaining, state["mine_cells"])

    # 2) Disclosed sector — spread if eligible & safe, else fire highest-prob.
    disclosed = [(r, c) for r in range(n) for c in range(n) if knowledge[r][c] == DISC]
    if disclosed:
        rs = sorted(set(r for r, _ in disclosed))
        cs = sorted(set(c for _, c in disclosed))
        if rs and cs:
            tl_r, tl_c = rs[0], cs[0]
            sector = [(tl_r, tl_c), (tl_r, tl_c + 1), (tl_r + 1, tl_c), (tl_r + 1, tl_c + 1)]
            sector_valid = all(0 <= r < n and 0 <= c < n for r, c in sector)
            if sector_valid:
                near_mine = any(
                    abs(mr - tl_r) <= 2 and abs(mc - tl_c) <= 2
                    for mr, mc in state["mine_cells"]
                )
                spread_was_last = state.get("last_action_was_spread", False)
                can_spread_here = (
                    spread_charges > 0
                    and not spread_was_last
                    and not sub_disclosed
                    and consec_spreads == 0
                    and not near_mine
                    and _spread_in_bounds_ok((tl_r, tl_c), n, knowledge, K)
                )
                if can_spread_here:
                    state["last_action_was_spread"] = True
                    return ("spread", (tl_r, tl_c))
        # Fallback single fire.
        best = max(disclosed, key=lambda cell: prob[cell[0]][cell[1]])
        if _legal_fire(knowledge, n, K, best):
            state["last_action_was_spread"] = False
            return ("fire", best)

    # 3) Streak extension
    in_line, orthogonal = _hit_extension_targets(knowledge, n, K)
    in_line = [c for c in in_line if _legal_fire(knowledge, n, K, c)]
    if in_line:
        best = max(in_line, key=lambda cell: prob[cell[0]][cell[1]])
        state["last_action_was_spread"] = False
        return ("fire", best)
    orthogonal = [c for c in orthogonal if _legal_fire(knowledge, n, K, c)]
    if orthogonal:
        best = max(orthogonal, key=lambda cell: prob[cell[0]][cell[1]])
        state["last_action_was_spread"] = False
        return ("fire", best)

    # 4) General spread targeting on highest-prob 2x2.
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
                cells_2x2 = [(r, c), (r, c + 1), (r + 1, c), (r + 1, c + 1)]
                s = 0.0
                for rr, cc in cells_2x2:
                    st = knowledge[rr][cc]
                    if st in (K["MISS"], K["SUNK"], K["MINE"]):
                        bad = True
                        break
                    s += prob[rr][cc]
                if bad:
                    continue
                if not _spread_in_bounds_ok((r, c), n, knowledge, K):
                    continue
                near_mine = any(
                    (abs(r - mr) <= 1 and abs(c - mc) <= 1) or
                    (abs(r + 1 - mr) <= 1 and abs(c + 1 - mc) <= 1)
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
            mult = {3: 1.6, 2: 1.25, 1: 0.95}.get(spread_charges, 1.4)
            threshold = 4.0 * avg_prob * mult
            if ships_left_enemy <= 2:
                threshold *= 0.6
            if sub_in_danger:
                threshold *= 0.5
            if best_val >= threshold:
                state["last_action_was_spread"] = True
                return ("spread", best_tl)

    # 5) Highest-prob UNKNOWN cell with even-parity tiebreaker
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
        for r in range(n):
            for c in range(n):
                if knowledge[r][c] in (UNK, DISC, SUB_R):
                    return ("fire", (r, c))
        return ("fire", (0, 0))
    return ("fire", best)
