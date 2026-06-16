"""Battleship bot — claude-opus-4-7 v2 (blackbox).

v1 -> v2 improvements based on v1 result block:
  * v1 score 6810, won 24/30, lost_by_ammo 6/30, hit_rate 42.08%, spreads 0.17.
  * Push hit rate up: mine awareness (downweight cells near triggered mines),
    stronger placement enumeration (skip placements that pass through
    'disclosed' cells from a mine sector with no nearby hits — they are
    likely false positives).
  * Use spreads more aggressively (they draw from the special pool, not
    normal ammo). Lower the EV threshold and prefer spreads that cover
    an unsunken-hit cluster.
  * Better fleet placement: Carrier in a hard-to-find spot (corner/edge,
    odd-parity), submarine interior with relocation room.
  * Mine placement: adjacent to high-parity chase targets but NOT touching
    own ships (so mines don't get spuriously revealed).
  * Add small bonus to placements that include disclosed cells (defender
    just told us a ship cell is in that 2x2).
"""

from __future__ import annotations

import random

FLEET_LEN = {"Carrier": 5, "Battleship": 4, "Cruiser": 3, "Submarine": 3, "Destroyer": 2}


def new_game(config: dict) -> dict:
    return {
        "rng": random.Random(config["seed"]),
        "board_size": config["board_size"],
        "fleet": list(config["fleet"]),
        "last_action_was_spread": False,
        "mine_cells": [],  # cells where a mine was triggered (for avoidance)
    }


# -------- fleet placement -------------------------------------------------

def setup_fleet(state, board_size, fleet, mine_count):
    rng = state["rng"]
    n = board_size
    for _ in range(300):
        placements = {}
        occupied = set()

        def fits(start, length, horiz):
            r, c = start
            cells = []
            for i in range(length):
                rr, cc = (r, c + i) if horiz else (r + i, c)
                if not (0 <= rr < n and 0 <= cc < n):
                    return None
                if (rr, cc) in occupied:
                    return None
                cells.append((rr, cc))
            return cells

        # Carrier first (largest forfeit if sunk) — hide it on edges with odd parity.
        order = ["Carrier", "Battleship", "Cruiser", "Destroyer", "Submarine"]
        ok = True
        for name in order:
            length = FLEET_LEN[name]
            cands = []
            for r in range(n):
                for c in range(n):
                    for horiz in (True, False):
                        cells = fits((r, c), length, horiz)
                        if cells is None:
                            continue
                        if name == "Submarine":
                            # Interior so it can relocate freely later.
                            edge_dist = min(min(rr, n - 1 - rr) for rr, _ in cells) + \
                                        min(min(cc, n - 1 - cc) for _, cc in cells)
                            w = 1 + edge_dist * 3
                        elif name == "Carrier":
                            # Carrier: very edge-friendly, all-odd-parity preferred.
                            edge_touch = sum(
                                1 for rr, cc in cells
                                if rr == 0 or rr == n - 1 or cc == 0 or cc == n - 1
                            )
                            odd_par = sum(1 for rr, cc in cells if (rr + cc) % 2 == 1)
                            w = 1 + edge_touch * 3 + odd_par * 2
                        else:
                            edge_touch = sum(
                                1 for rr, cc in cells
                                if rr == 0 or rr == n - 1 or cc == 0 or cc == n - 1
                            )
                            odd_par = sum(1 for rr, cc in cells if (rr + cc) % 2 == 1)
                            w = 1 + edge_touch * 2 + odd_par
                        cands.append((w, (r, c), horiz, cells))
            if not cands:
                ok = False
                break
            total = sum(w for w, *_ in cands)
            pick = rng.uniform(0, total)
            acc = 0
            chosen = cands[-1]
            for entry in cands:
                acc += entry[0]
                if acc >= pick:
                    chosen = entry
                    break
            _, start, horiz, cells = chosen
            placements[name] = {"start": start, "horizontal": horiz}
            for cell in cells:
                occupied.add(cell)

        if not ok:
            continue

        mines = []
        forbidden = set(occupied)
        # Ban orthogonal neighbours of own ships (so mines don't reveal them
        # via the 2x2 sector hint when they go off).
        ship_neighbours = set()
        for cell in occupied:
            r, c = cell
            for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                rr, cc = r + dr, c + dc
                if 0 <= rr < n and 0 <= cc < n:
                    ship_neighbours.add((rr, cc))
        attempts = 0
        while len(mines) < mine_count and attempts < 600:
            attempts += 1
            r = rng.randrange(n)
            c = rng.randrange(n)
            if (r, c) in forbidden:
                continue
            # Strongly prefer even-parity (parity-bot targets) cells.
            if (r + c) % 2 != 0:
                if rng.random() < 0.85:
                    continue
            # Avoid near-edge corner cells (parity bots hit there last).
            if r in (0, n - 1) and c in (0, n - 1):
                if rng.random() < 0.7:
                    continue
            # Mines next to own ships: revealing the 2x2 will leak ship.
            if (r, c) in ship_neighbours and rng.random() < 0.6:
                continue
            # Mines cannot be orthogonally adjacent to another mine.
            if any(abs(r - mr) + abs(c - mc) == 1 for mr, mc in mines):
                continue
            mines.append((r, c))
            forbidden.add((r, c))
        if len(mines) != mine_count:
            continue

        return {"ships": placements, "mines": mines}
    return None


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

    # Mine vicinity penalty — cells orthogonally adjacent to triggered mines
    # are slightly suspicious (defender often placed mines near ships, but the
    # area is *not* the ship itself).
    mine_penalty = {}
    for mr, mc in mine_cells:
        for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            rr, cc = mr + dr, mc + dc
            if 0 <= rr < n and 0 <= cc < n:
                mine_penalty[(rr, cc)] = mine_penalty.get((rr, cc), 0) + 1

    for L in remaining_lengths:
        for r in range(n):
            for c in range(n - L + 1):
                cells = [(r, c + i) for i in range(L)]
                ok = True
                covers_hit = 0
                covers_disc = 0
                penalty = 0
                for rr, cc in cells:
                    if _is_blocked(knowledge[rr][cc], K):
                        ok = False
                        break
                    if (rr, cc) in hit_cells:
                        covers_hit += 1
                    if (rr, cc) in disc_cells:
                        covers_disc += 1
                    penalty += mine_penalty.get((rr, cc), 0)
                if not ok:
                    continue
                w = 1.0
                if covers_hit > 0:
                    w *= 1.0 + 30.0 * covers_hit
                if covers_disc > 0:
                    w *= 1.0 + 1.5 * covers_disc
                if penalty > 0:
                    w *= 0.7 ** penalty
                for rr, cc in cells:
                    prob[rr][cc] += w
        for c in range(n):
            for r in range(n - L + 1):
                cells = [(r + i, c) for i in range(L)]
                ok = True
                covers_hit = 0
                covers_disc = 0
                penalty = 0
                for rr, cc in cells:
                    if _is_blocked(knowledge[rr][cc], K):
                        ok = False
                        break
                    if (rr, cc) in hit_cells:
                        covers_hit += 1
                    if (rr, cc) in disc_cells:
                        covers_disc += 1
                    penalty += mine_penalty.get((rr, cc), 0)
                if not ok:
                    continue
                w = 1.0
                if covers_hit > 0:
                    w *= 1.0 + 30.0 * covers_hit
                if covers_disc > 0:
                    w *= 1.0 + 1.5 * covers_disc
                if penalty > 0:
                    w *= 0.7 ** penalty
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
                left = (r, c_left - 1)
                right = (r, c_right + 1)
                if left[1] >= 0 and knowledge[left[0]][left[1]] == UNK:
                    in_line.append(left)
                if right[1] < n and knowledge[right[0]][right[1]] == UNK:
                    in_line.append(right)
            if v_len >= 2:
                top = (r_top - 1, c)
                bot = (r_bot + 1, c)
                if top[0] >= 0 and knowledge[top[0]][top[1]] == UNK:
                    in_line.append(top)
                if bot[0] < n and knowledge[bot[0]][bot[1]] == UNK:
                    in_line.append(bot)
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
            if knowledge[r][c] == K["UNKNOWN"]:
                return (r, c)
        return cells[0]
    r0, c0 = rs[0], cs[0]
    placements = []
    for i in range(3):
        placements.append([(r0 + i, c0 + j) for j in range(3)])
        placements.append([(r0 + j, c0 + i) for j in range(3)])
    valid = []
    for p in placements:
        if all(knowledge[r][c] != K["MISS"] and knowledge[r][c] != K["MINE"] and knowledge[r][c] != K["SUNK"] for r, c in p):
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


# -------- main move -------------------------------------------------------

def _track_mines(state, observation, K):
    n = observation["board_size"]
    knowledge = observation["my_attack_knowledge"]
    found = []
    for r in range(n):
        for c in range(n):
            if knowledge[r][c] == K["MINE"]:
                found.append((r, c))
    state["mine_cells"] = found


def move(state: dict, observation: dict) -> tuple:
    rng = state["rng"]
    n = observation["board_size"]
    knowledge = observation["my_attack_knowledge"]
    K = observation["constants"]
    fleet_spec = observation.get("fleet_spec", [(name, length) for name, length in FLEET_LEN.items()])
    UNK = K["UNKNOWN"]
    DISC = K["DISCLOSED"]
    HIT = K["HIT"]
    can_relocate = observation.get("can_relocate_submarine", False)
    spread_charges = observation.get("my_spread_charges", 0)
    consec_spreads = observation.get("my_consecutive_spreads", 0)
    sub_disclosed = observation.get("my_sub_disclosed_to_opponent", False)
    reveal_cells = observation.get("opp_sub_reveal_cells", []) or []
    ammo_pools = observation.get("my_ammo_pools", {})
    total_ammo = sum(ammo_pools.values()) if ammo_pools else 77
    ships_sunk_by_me = observation.get("ships_sunk_by_me", 0)
    ships_left = 5 - ships_sunk_by_me
    my_score = observation.get("my_score", 40)

    _track_mines(state, observation, K)

    # 1) Sub reveal — best 1 shot
    if reveal_cells:
        target = _sub_reveal_best(knowledge, n, K, reveal_cells)
        if target is not None and knowledge[target[0]][target[1]] == UNK:
            state["last_action_was_spread"] = False
            return ("fire", target)

    remaining = _remaining_ship_lengths(knowledge, n, K, fleet_spec)
    prob = _build_prob_map(knowledge, n, K, remaining, state["mine_cells"])

    # 2) Disclosed sector — fire at highest-prob disclosed cell
    disclosed = [(r, c) for r in range(n) for c in range(n) if knowledge[r][c] == DISC]
    if disclosed:
        best = max(disclosed, key=lambda cell: prob[cell[0]][cell[1]])
        state["last_action_was_spread"] = False
        return ("fire", best)

    # 3) Streak extension
    in_line, orthogonal = _hit_extension_targets(knowledge, n, K)
    if in_line:
        best = max(in_line, key=lambda cell: prob[cell[0]][cell[1]])
        state["last_action_was_spread"] = False
        return ("fire", best)
    if orthogonal:
        best = max(orthogonal, key=lambda cell: prob[cell[0]][cell[1]])
        state["last_action_was_spread"] = False
        return ("fire", best)

    # 4) Spread decision — use them more aggressively. They drain the special
    #    pool, not the normal pool, so each spread is "extra free shots".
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
                for dr in (0, 1):
                    for dc in (0, 1):
                        rr, cc = r + dr, c + dc
                        st = knowledge[rr][cc]
                        if st in (K["MISS"], K["SUNK"], K["MINE"]):
                            bad = True
                            break
                        s += prob[rr][cc]
                    if bad:
                        break
                if bad:
                    continue
                # Bonus if mine cells nearby (suggests we shouldn't spread there).
                near_mine = any(
                    (r + dr, c + dc) in state["mine_cells"] or
                    (r + 1 + dr, c + dc) in state["mine_cells"] or
                    (r + dr, c + 1 + dc) in state["mine_cells"]
                    for dr in (-1, 0, 1) for dc in (-1, 0, 1)
                )
                if near_mine:
                    s *= 0.5
                if s > best_val:
                    best_val = s
                    best_tl = (r, c)

        total_prob = sum(sum(row) for row in prob)
        unk_count = sum(1 for r in range(n) for c in range(n) if knowledge[r][c] == UNK)
        if best_tl is not None and unk_count > 0:
            avg_prob = total_prob / max(unk_count, 1)
            # Looser threshold — fire when the 2x2 mass is ~1.6x random average.
            threshold = 4.0 * avg_prob * 1.6
            # Always burn the last spread by mid-game; don't horde.
            if spread_charges == 1:
                threshold *= 0.7
            if best_val >= threshold:
                state["last_action_was_spread"] = True
                return ("spread", best_tl)

    # 5) Highest-prob UNKNOWN cell, with even-parity tiebreaker.
    best = None
    best_p = -1.0
    for r in range(n):
        for c in range(n):
            if knowledge[r][c] != UNK:
                continue
            p = prob[r][c]
            if p > best_p or (p == best_p and (r + c) % 2 == 0):
                best_p = p
                best = (r, c)
    state["last_action_was_spread"] = False
    if best is None:
        for r in range(n):
            for c in range(n):
                if knowledge[r][c] == UNK:
                    return ("fire", (r, c))
        return ("fire", (0, 0))
    return ("fire", best)
