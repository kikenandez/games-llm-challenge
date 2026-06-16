from __future__ import annotations

import random
from collections import deque


def new_game(config: dict) -> dict:
    return {
        "rng": random.Random(config["seed"]),
        "board_size": config["board_size"],
        "fleet": list(config["fleet"]),
        "last_action": None,
        "prev_sunk_cells": set(),
        "sunk_lengths": [],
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
    k = observation["constants"]
    board = observation["my_attack_knowledge"]
    _track_sunk_lengths(state, board, k, n)

    spread = _choose_spread(observation, board, k, n)
    if spread is not None:
        state["last_action"] = ("spread", spread)
        return ("spread", spread)

    target = _choose_target(state, observation, board, k, n, rng)
    state["last_action"] = ("fire", target)
    return ("fire", target)


def _choose_spread(observation, board, k, n):
    if observation.get("my_spread_charges", 0) <= 0:
        return None
    if observation.get("my_consecutive_spreads", 0) > 0:
        return None
    if any(board[r][c] == k["HIT"] for r in range(n) for c in range(n)):
        return None

    disclosed = {(r, c) for r in range(n) for c in range(n) if board[r][c] == k["DISCLOSED"]}
    if len(disclosed) == 4:
        rows = {r for r, _c in disclosed}
        cols = {c for _r, c in disclosed}
        if len(rows) == 2 and len(cols) == 2:
            top, left = min(rows), min(cols)
            if disclosed == {(top + dr, left + dc) for dr in (0, 1) for dc in (0, 1)}:
                return (top, left)

    return None


def _choose_target(state, observation, board, k, n, rng):
    attackable = _attackable_states(k)

    reveal = _best_sub_reveal_target(board, k, n)
    if reveal is not None:
        return reveal

    disclosed = [(r, c) for r in range(n) for c in range(n) if board[r][c] == k["DISCLOSED"]]
    hit_cells = [(r, c) for r in range(n) for c in range(n) if board[r][c] == k["HIT"]]

    if hit_cells:
        chase = _best_chase_target(state, observation, board, k, n)
        if chase is not None:
            return chase

    if disclosed:
        scores = _probability_scores(state, observation, board, k, n)
        return max(disclosed, key=lambda cell: (scores.get(cell, 0), _center_bias(cell, n), -cell[0], -cell[1]))

    scores = _probability_scores(state, observation, board, k, n)
    candidates = [(r, c) for r in range(n) for c in range(n) if board[r][c] in attackable]
    if candidates:
        best_score = max(scores.get(cell, 0) for cell in candidates)
        best = [cell for cell in candidates if scores.get(cell, 0) == best_score]
        if best_score > 0:
            return max(best, key=lambda cell: (_center_bias(cell, n), -(cell[0] + cell[1]) % 2, -cell[0], -cell[1]))

    parity = [(r, c) for r in range(n) for c in range(n) if board[r][c] in attackable and (r + c) % 2 == 0]
    if parity:
        return max(parity, key=lambda cell: (_center_bias(cell, n), rng.random()))

    unknown = [(r, c) for r in range(n) for c in range(n) if board[r][c] in attackable]
    if unknown:
        return rng.choice(unknown)
    return (0, 0)


def _attackable_states(k):
    states = {k["UNKNOWN"], k["DISCLOSED"]}
    if "SUB_REVEAL" in k:
        states.add(k["SUB_REVEAL"])
    return states


def _blocked_states(k):
    return {k["MISS"], k["MINE"], k["SUNK"]}


def _center_bias(cell, n):
    r, c = cell
    return -abs(r - (n - 1) / 2) - abs(c - (n - 1) / 2)


def _track_sunk_lengths(state, board, k, n):
    cur = {(r, c) for r in range(n) for c in range(n) if board[r][c] == k["SUNK"]}
    prev = state.setdefault("prev_sunk_cells", set())
    new = cur - prev
    if new:
        state.setdefault("sunk_lengths", []).append(len(new))
    state["prev_sunk_cells"] = cur


def _fleet_lengths_remaining(state, observation, board, k, n):
    lengths = [length for _name, length in observation.get("fleet_spec", [])]
    tracked = state.get("sunk_lengths") or []
    if tracked:
        for size in tracked:
            if size in lengths:
                lengths.remove(size)
    else:
        sunk_components = _components([(r, c) for r in range(n) for c in range(n) if board[r][c] == k["SUNK"]], n)
        for comp in sorted(sunk_components, key=len, reverse=True):
            size = len(comp)
            if size in lengths:
                lengths.remove(size)
    return lengths or [2, 3, 3, 4, 5]


def _components(cells, n):
    cell_set = set(cells)
    comps = []
    while cell_set:
        start = cell_set.pop()
        comp = [start]
        q = deque([start])
        while q:
            r, c = q.popleft()
            for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                nb = (r + dr, c + dc)
                if nb in cell_set:
                    cell_set.remove(nb)
                    comp.append(nb)
                    q.append(nb)
        comps.append(comp)
    return comps


def _valid_ship_line(cells, board, k):
    blocked = _blocked_states(k)
    return all(board[r][c] not in blocked for r, c in cells)


def _all_placements(length, board, k, n):
    placements = []
    for r in range(n):
        for c in range(n - length + 1):
            cells = tuple((r, c + i) for i in range(length))
            if _valid_ship_line(cells, board, k):
                placements.append(cells)
    for r in range(n - length + 1):
        for c in range(n):
            cells = tuple((r + i, c) for i in range(length))
            if _valid_ship_line(cells, board, k):
                placements.append(cells)
    return placements


def _cluster_orientation(cells):
    if len(cells) <= 1:
        return None
    rows = {r for r, _c in cells}
    cols = {c for _r, c in cells}
    if len(rows) == 1 and len(cols) > 1:
        return "H"
    if len(cols) == 1 and len(rows) > 1:
        return "V"
    return None


def _probability_scores(state, observation, board, k, n):
    attackable = _attackable_states(k)
    scores = {}
    hit_cells = {(r, c) for r in range(n) for c in range(n) if board[r][c] == k["HIT"]}
    clusters = _components(list(hit_cells), n)
    cluster_info = [(set(cluster), _cluster_orientation(cluster)) for cluster in clusters]
    lengths = _fleet_lengths_remaining(state, observation, board, k, n)

    def placement_weight(cells, orientation):
        cell_set = set(cells)
        for cluster, locked in cluster_info:
            if cluster.issubset(cell_set) and locked is not None and locked != orientation:
                return 0
        weight = 1
        covered_cluster = False
        for cluster, locked in cluster_info:
            if cluster and cluster.issubset(cell_set):
                covered_cluster = True
                weight *= 600
                if locked is not None and locked == orientation:
                    weight *= 20
        if not covered_cluster:
            covered_hits = sum(1 for cell in cells if cell in hit_cells)
            if covered_hits:
                weight *= 80 ** covered_hits
        return weight

    for length in lengths:
        for r in range(n):
            for c in range(n - length + 1):
                placement = tuple((r, c + i) for i in range(length))
                if not _valid_ship_line(placement, board, k):
                    continue
                weight = placement_weight(placement, "H")
                if not weight:
                    continue
                for cell in placement:
                    if board[cell[0]][cell[1]] in attackable:
                        scores[cell] = scores.get(cell, 0) + weight
        for r in range(n - length + 1):
            for c in range(n):
                placement = tuple((r + i, c) for i in range(length))
                if not _valid_ship_line(placement, board, k):
                    continue
                weight = placement_weight(placement, "V")
                if not weight:
                    continue
                for cell in placement:
                    if board[cell[0]][cell[1]] in attackable:
                        scores[cell] = scores.get(cell, 0) + weight
    return scores


def _old_probability_scores(state, observation, board, k, n):
    attackable = _attackable_states(k)
    scores = {}
    hit_cells = {(r, c) for r in range(n) for c in range(n) if board[r][c] == k["HIT"]}
    lengths = _fleet_lengths_remaining(state, observation, board, k, n)
    for length in lengths:
        for placement in _all_placements(length, board, k, n):
            pset = set(placement)
            if hit_cells and not pset.intersection(hit_cells):
                continue
            weight = 2 + 4 * len(pset.intersection(hit_cells))
            for cell in placement:
                if board[cell[0]][cell[1]] in attackable:
                    scores[cell] = scores.get(cell, 0) + weight
    return scores


def _best_chase_target(state, observation, board, k, n):
    attackable = _attackable_states(k)
    lengths = _fleet_lengths_remaining(state, observation, board, k, n)
    hit_cells = [(r, c) for r in range(n) for c in range(n) if board[r][c] == k["HIT"]]
    clusters = _components(hit_cells, n)
    scores = {}

    for cluster in clusters:
        cset = set(cluster)
        for length in lengths:
            for placement in _all_placements(length, board, k, n):
                pset = set(placement)
                if not cset.issubset(pset):
                    continue
                if any(board[r][c] == k["HIT"] and (r, c) not in cset for r, c in placement):
                    continue
                for cell in placement:
                    if board[cell[0]][cell[1]] in attackable:
                        scores[cell] = scores.get(cell, 0) + 10 + 5 * len(cset)

        if len(cluster) >= 2:
            rows = {r for r, _c in cluster}
            cols = {c for _r, c in cluster}
            if len(rows) == 1:
                r = next(iter(rows))
                for c in (min(cols) - 1, max(cols) + 1):
                    if 0 <= c < n and board[r][c] in attackable:
                        scores[(r, c)] = scores.get((r, c), 0) + 50
            if len(cols) == 1:
                c = next(iter(cols))
                for r in (min(rows) - 1, max(rows) + 1):
                    if 0 <= r < n and board[r][c] in attackable:
                        scores[(r, c)] = scores.get((r, c), 0) + 50
        else:
            r, c = cluster[0]
            for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                nr, nc = r + dr, c + dc
                if 0 <= nr < n and 0 <= nc < n and board[nr][nc] in attackable:
                    scores[(nr, nc)] = scores.get((nr, nc), 0) + 20

    if not scores:
        return None
    return max(scores, key=lambda cell: (scores[cell], _center_bias(cell, n), -cell[0], -cell[1]))


def _best_sub_reveal_target(board, k, n):
    sub_state = k.get("SUB_REVEAL")
    if not sub_state:
        return None
    cells = [(r, c) for r in range(n) for c in range(n) if board[r][c] == sub_state]
    if not cells:
        return None
    return max(cells, key=lambda cell: (_center_bias(cell, n), -cell[0], -cell[1]))
