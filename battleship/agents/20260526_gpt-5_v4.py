from __future__ import annotations

import random
from collections import Counter, deque


ORTH = ((-1, 0), (1, 0), (0, -1), (0, 1))


def new_game(config: dict) -> dict:
    return {
        "rng": random.Random(config["seed"]),
        "board_size": config["board_size"],
        "fleet": list(config["fleet"]),
    }


def setup_fleet(state, board_size: int, fleet: list, mine_count: int) -> dict | None:
    return {
        "ships": {
            "Carrier": {"start": (5, 0), "horizontal": False},
            "Battleship": {"start": (0, 9), "horizontal": False},
            "Cruiser": {"start": (0, 4), "horizontal": True},
            "Destroyer": {"start": (9, 7), "horizontal": True},
            "Submarine": {"start": (3, 0), "horizontal": True},
        },
        "mines": [(4, 0), (0, 7)],
    }


def move(state: dict, observation: dict) -> tuple:
    rng = state["rng"]
    n = observation["board_size"]
    k = observation["my_attack_knowledge"]
    const = observation["constants"]

    unknown = const["UNKNOWN"]
    hit = const["HIT"]
    miss = const["MISS"]
    mine = const["MINE"]
    sunk = const["SUNK"]
    disclosed_value = const.get("DISCLOSED", "disclosed")
    sub_reveal = const.get("SUB_REVEAL", "sub_reveal")

    # A submarine sonar reveal lasts for one action; take the best-covered cell.
    reveal_cells = observation.get("opp_sub_reveal_cells") or []
    if reveal_cells:
        shot = best_sub_reveal_shot(reveal_cells, k, unknown, hit, miss, mine, sunk)
        if shot is not None:
            return ("fire", shot)

    # Mine disclosures are guaranteed to contain at least one ship cell.
    disclosed = cells_with(k, n, disclosed_value)
    if disclosed:
        return ("fire", choose_best(disclosed, source_probability_map(k, n, state["fleet"], const), rng))

    # Finish ships already wounded before spending search missiles.
    chase = chase_targets(k, n, unknown, hit)
    if chase:
        return ("fire", choose_best(chase, source_probability_map(k, n, state["fleet"], const), rng))

    # Use spreads only when the 2x2 box is dense with unknown ship probability.
    spread = choose_spread_ev(observation, k, n, const, state["fleet"])
    if spread is not None:
        return ("spread", spread)

    probs = source_probability_map(k, n, state["fleet"], const)
    candidates = [(r, c) for r in range(n) for c in range(n) if k[r][c] in (unknown, sub_reveal)]
    if not candidates:
        candidates = [(r, c) for r in range(n) for c in range(n) if k[r][c] == disclosed_value]
    if candidates:
        return ("fire", choose_best(candidates, probs, rng))
    return ("fire", (0, 0))


def cells_with(k, n, value):
    return [(r, c) for r in range(n) for c in range(n) if k[r][c] == value]


def choose_best(cells, scores, rng):
    best = max(scores.get(cell, 0.0) for cell in cells)
    tied = [cell for cell in cells if scores.get(cell, 0.0) == best]
    return rng.choice(tied)


def sunk_lengths(k, n, sunk_value):
    seen = set()
    lengths = []
    for r in range(n):
        for c in range(n):
            if k[r][c] != sunk_value or (r, c) in seen:
                continue
            q = deque([(r, c)])
            seen.add((r, c))
            cells = []
            while q:
                cr, cc = q.popleft()
                cells.append((cr, cc))
                for dr, dc in ORTH:
                    nr, nc = cr + dr, cc + dc
                    if 0 <= nr < n and 0 <= nc < n and (nr, nc) not in seen and k[nr][nc] == sunk_value:
                        seen.add((nr, nc))
                        q.append((nr, nc))
            lengths.append(len(cells))
    return lengths


def remaining_lengths(k, n, fleet, sunk_value):
    counts = Counter(length for _, length in fleet)
    for length in sunk_lengths(k, n, sunk_value):
        if counts[length] > 0:
            counts[length] -= 1
    result = []
    for length, count in counts.items():
        result.extend([length] * count)
    return result or [2]


def probability_map(k, n, fleet, const):
    unknown = const["UNKNOWN"]
    hit = const["HIT"]
    miss = const["MISS"]
    mine = const["MINE"]
    sunk = const["SUNK"]
    disclosed_value = const.get("DISCLOSED", "disclosed")
    sub_reveal = const.get("SUB_REVEAL", "sub_reveal")

    blocked = {miss, mine, sunk}
    targets = cells_with(k, n, hit)
    lengths = remaining_lengths(k, n, fleet, sunk)
    scores = {(r, c): 0.0 for r in range(n) for c in range(n)}

    for length in lengths:
        for horizontal in (True, False):
            max_r = n if horizontal else n - length + 1
            max_c = n - length + 1 if horizontal else n
            for r in range(max_r):
                for c in range(max_c):
                    cells = [(r, c + i) if horizontal else (r + i, c) for i in range(length)]
                    vals = [k[rr][cc] for rr, cc in cells]
                    if any(v in blocked for v in vals):
                        continue
                    covered_hits = sum(1 for cell in cells if cell in targets)
                    if targets and covered_hits == 0:
                        weight = 0.15
                    else:
                        weight = 1.0 + 9.0 * covered_hits
                    for rr, cc in cells:
                        if k[rr][cc] in (unknown, disclosed_value, sub_reveal):
                            scores[(rr, cc)] += weight

    # Checkerboard pressure remains useful for the length-2 destroyer search.
    for r in range(n):
        for c in range(n):
            if k[r][c] in (unknown, disclosed_value, sub_reveal) and (r + c) % 2 == 0:
                scores[(r, c)] += 0.35
    return scores


def hit_clusters(k, n, hit_value):
    seen = set()
    out = []
    for r in range(n):
        for c in range(n):
            if k[r][c] != hit_value or (r, c) in seen:
                continue
            q = deque([(r, c)])
            seen.add((r, c))
            group = []
            while q:
                cr, cc = q.popleft()
                group.append((cr, cc))
                for dr, dc in ORTH:
                    nb = (cr + dr, cc + dc)
                    if 0 <= nb[0] < n and 0 <= nb[1] < n and nb not in seen and k[nb[0]][nb[1]] == hit_value:
                        seen.add(nb)
                        q.append(nb)
            out.append(group)
    return out


def cluster_orientation(cells):
    if len(cells) <= 1:
        return None
    rows = {r for r, _ in cells}
    cols = {c for _, c in cells}
    if len(rows) == 1 and len(cols) > 1:
        return "H"
    if len(cols) == 1 and len(rows) > 1:
        return "V"
    return None


def source_probability_map(k, n, fleet, const):
    unknown = const["UNKNOWN"]
    hit = const["HIT"]
    miss = const["MISS"]
    mine = const["MINE"]
    sunk = const["SUNK"]
    disclosed_value = const.get("DISCLOSED", "disclosed")
    sub_reveal = const.get("SUB_REVEAL", "sub_reveal")
    lengths = remaining_lengths(k, n, fleet, sunk)
    active_hits = set(cells_with(k, n, hit))
    clusters = hit_clusters(k, n, hit)
    cluster_info = [(set(group), cluster_orientation(group)) for group in clusters]
    scores = {(r, c): 0.0 for r in range(n) for c in range(n)}

    def blocked(rr, cc):
        return k[rr][cc] in (miss, mine, sunk)

    def weight_for(cells, orientation):
        cell_set = set(cells)
        for cluster_set, orient in cluster_info:
            if cluster_set.issubset(cell_set) and orient is not None and orient != orientation:
                return None
        weight = 1.0
        covered_cluster = False
        for cluster_set, orient in cluster_info:
            if cluster_set.issubset(cell_set):
                covered_cluster = True
                weight *= 600.0
                if orient is not None and orient == orientation:
                    weight *= 20.0
        if not covered_cluster:
            covered = sum(1 for cell in cells if cell in active_hits)
            if covered:
                weight *= 80.0 ** covered
        return weight

    for length in lengths:
        for r in range(n):
            for c in range(n - length + 1):
                cells = [(r, c + i) for i in range(length)]
                if any(blocked(rr, cc) for rr, cc in cells):
                    continue
                weight = weight_for(cells, "H")
                if weight is None:
                    continue
                for cell in cells:
                    if cell not in active_hits and k[cell[0]][cell[1]] in (unknown, disclosed_value, sub_reveal):
                        scores[cell] += weight
        for c in range(n):
            for r in range(n - length + 1):
                cells = [(r + i, c) for i in range(length)]
                if any(blocked(rr, cc) for rr, cc in cells):
                    continue
                weight = weight_for(cells, "V")
                if weight is None:
                    continue
                for cell in cells:
                    if cell not in active_hits and k[cell[0]][cell[1]] in (unknown, disclosed_value, sub_reveal):
                        scores[cell] += weight
    return scores


def chase_targets(k, n, unknown, hit):
    hits = cells_with(k, n, hit)
    if not hits:
        return []
    hit_set = set(hits)
    targets = set()

    # Connected hit groups let us infer orientation.
    seen = set()
    for cell in hits:
        if cell in seen:
            continue
        group = []
        q = deque([cell])
        seen.add(cell)
        while q:
            r, c = q.popleft()
            group.append((r, c))
            for dr, dc in ORTH:
                nb = (r + dr, c + dc)
                if nb in hit_set and nb not in seen:
                    seen.add(nb)
                    q.append(nb)
        rows = {r for r, _ in group}
        cols = {c for _, c in group}
        if len(group) >= 2 and len(rows) == 1:
            r = next(iter(rows))
            lo, hi = min(c for _, c in group), max(c for _, c in group)
            for c in (lo - 1, hi + 1):
                if 0 <= c < n and k[r][c] == unknown:
                    targets.add((r, c))
        elif len(group) >= 2 and len(cols) == 1:
            c = next(iter(cols))
            lo, hi = min(r for r, _ in group), max(r for r, _ in group)
            for r in (lo - 1, hi + 1):
                if 0 <= r < n and k[r][c] == unknown:
                    targets.add((r, c))
        else:
            for r, c in group:
                for dr, dc in ORTH:
                    nr, nc = r + dr, c + dc
                    if 0 <= nr < n and 0 <= nc < n and k[nr][nc] == unknown:
                        targets.add((nr, nc))
    return list(targets)


def choose_spread(observation, k, n, const, fleet, rng):
    if observation.get("my_spread_charges", 0) <= 0:
        return None
    if observation.get("my_consecutive_spreads", 0) > 0:
        return None
    if observation.get("my_score", 40) < 12:
        return None

    unknown = const["UNKNOWN"]
    disclosed_value = const.get("DISCLOSED", "disclosed")
    sub_reveal = const.get("SUB_REVEAL", "sub_reveal")
    legal_values = {unknown, disclosed_value, sub_reveal}
    probs = probability_map(k, n, fleet, const)
    best = None
    best_score = 0.0
    for r in range(n - 1):
        for c in range(n - 1):
            box = [(r, c), (r + 1, c), (r, c + 1), (r + 1, c + 1)]
            if any(k[rr][cc] not in legal_values for rr, cc in box):
                continue
            score = sum(probs.get(cell, 0.0) for cell in box)
            if any(k[rr][cc] == disclosed_value for rr, cc in box):
                score += 8.0
            if score > best_score:
                best_score = score
                best = (r, c)
    if best is not None and best_score >= 19.0:
        return best
    return None


def spread_ev(ps, mine_p_each):
    poly = [1.0]
    for p in ps:
        nxt = [0.0] * (len(poly) + 1)
        for i, value in enumerate(poly):
            nxt[i] += value * (1.0 - p)
            nxt[i + 1] += value * p
        poly = nxt
    score_for = {0: -5.0, 1: 5.0, 2: 10.0, 3: 20.0, 4: 40.0}
    no_mine = sum(poly[i] * score_for.get(i, 40.0) for i in range(len(poly)))
    p_mine = 1.0 - (1.0 - mine_p_each) ** len(ps) if ps else 0.0
    zero = poly[0] if poly else 1.0
    with_mine = zero * -10.0
    return (1.0 - p_mine) * no_mine + p_mine * with_mine


def choose_spread_ev(observation, k, n, const, fleet):
    if observation.get("my_spread_charges", 0) <= 0:
        return None
    if observation.get("my_consecutive_spreads", 0) > 0:
        return None
    if observation.get("my_score", 40) < 16:
        return None

    unknown = const["UNKNOWN"]
    hit = const["HIT"]
    miss = const["MISS"]
    mine = const["MINE"]
    sunk = const["SUNK"]
    disclosed_value = const.get("DISCLOSED", "disclosed")
    sub_reveal = const.get("SUB_REVEAL", "sub_reveal")

    probs = source_probability_map(k, n, fleet, const)
    lengths = remaining_lengths(k, n, fleet, sunk)
    total_alive_cells = sum(lengths)
    total_prob = sum(probs.values())
    norm = total_alive_cells / total_prob if total_prob > 0 else 0.0
    unknown_cells = sum(1 for r in range(n) for c in range(n) if k[r][c] == unknown)
    mines_remaining = max(0, 2 - observation.get("mines_hit", 0))
    mine_p = mines_remaining / unknown_cells if unknown_cells else 0.0

    best_anchor = None
    best_ev = -1e9
    for r in range(n - 1):
        for c in range(n - 1):
            cells = [(r, c), (r, c + 1), (r + 1, c), (r + 1, c + 1)]
            blocked = 0
            hits_in = 0
            disclosed_in = 0
            ps = []
            for rr, cc in cells:
                value = k[rr][cc]
                if value in (miss, mine, sunk):
                    blocked += 1
                    ps.append(0.0)
                elif value == hit:
                    hits_in += 1
                elif value in (unknown, disclosed_value, sub_reveal):
                    p = probs.get((rr, cc), 0.0) * norm
                    ps.append(min(1.0, p))
                    if value == disclosed_value:
                        disclosed_in += 1
            if blocked >= 2 or len(ps) < 2:
                continue
            ev = spread_ev(ps, mine_p) + hits_in * 4.0 + disclosed_in * 2.0
            if ev > best_ev:
                best_ev = ev
                best_anchor = (r, c)

    max_p = 0.0
    for r in range(n):
        for c in range(n):
            if k[r][c] == unknown:
                max_p = max(max_p, probs.get((r, c), 0.0) * norm)
    single_fire_ev = max_p * 5.0 + (1.0 - max_p) * -2.0
    threshold = max(single_fire_ev, 2.0) if cells_with(k, n, hit) else 4.5
    if best_anchor is not None and best_ev > threshold:
        return best_anchor
    return None


def best_sub_reveal_shot(reveal_cells, k, unknown, hit, miss, mine, sunk):
    cells = set(tuple(cell) for cell in reveal_cells)
    rows = sorted({r for r, _ in cells})
    cols = sorted({c for _, c in cells})
    placements = []
    for r in rows:
        row_cells = [(r, c) for c in cols]
        if all(cell in cells and k[cell[0]][cell[1]] not in (miss, mine, sunk) for cell in row_cells):
            placements.append(row_cells)
    for c in cols:
        col_cells = [(r, c) for r in rows]
        if all(cell in cells and k[cell[0]][cell[1]] not in (miss, mine, sunk) for cell in col_cells):
            placements.append(col_cells)
    counts = Counter(cell for placement in placements for cell in placement if k[cell[0]][cell[1]] == unknown)
    if counts:
        return counts.most_common(1)[0][0]
    for cell in cells:
        if k[cell[0]][cell[1]] == unknown:
            return cell
    return None
