from __future__ import annotations

import random
from typing import Any


def new_game(config: dict) -> dict:
    return {
        "rng": random.Random(config["seed"]),
        "board_size": config["board_size"],
        "fleet": list(config["fleet"]),
        "mine_count": config["mine_count"],
    }


def _neighbors(r: int, c: int, n: int) -> list[tuple[int, int]]:
    return [(nr, nc) for nr, nc in ((r - 1, c), (r + 1, c), (r, c - 1), (r, c + 1)) if 0 <= nr < n and 0 <= nc < n]


def _sunk_clusters(knowledge: list[list[str]], n: int, sunk_symbol: str) -> list[int]:
    seen = [[False] * n for _ in range(n)]
    sizes: list[int] = []
    for r in range(n):
        for c in range(n):
            if knowledge[r][c] != sunk_symbol or seen[r][c]:
                continue
            stack = [(r, c)]
            size = 0
            seen[r][c] = True
            while stack:
                rr, cc = stack.pop()
                size += 1
                for nr, nc in _neighbors(rr, cc, n):
                    if 0 <= nr < n and 0 <= nc < n and not seen[nr][nc] and knowledge[nr][nc] == sunk_symbol:
                        seen[nr][nc] = True
                        stack.append((nr, nc))
            sizes.append(size)
    return sizes


def _alive_lengths(state: dict, knowledge: list[list[str]], n: int, sunk_symbol: str) -> list[int]:
    alive = [length for _name, length in state["fleet"]]
    for size in _sunk_clusters(knowledge, n, sunk_symbol):
        if size in alive:
            alive.remove(size)
    return alive


def _hit_clusters(knowledge: list[list[str]], n: int, hit_symbol: str) -> list[list[tuple[int, int]]]:
    seen = [[False] * n for _ in range(n)]
    clusters: list[list[tuple[int, int]]] = []
    for r in range(n):
        for c in range(n):
            if knowledge[r][c] != hit_symbol or seen[r][c]:
                continue
            stack = [(r, c)]
            cluster: list[tuple[int, int]] = []
            seen[r][c] = True
            while stack:
                rr, cc = stack.pop()
                cluster.append((rr, cc))
                for nr, nc in _neighbors(rr, cc, n):
                    if 0 <= nr < n and 0 <= nc < n and not seen[nr][nc] and knowledge[nr][nc] == hit_symbol:
                        seen[nr][nc] = True
                        stack.append((nr, nc))
            clusters.append(cluster)
    return clusters


def _cluster_orientation(cells: list[tuple[int, int]]) -> str | None:
    if len(cells) <= 1:
        return None
    rs = {r for r, _ in cells}
    cs = {c for _, c in cells}
    if len(rs) > 1 and len(cs) == 1:
        return "V"
    if len(cs) > 1 and len(rs) == 1:
        return "H"
    return None


def _probability_map(
    state: dict,
    knowledge: list[list[str]],
    n: int,
    K: dict[str, str],
) -> list[list[float]]:
    alive_lengths = _alive_lengths(state, knowledge, n, K["SUNK"])
    prob = [[0.0] * n for _ in range(n)]
    active_hits: set[tuple[int, int]] = set()
    for r in range(n):
        for c in range(n):
            if knowledge[r][c] == K["HIT"]:
                active_hits.add((r, c))
    clusters = _hit_clusters(knowledge, n, K["HIT"])
    cluster_info: list[tuple[set[tuple[int, int]], str | None]] = []
    for cluster in clusters:
        cluster_info.append((set(cluster), _cluster_orientation(cluster)))

    def blocked(r: int, c: int) -> bool:
        return knowledge[r][c] in {K["MISS"], K["MINE"], K["SUNK"]}

    def consider(cells: list[tuple[int, int]], orientation: str) -> float | None:
        cell_set = set(cells)
        weight = 1.0
        covered_any_cluster = False
        for cs, ori in cluster_info:
            if cs.issubset(cell_set) and ori is not None and ori != orientation:
                return None
            if cs.issubset(cell_set):
                covered_any_cluster = True
                weight *= 600.0
                if ori is not None and ori == orientation:
                    weight *= 20.0
        if not covered_any_cluster:
            covered = sum(1 for cell in cells if cell in active_hits)
            if covered > 0:
                weight *= 80.0 ** covered
        return weight

    for L in alive_lengths:
        for r in range(n):
            for c in range(n - L + 1):
                cells = [(r, c + i) for i in range(L)]
                if any(blocked(rr, cc) for rr, cc in cells):
                    continue
                w = consider(cells, "H")
                if w is None or w <= 0:
                    continue
                for rr, cc in cells:
                    if (rr, cc) not in active_hits:
                        prob[rr][cc] += w
        for c in range(n):
            for r in range(n - L + 1):
                cells = [(r + i, c) for i in range(L)]
                if any(blocked(rr, cc) for rr, cc in cells):
                    continue
                w = consider(cells, "V")
                if w is None or w <= 0:
                    continue
                for rr, cc in cells:
                    if (rr, cc) not in active_hits:
                        prob[rr][cc] += w
    return prob


def _spread_ev(ps: list[float], mine_p_quadrant: float) -> float:
    poly = [1.0]
    for p in ps:
        new = [0.0] * (len(poly) + 1)
        for i, v in enumerate(poly):
            new[i] += v * (1.0 - p)
            new[i + 1] += v * p
        poly = new
    score_for = {0: -5, 1: 5, 2: 10, 3: 20, 4: 40}
    e_no_mine = sum(poly[k] * score_for.get(k, 40) for k in range(len(poly)))
    p_zero = poly[0] if poly else 1.0
    e_mine = p_zero * (-10.0) + (1.0 - p_zero) * 0.0
    return (1.0 - mine_p_quadrant) * e_no_mine + mine_p_quadrant * e_mine


def _choose_best_spread(
    state: dict,
    knowledge: list[list[str]],
    prob: list[list[float]],
    n: int,
    K: dict[str, str],
    mines_hit: int,
    spread_charges: int,
    consecutive_spreads: int,
    my_score: int,
) -> tuple[int, int] | None:
    if spread_charges <= 0 or consecutive_spreads != 0 or my_score < 15:
        return None

    unknown_cells = sum(1 for r in range(n) for c in range(n) if knowledge[r][c] == K["UNKNOWN"])
    mines_remaining = max(0, 2 - mines_hit)
    mine_p_per_cell = mines_remaining / unknown_cells if unknown_cells else 0.0
    alive_lengths = _alive_lengths(state, knowledge, n, K["SUNK"])
    total_alive_cells = sum(alive_lengths)
    total_prob = sum(prob[r][c] for r in range(n) for c in range(n))
    norm = total_alive_cells / total_prob if total_prob > 0 else 0.0

    best_anchor = None
    best_ev = float("-inf")
    for r in range(n - 1):
        for c in range(n - 1):
            cells = [(r, c), (r, c + 1), (r + 1, c), (r + 1, c + 1)]
            blocked_n = 0
            ps: list[float] = []
            hits_in = 0
            mine_in_quad = 0
            for rr, cc in cells:
                value = knowledge[rr][cc]
                if value in {K["MISS"], K["SUNK"]}:
                    blocked_n += 1
                    ps.append(0.0)
                elif value == K["MINE"]:
                    blocked_n += 1
                    mine_in_quad += 1
                    ps.append(0.0)
                elif value == K["HIT"]:
                    hits_in += 1
                else:
                    p = prob[rr][cc] * norm
                    ps.append(min(p, 1.0))
            if blocked_n >= 2 or len(ps) < 2 or mine_in_quad > 0:
                continue
            mine_p_quad = 1.0 - (1.0 - mine_p_per_cell) ** len(ps)
            ev = _spread_ev(ps, mine_p_quad)
            if hits_in >= 1:
                ev += hits_in * 4.5
            if ev > best_ev:
                best_ev = ev
                best_anchor = (r, c)
    max_p = 0.0
    for r in range(n):
        for c in range(n):
            if knowledge[r][c] == K["UNKNOWN"]:
                max_p = max(max_p, prob[r][c] * norm)
    single_fire_ev = max_p * 5.0 + (1.0 - max_p) * (-2.0)
    threshold = max(single_fire_ev * 1.3, 4.8)
    if best_anchor is not None and best_ev > threshold:
        return best_anchor
    return None


def _best_target(knowledge: list[list[str]], prob: list[list[float]], n: int, K: dict[str, str], rng: random.Random) -> tuple[int, int]:
    best_score = float("-inf")
    best_cells: list[tuple[int, int]] = []
    for r in range(n):
        for c in range(n):
            if knowledge[r][c] == K["UNKNOWN"] or knowledge[r][c] == K["DISCLOSED"]:
                score = prob[r][c]
                if score > best_score:
                    best_score = score
                    best_cells = [(r, c)]
                elif score == best_score:
                    best_cells.append((r, c))
    if best_cells:
        return rng.choice(best_cells)
    for r in range(n):
        for c in range(n):
            if knowledge[r][c] == K["UNKNOWN"]:
                best_cells.append((r, c))
    return rng.choice(best_cells) if best_cells else (0, 0)


def move(state: dict, observation: dict) -> tuple:
    rng = state["rng"]
    n = observation["board_size"]
    knowledge = observation["my_attack_knowledge"]
    K = observation["constants"]

    prob = _probability_map(state, knowledge, n, K)
    disclosed = [
        (r, c)
        for r in range(n)
        for c in range(n)
        if knowledge[r][c] == K["DISCLOSED"]
    ]
    if disclosed:
        best_cell = max(disclosed, key=lambda rc: prob[rc[0]][rc[1]])
        return ("fire", best_cell)

    spread_anchor = _choose_best_spread(
        state,
        knowledge,
        prob,
        n,
        K,
        observation["mines_hit"],
        observation["my_spread_charges"],
        observation["my_consecutive_spreads"],
        observation["my_score"],
    )
    if spread_anchor is not None:
        return ("spread", spread_anchor)

    target = _best_target(knowledge, prob, n, K, rng)
    return ("fire", target)
