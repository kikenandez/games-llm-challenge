from __future__ import annotations

import random
from typing import Any


def new_game(config: dict) -> dict:
    return {
        "rng": random.Random(config["seed"]),
        "board_size": config["board_size"],
        "fleet": list(config["fleet"]),
        "mine_count": config["mine_count"],
        "ship_lengths": {name: length for name, length in config["fleet"]},
    }


def _cells(board_size: int) -> list[tuple[int, int]]:
    return [(r, c) for r in range(board_size) for c in range(board_size)]


def _in_bounds(r: int, c: int, n: int) -> bool:
    return 0 <= r < n and 0 <= c < n


def _neighbors(r: int, c: int, n: int) -> list[tuple[int, int]]:
    return [(nr, nc) for nr, nc in ((r - 1, c), (r + 1, c), (r, c - 1), (r, c + 1)) if 0 <= nr < n and 0 <= nc < n]


def _chase_targets(knowledge: list[list[str]], n: int, hit_symbol: str, unknown_symbol: str) -> list[tuple[int, int]]:
    targets: list[tuple[int, int]] = []
    visited = [[False] * n for _ in range(n)]
    for r in range(n):
        for c in range(n):
            if knowledge[r][c] != hit_symbol or visited[r][c]:
                continue
            cluster = [(r, c)]
            stack = [(r, c)]
            visited[r][c] = True
            while stack:
                cr, cc = stack.pop()
                for nr, nc in _neighbors(cr, cc, n):
                    if not visited[nr][nc] and knowledge[nr][nc] == hit_symbol:
                        visited[nr][nc] = True
                        cluster.append((nr, nc))
                        stack.append((nr, nc))
            if len(cluster) > 1:
                rows = {x for x, _ in cluster}
                cols = {y for _, y in cluster}
                if len(rows) == 1:
                    r0 = next(iter(rows))
                    for c0 in (min(c for _, c in cluster) - 1, max(c for _, c in cluster) + 1):
                        if 0 <= c0 < n and knowledge[r0][c0] == unknown_symbol:
                            targets.append((r0, c0))
                elif len(cols) == 1:
                    c0 = next(iter(cols))
                    for r0 in (min(r for r, _ in cluster) - 1, max(r for r, _ in cluster) + 1):
                        if 0 <= r0 < n and knowledge[r0][c0] == unknown_symbol:
                            targets.append((r0, c0))
            else:
                r0, c0 = cluster[0]
                for nr, nc in _neighbors(r0, c0, n):
                    if knowledge[nr][nc] == unknown_symbol:
                        targets.append((nr, nc))
    return targets


def _build_heat_map(state: dict, knowledge: list[list[str]], unknown_symbol: str, n: int) -> list[list[int]]:
    lengths = [length for name, length in state["fleet"] if length > 1]
    heat = [[0] * n for _ in range(n)]
    for length in lengths:
        for r in range(n):
            for c in range(n - length + 1):
                coords = [(r, c + i) for i in range(length)]
                if all(knowledge[x][y] in {unknown_symbol, "disclosed"} for x, y in coords):
                    for x, y in coords:
                        if knowledge[x][y] == unknown_symbol:
                            heat[x][y] += 1
            for c in range(n):
                if r + length > n:
                    continue
                coords = [(r + i, c) for i in range(length)]
                if all(knowledge[x][y] in {unknown_symbol, "disclosed"} for x, y in coords):
                    for x, y in coords:
                        if knowledge[x][y] == unknown_symbol:
                            heat[x][y] += 1
    return heat


def move(state: dict, observation: dict) -> tuple:
    rng = state["rng"]
    n = observation["board_size"]
    knowledge = observation["my_attack_knowledge"]
    K = observation["constants"]

    # 1) Follow disclosed sectors immediately.
    disclosed = [
        (r, c)
        for r in range(n)
        for c in range(n)
        if knowledge[r][c] == K["DISCLOSED"]
    ]
    if disclosed:
        return ("fire", rng.choice(disclosed))

    # 2) Target active ship clusters.
    chase = _chase_targets(knowledge, n, K["HIT"], K["UNKNOWN"])
    if chase:
        return ("fire", rng.choice(chase))

    # 3) Build a heat map over remaining ship placements.
    heat = _build_heat_map(state, knowledge, K["UNKNOWN"], n)
    best = []
    best_score = -1
    for r in range(n):
        for c in range(n):
            if knowledge[r][c] == K["UNKNOWN"]:
                score = heat[r][c]
                if score > best_score:
                    best_score = score
                    best = [(r, c)]
                elif score == best_score:
                    best.append((r, c))
    if best and best_score > 0:
        return ("fire", rng.choice(best))

    # 4) Fallback: parity hunt with unknown cells.
    parity = [
        (r, c)
        for r in range(n)
        for c in range(n)
        if knowledge[r][c] == K["UNKNOWN"] and (r + c) % 2 == 0
    ]
    if parity:
        return ("fire", rng.choice(parity))

    unknown = [
        (r, c)
        for r in range(n)
        for c in range(n)
        if knowledge[r][c] == K["UNKNOWN"]
    ]
    if unknown:
        return ("fire", rng.choice(unknown))

    return ("fire", (0, 0))
