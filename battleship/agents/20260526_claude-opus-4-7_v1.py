"""Battleship bot — claude-opus-4-7 v1 (blackbox).

Strategy:
  * Maintain a per-cell probability score by enumerating remaining-ship
    placements consistent with knowledge (miss/mine/sunk block; hit cells
    must be covered by some unsunken ship).
  * Cash disclosed-sector hints immediately.
  * Resolve unsunken HIT clusters by extending in the established orientation.
  * On opp_sub_reveal_cells, enumerate the 6 sub placements consistent with
    the cells fired in the 3x3 and shoot at the most-covered legal cell.
  * Fire a spread when a 2x2 area has expected hits >= 2.5 against the map,
    and avoid consecutive spreads.
  * setup_fleet places ships on parity-hard, edge/corner-heavy spots with
    submarine interior; mines are placed near typical chase targets.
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
    }


# -------- fleet placement -------------------------------------------------

def setup_fleet(state, board_size, fleet, mine_count):
    rng = state["rng"]
    n = board_size
    # Try a few attempts to find a valid placement using a "hard-to-find" prior.
    # Strategy: prefer corners and edges, submarine interior, mines near common
    # chase targets (center-ish even-parity cells).
    for _ in range(200):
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

        # Order: largest first to make placement feasible.
        order = ["Carrier", "Battleship", "Cruiser", "Destroyer", "Submarine"]
        # Build a candidate-priority list per ship.
        ok = True
        for name in order:
            length = FLEET_LEN[name]
            # Build candidates with weights — edge/corner heavy for non-sub.
            cands = []
            for r in range(n):
                for c in range(n):
                    for horiz in (True, False):
                        cells = fits((r, c), length, horiz)
                        if cells is None:
                            continue
                        # Weight: submarine should be interior, others edge-friendly.
                        if name == "Submarine":
                            # Interior = far from all 4 edges; prefer rows/cols 3..6.
                            edge_dist = min(min(rr, n - 1 - rr) for rr, _ in cells) + \
                                        min(min(cc, n - 1 - cc) for _, cc in cells)
                            w = 1 + edge_dist * 3
                        else:
                            edge_touch = sum(
                                1 for rr, cc in cells
                                if rr == 0 or rr == n - 1 or cc == 0 or cc == n - 1
                            )
                            # Odd-parity bias: cells where (r+c)%2==1 hurt parity bots.
                            odd_par = sum(1 for rr, cc in cells if (rr + cc) % 2 == 1)
                            w = 1 + edge_touch * 2 + odd_par
                        cands.append((w, (r, c), horiz, cells))
            if not cands:
                ok = False
                break
            # Weighted random sample.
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

        # Mines: pick non-orthogonal-adjacent water cells, biased toward
        # typical chase targets (even parity, interior).
        mines = []
        forbidden = set(occupied)
        attempts = 0
        while len(mines) < mine_count and attempts < 500:
            attempts += 1
            r = rng.randrange(n)
            c = rng.randrange(n)
            if (r, c) in forbidden:
                continue
            if (r + c) % 2 != 0:
                # Bias toward even-parity but allow with low chance.
                if rng.random() < 0.7:
                    continue
            # Bias toward cells adjacent to ships (chase targets).
            adj_ship = any(
                (r + dr, c + dc) in occupied
                for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1))
            )
            if not adj_ship and rng.random() < 0.5:
                continue
            # Mines cannot be orthogonally adjacent to another mine.
            if any(
                abs(r - mr) + abs(c - mc) == 1
                for mr, mc in mines
            ):
                continue
            mines.append((r, c))
            forbidden.add((r, c))
        if len(mines) != mine_count:
            continue

        return {"ships": placements, "mines": mines}
    return None


# -------- helpers ---------------------------------------------------------

def _sunk_lengths(knowledge, n, K):
    """Find lengths of ships that are fully sunk on the attack board."""
    SUNK = K["SUNK"]
    visited = [[False] * n for _ in range(n)]
    lengths = []
    for r in range(n):
        for c in range(n):
            if knowledge[r][c] != SUNK or visited[r][c]:
                continue
            # Find run horizontally if there's >1, else vertically.
            # A ship is a straight line of length L.
            run_h = [(r, c)]
            cc = c + 1
            while cc < n and knowledge[r][cc] == SUNK:
                run_h.append((r, cc))
                cc += 1
            run_v = [(r, c)]
            rr = r + 1
            while rr < n and knowledge[rr][c] == SUNK:
                run_v.append((rr, c))
                rr += 1
            run = run_h if len(run_h) >= len(run_v) else run_v
            for cell in run:
                visited[cell[0]][cell[1]] = True
            lengths.append(len(run))
    return lengths


def _remaining_ship_lengths(knowledge, n, K, fleet_spec):
    """Estimate which ship lengths remain alive on the opponent."""
    sunk = sorted(_sunk_lengths(knowledge, n, K), reverse=True)
    all_lens = sorted([L for _, L in fleet_spec], reverse=True)
    remaining = list(all_lens)
    for L in sunk:
        # Remove the first matching length.
        if L in remaining:
            remaining.remove(L)
        else:
            # No match — skip (could be a misread; degrade gracefully).
            pass
    return remaining


def _is_blocked(cell_state, K):
    """Cells where no remaining ship may sit."""
    return cell_state in (K["MISS"], K["MINE"], K["SUNK"])


def _build_prob_map(knowledge, n, K, remaining_lengths, hit_clusters):
    """Sum placements of remaining ships consistent with knowledge.

    Returns a 10x10 float array. Each remaining ship of length L contributes
    +1 (with hit-coverage boost) to each cell of each valid placement.
    """
    prob = [[0.0] * n for _ in range(n)]
    HIT = K["HIT"]
    # Hit cells: unsunken hits — must be covered by SOME remaining ship.
    hit_cells = {
        (r, c) for r in range(n) for c in range(n) if knowledge[r][c] == HIT
    }

    for L in remaining_lengths:
        # Horizontal placements
        for r in range(n):
            for c in range(n - L + 1):
                cells = [(r, c + i) for i in range(L)]
                ok = True
                covers_hit = 0
                for rr, cc in cells:
                    if _is_blocked(knowledge[rr][cc], K):
                        ok = False
                        break
                    if (rr, cc) in hit_cells:
                        covers_hit += 1
                if not ok:
                    continue
                # Weight: base + hit-coverage bonus (linear) + extra if
                # the placement extends a known orientation cluster.
                w = 1.0
                if covers_hit > 0:
                    w *= 1.0 + 20.0 * covers_hit
                for rr, cc in cells:
                    prob[rr][cc] += w
        # Vertical placements
        for c in range(n):
            for r in range(n - L + 1):
                cells = [(r + i, c) for i in range(L)]
                ok = True
                covers_hit = 0
                for rr, cc in cells:
                    if _is_blocked(knowledge[rr][cc], K):
                        ok = False
                        break
                    if (rr, cc) in hit_cells:
                        covers_hit += 1
                if not ok:
                    continue
                w = 1.0
                if covers_hit > 0:
                    w *= 1.0 + 20.0 * covers_hit
                for rr, cc in cells:
                    prob[rr][cc] += w
    return prob


def _hit_extension_targets(knowledge, n, K):
    """Pick continuation targets for unsunken HIT streaks.

    For each maximal-line of HITs, prefer the two endpoint extensions in
    the same orientation; otherwise return orthogonal unknown neighbours.
    """
    HIT = K["HIT"]
    SUNK = K["SUNK"]
    UNK = K["UNKNOWN"]
    targets_in_line = []
    targets_orthogonal = []
    for r in range(n):
        for c in range(n):
            if knowledge[r][c] != HIT:
                continue
            # Horizontal run including (r, c)
            cc = c
            while cc > 0 and knowledge[r][cc - 1] == HIT:
                cc -= 1
            c_left = cc
            cc = c
            while cc < n - 1 and knowledge[r][cc + 1] == HIT:
                cc += 1
            c_right = cc
            h_len = c_right - c_left + 1
            # Vertical run
            rr = r
            while rr > 0 and knowledge[rr - 1][c] == HIT:
                rr -= 1
            r_top = rr
            rr = r
            while rr < n - 1 and knowledge[rr + 1][c] == HIT:
                rr += 1
            r_bot = rr
            v_len = r_bot - r_top + 1

            if h_len >= 2:
                # Horizontal line
                left = (r, c_left - 1)
                right = (r, c_right + 1)
                if 0 <= left[1] and knowledge[left[0]][left[1]] == UNK:
                    targets_in_line.append(left)
                if right[1] < n and knowledge[right[0]][right[1]] == UNK:
                    targets_in_line.append(right)
            if v_len >= 2:
                # Vertical line
                top = (r_top - 1, c)
                bot = (r_bot + 1, c)
                if 0 <= top[0] and knowledge[top[0]][top[1]] == UNK:
                    targets_in_line.append(top)
                if bot[0] < n and knowledge[bot[0]][bot[1]] == UNK:
                    targets_in_line.append(bot)
            if h_len == 1 and v_len == 1:
                # Lone hit — try all 4 neighbours.
                for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    nr, nc = r + dr, c + dc
                    if 0 <= nr < n and 0 <= nc < n and knowledge[nr][nc] == UNK:
                        targets_orthogonal.append((nr, nc))
    return targets_in_line, targets_orthogonal


def _sub_reveal_best(knowledge, n, K, reveal_cells):
    """Given 9 cells (3x3) where opp sub lives, return best target."""
    if not reveal_cells:
        return None
    cells = list(reveal_cells)
    # Determine 3x3 bounding box.
    rs = sorted(set(r for r, _ in cells))
    cs = sorted(set(c for _, c in cells))
    if len(rs) != 3 or len(cs) != 3:
        # Defensive — shouldn't happen but pick first unknown.
        for r, c in cells:
            if knowledge[r][c] == K["UNKNOWN"]:
                return (r, c)
        return cells[0]
    r0, c0 = rs[0], cs[0]
    # Enumerate 6 sub placements: 3 horizontal rows + 3 vertical cols, each length 3.
    placements = []
    for i in range(3):
        placements.append([(r0 + i, c0 + j) for j in range(3)])  # horizontal
        placements.append([(r0 + j, c0 + i) for j in range(3)])  # vertical
    # Eliminate placements crossing a 'miss' cell.
    valid = []
    for p in placements:
        if all(knowledge[r][c] != K["MISS"] and knowledge[r][c] != K["MINE"] for r, c in p):
            valid.append(p)
    if not valid:
        valid = placements
    # Count coverage per cell.
    counts = {}
    for p in valid:
        for cell in p:
            counts[cell] = counts.get(cell, 0) + 1
    # Pick highest-count cell that is still UNKNOWN (or sub_reveal).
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


def _spread_score(knowledge, n, K, top_left, prob):
    """EV proxy for a spread at top-left (covers (r,c)..(r+1,c+1))."""
    r, c = top_left
    if r < 0 or c < 0 or r + 1 >= n or c + 1 >= n:
        return -1e9, 0
    cells = [(r, c), (r, c + 1), (r + 1, c), (r + 1, c + 1)]
    s = 0.0
    expected_hits = 0.0
    total_prob_norm = 0.0
    for rr, cc in cells:
        st = knowledge[rr][cc]
        if st in (K["MISS"], K["SUNK"]):
            return -1e9, 0  # wasted cell
        if st == K["MINE"]:
            return -1e9, 0
        # 'unknown', 'hit', 'disclosed', 'sub_reveal' all allowed
        total_prob_norm += prob[rr][cc]
        # Treat probability mass as a soft hit-rate proxy.
    # We can't truly normalize without knowing total ship area; just compare.
    return total_prob_norm, expected_hits


# -------- main move -------------------------------------------------------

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
    my_score = observation.get("my_score", 40)
    ammo_pools = observation.get("my_ammo_pools", {})
    total_ammo = sum(ammo_pools.values()) if ammo_pools else 77

    # 1) Sub reveal — one-shot only chance. Pick the highest-coverage cell.
    if reveal_cells:
        target = _sub_reveal_best(knowledge, n, K, reveal_cells)
        if target is not None:
            r, c = target
            if knowledge[r][c] != UNK:
                # Already attacked — fall through.
                pass
            else:
                state["last_action_was_spread"] = False
                return ("fire", (r, c))

    # 2) Disclosed sector — defender just told us a ship cell is here.
    disclosed = [
        (r, c)
        for r in range(n)
        for c in range(n)
        if knowledge[r][c] == DISC
    ]
    if disclosed:
        # Pick the disclosed cell with highest prob-map score below.
        remaining = _remaining_ship_lengths(knowledge, n, K, fleet_spec)
        prob = _build_prob_map(knowledge, n, K, remaining, [])
        best = max(disclosed, key=lambda cell: prob[cell[0]][cell[1]])
        state["last_action_was_spread"] = False
        return ("fire", best)

    # 3) Streak extension — if we have unsunken HIT runs, prefer line extension.
    in_line, orthogonal = _hit_extension_targets(knowledge, n, K)
    if in_line:
        # Score them via probability map.
        remaining = _remaining_ship_lengths(knowledge, n, K, fleet_spec)
        prob = _build_prob_map(knowledge, n, K, remaining, [])
        best = max(in_line, key=lambda cell: prob[cell[0]][cell[1]])
        state["last_action_was_spread"] = False
        return ("fire", best)
    if orthogonal:
        remaining = _remaining_ship_lengths(knowledge, n, K, fleet_spec)
        prob = _build_prob_map(knowledge, n, K, remaining, [])
        best = max(orthogonal, key=lambda cell: prob[cell[0]][cell[1]])
        state["last_action_was_spread"] = False
        return ("fire", best)

    # 4) Build probability map.
    remaining = _remaining_ship_lengths(knowledge, n, K, fleet_spec)
    prob = _build_prob_map(knowledge, n, K, remaining, [])

    # 5) Consider spread — only when we have charges, no consecutive-spread risk,
    #    sub still alive, and an area shows strong concentrated probability mass.
    spread_was_last = state.get("last_action_was_spread", False)
    can_spread = (
        spread_charges > 0
        and not spread_was_last  # never fire 2 consecutively
        and not sub_disclosed
        and consec_spreads == 0
    )
    if can_spread:
        # Find best 2x2 by sum of probabilities (with at least one HIT- or disclosed-rich area).
        best_tl = None
        best_val = 0.0
        for r in range(n - 1):
            for c in range(n - 1):
                s = 0.0
                bad = False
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
                if s > best_val:
                    best_val = s
                    best_tl = (r, c)

        # Heuristic threshold: probability mass much higher than blind average.
        # Blind average across the map: total prob / cells.
        total_prob = sum(sum(row) for row in prob)
        unk_count = sum(1 for r in range(n) for c in range(n) if knowledge[r][c] == UNK)
        if best_tl is not None and unk_count > 0:
            avg_prob = total_prob / max(unk_count, 1)
            # Expect each cell ~avg_prob; 4 cells ~4*avg. Fire if >3x that.
            threshold = max(4.0 * avg_prob * 2.5, 1.0)
            # Tighten threshold if we have many spreads left & late game,
            # loosen if we still have all 3 spreads and many ships remain.
            ships_alive = 5 - observation.get("ships_sunk_by_me", 0)
            if ships_alive >= 3 and spread_charges == 3:
                # Don't burn first spread too early — keep one for endgame.
                threshold *= 1.3
            if best_val >= threshold:
                state["last_action_was_spread"] = True
                return ("spread", best_tl)

    # 6) Otherwise, fire at highest-probability UNKNOWN cell.
    best = None
    best_p = -1.0
    for r in range(n):
        for c in range(n):
            if knowledge[r][c] != UNK:
                continue
            p = prob[r][c]
            if p > best_p:
                best_p = p
                best = (r, c)
    state["last_action_was_spread"] = False
    if best is None:
        # Fall-back: any unknown
        for r in range(n):
            for c in range(n):
                if knowledge[r][c] == UNK:
                    return ("fire", (r, c))
        return ("fire", (0, 0))
    return ("fire", best)
