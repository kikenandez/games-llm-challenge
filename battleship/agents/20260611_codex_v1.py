from __future__ import annotations

import random
from collections import deque


def new_game(config: dict) -> dict:
    return {
        "rng": random.Random(config["seed"]),
        "seed": config["seed"],
        "fleet": list(config["fleet"]),
        "lengths": {name: length for name, length in config["fleet"]},
    }


def setup_fleet(state, board_size: int, fleet: list, mine_count: int) -> dict | None:
    return {
        "ships": {
            "Carrier": {"start": (1, 1), "horizontal": False},
            "Battleship": {"start": (1, 8), "horizontal": False},
            "Cruiser": {"start": (8, 1), "horizontal": True},
            "Destroyer": {"start": (8, 7), "horizontal": True},
            "Submarine": {"start": (5, 4), "horizontal": True},
        },
        "mines": [(3, 3), (6, 6)],
    }


def _cells_of_status(knowledge, status):
    n = len(knowledge)
    return [(r, c) for r in range(n) for c in range(n) if knowledge[r][c] == status]


def _components(cells):
    remaining = set(cells)
    comps = []
    while remaining:
        start = remaining.pop()
        q = deque([start])
        comp = [start]
        while q:
            r, c = q.popleft()
            for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                nb = (r + dr, c + dc)
                if nb in remaining:
                    remaining.remove(nb)
                    q.append(nb)
                    comp.append(nb)
        comps.append(comp)
    return comps


def _remaining_lengths(state, knowledge, K):
    lengths = sorted([length for _, length in state["fleet"]], reverse=True)
    sunk = _components(_cells_of_status(knowledge, K["SUNK"]))
    for comp in sorted(sunk, key=len, reverse=True):
        if len(comp) in lengths:
            lengths.remove(len(comp))
    return lengths or [2]


def _unknownish(value, K):
    return value in (K["UNKNOWN"], K.get("DISCLOSED", "disclosed"), K.get("SUB_REVEAL", "sub_reveal"))


def _valid_placements(knowledge, K, length):
    n = len(knowledge)
    blockers = {K["MISS"], K["MINE"], K["SUNK"]}
    placements = []
    for horizontal in (True, False):
        max_r = n if horizontal else n - length + 1
        max_c = n - length + 1 if horizontal else n
        for r in range(max_r):
            for c in range(max_c):
                cells = [(r, c + i) if horizontal else (r + i, c) for i in range(length)]
                if any(knowledge[rr][cc] in blockers for rr, cc in cells):
                    continue
                placements.append(cells)
    return placements


def _probability_map(state, observation):
    knowledge = observation["my_attack_knowledge"]
    K = observation["constants"]
    n = observation["board_size"]
    hits = set(_cells_of_status(knowledge, K["HIT"]))
    disclosed = set(_cells_of_status(knowledge, K["DISCLOSED"]))
    score = [[0.0 for _ in range(n)] for _ in range(n)]
    lengths = _remaining_lengths(state, knowledge, K)

    for length in lengths:
        for cells in _valid_placements(knowledge, K, length):
            s = set(cells)
            hit_overlap = len(s & hits)
            if hits and hit_overlap == 0:
                weight = 0.12
            else:
                weight = 1.0 + 8.0 * hit_overlap
            if disclosed:
                weight += 4.0 * len(s & disclosed)
            for r, c in cells:
                if _unknownish(knowledge[r][c], K):
                    score[r][c] += weight

    for r, c in hits:
        same_row = [(rr, cc) for rr, cc in hits if rr == r]
        same_col = [(rr, cc) for rr, cc in hits if cc == c]
        dirs = []
        if len(same_row) >= 2:
            dirs = [(0, -1), (0, 1)]
        elif len(same_col) >= 2:
            dirs = [(-1, 0), (1, 0)]
        else:
            dirs = [(-1, 0), (1, 0), (0, -1), (0, 1)]
        for dr, dc in dirs:
            nr, nc = r + dr, c + dc
            if 0 <= nr < n and 0 <= nc < n and _unknownish(knowledge[nr][nc], K):
                score[nr][nc] += 35.0

    for r, c in disclosed:
        score[r][c] += 25.0

    return score


def _best_fire(state, observation):
    knowledge = observation["my_attack_knowledge"]
    K = observation["constants"]
    n = observation["board_size"]
    reveal = observation.get("opp_sub_reveal_cells") or []
    if reveal:
        legal = [(r, c) for r, c in reveal if _unknownish(knowledge[r][c], K)]
        if legal:
            centerish = sorted(legal, key=lambda x: abs(x[0] - sum(r for r, _ in legal) / len(legal)) + abs(x[1] - sum(c for _, c in legal) / len(legal)))
            return centerish[0]

    score = _probability_map(state, observation)
    candidates = [
        (score[r][c] + (0.03 * state["rng"].random()), r, c)
        for r in range(n)
        for c in range(n)
        if _unknownish(knowledge[r][c], K)
    ]
    if candidates:
        _, r, c = max(candidates)
        return (r, c)
    return (0, 0)


def _spread_target(state, observation):
    if observation.get("my_spread_charges", 0) <= 0:
        return None
    if observation.get("my_consecutive_spreads", 0) > 0:
        return None
    knowledge = observation["my_attack_knowledge"]
    K = observation["constants"]
    n = observation["board_size"]
    score = _probability_map(state, observation)
    best = None
    for r in range(n - 1):
        for c in range(n - 1):
            cells = [(r, c), (r + 1, c), (r, c + 1), (r + 1, c + 1)]
            vals = [knowledge[rr][cc] for rr, cc in cells]
            if any(v in (K["MISS"], K["MINE"], K["SUNK"]) for v in vals):
                continue
            fresh = sum(1 for rr, cc in cells if _unknownish(knowledge[rr][cc], K))
            known_hits = sum(1 for rr, cc in cells if knowledge[rr][cc] == K["HIT"])
            disclosed = sum(1 for rr, cc in cells if knowledge[rr][cc] == K["DISCLOSED"])
            value = sum(score[rr][cc] for rr, cc in cells) + 30 * known_hits + 20 * disclosed
            if fresh < 3:
                value -= 25
            if best is None or value > best[0]:
                best = (value, r, c, known_hits, disclosed)
    if best and (best[0] > 115 or best[3] >= 2 or best[4] >= 3):
        return (best[1], best[2])
    return None


def _relocate_target(observation):
    n = observation["board_size"]
    ships = observation["my_board"].ships
    occupied = set()
    mines = set(observation["my_board"].mines_alive)
    sub_cells = set()
    for name, ship in ships.items():
        cells = set(ship["cells"])
        if ship.get("is_submarine"):
            sub_cells = cells
        else:
            occupied |= cells
    forbidden = occupied | mines
    enemy_shots = {
        (r, c)
        for r in range(n)
        for c in range(n)
        if any((r, c) in set(ship.get("hit_cells", [])) for ship in ships.values())
    }
    for r in range(2, n - 2):
        for c in range(2, n - 3):
            cells = {(r, c), (r, c + 1), (r, c + 2)}
            if cells != sub_cells and not (cells & forbidden) and not (cells & enemy_shots):
                return (r, c, True)
    return None


def move(state: dict, observation: dict) -> tuple:
    if observation.get("can_relocate_submarine") and observation.get("my_sub_disclosed_to_opponent"):
        target = _relocate_target(observation)
        if target:
            r, c, horizontal = target
            return ("relocate", (r, c), horizontal)

    spread = _spread_target(state, observation)
    if spread:
        return ("spread", spread)

    return ("fire", _best_fire(state, observation))
