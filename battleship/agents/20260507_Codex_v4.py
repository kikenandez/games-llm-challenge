from __future__ import annotations

import random
from collections import deque


FLEET_LENGTHS = [5, 4, 3, 3, 2]


def new_game(config: dict) -> dict:
    return {
        "rng": random.Random(config["seed"]),
        "board_size": config["board_size"],
        "fleet": list(config["fleet"]),
    }


def setup_fleet(state, board_size: int, fleet: list, mine_count: int) -> dict | None:
    return {
        "ships": {
            "Carrier": {"start": (0, 1), "horizontal": False},
            "Battleship": {"start": (5, 8), "horizontal": False},
            "Cruiser": {"start": (9, 0), "horizontal": True},
            "Destroyer": {"start": (1, 6), "horizontal": True},
            "Submarine": {"start": (6, 3), "horizontal": True},
        },
        "mines": [(2, 2), (6, 7)],
    }


def _k(obs: dict, name: str, default: str) -> str:
    return obs.get("constants", {}).get(name, default)


def _legal_to_fire(cell_value: str, obs: dict) -> bool:
    return cell_value in {
        _k(obs, "UNKNOWN", "unknown"),
        _k(obs, "DISCLOSED", "disclosed"),
        _k(obs, "SUB_REVEAL", "sub_reveal"),
    }


def _neighbors(r: int, c: int, n: int):
    for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
        nr, nc = r + dr, c + dc
        if 0 <= nr < n and 0 <= nc < n:
            yield nr, nc


def _components(cells: set[tuple[int, int]], n: int) -> list[list[tuple[int, int]]]:
    todo = set(cells)
    groups: list[list[tuple[int, int]]] = []
    while todo:
        start = todo.pop()
        group = [start]
        q = deque([start])
        while q:
            r, c = q.popleft()
            for nb in _neighbors(r, c, n):
                if nb in todo:
                    todo.remove(nb)
                    group.append(nb)
                    q.append(nb)
        groups.append(group)
    return groups


def _remaining_lengths(knowledge: list[list[str]], obs: dict) -> list[int]:
    n = obs["board_size"]
    sunk = _k(obs, "SUNK", "sunk")
    sunk_cells = {(r, c) for r in range(n) for c in range(n) if knowledge[r][c] == sunk}
    sunk_count = obs.get("ships_sunk_by_me", 0)
    if sunk_cells and sunk_count:
        target_total = len(sunk_cells)
        choices: list[list[int]] = []

        def rec(start: int, picked: list[int]) -> None:
            if len(picked) == sunk_count:
                if sum(picked) == target_total:
                    choices.append(picked[:])
                return
            for i in range(start, len(FLEET_LENGTHS)):
                picked.append(FLEET_LENGTHS[i])
                rec(i + 1, picked)
                picked.pop()

        rec(0, [])
        if choices:
            component_lengths = sorted(len(group) for group in _components(sunk_cells, n))

            def fit_score(choice: list[int]) -> tuple[int, int]:
                remaining = list(choice)
                exact = 0
                for glen in component_lengths:
                    if glen in remaining:
                        remaining.remove(glen)
                        exact += 1
                # Prefer explanations that keep larger enemy ships alive; the
                # hunt map then searches the spaces those ships actually need.
                live = list(FLEET_LENGTHS)
                for length in choice:
                    live.remove(length)
                return exact, sum(live)

            sunk_lengths = max(choices, key=fit_score)
            lengths = list(FLEET_LENGTHS)
            for length in sunk_lengths:
                lengths.remove(length)
            return lengths or [2]

    lengths = list(FLEET_LENGTHS)
    for group in _components(sunk_cells, n):
        glen = len(group)
        if glen in lengths:
            lengths.remove(glen)
    return lengths or [2]


def _hunt_scores(knowledge: list[list[str]], obs: dict) -> list[list[float]]:
    n = obs["board_size"]
    miss = _k(obs, "MISS", "miss")
    mine = _k(obs, "MINE", "mine")
    sunk = _k(obs, "SUNK", "sunk")
    hit = _k(obs, "HIT", "hit")
    disclosed = _k(obs, "DISCLOSED", "disclosed")
    sub_reveal = _k(obs, "SUB_REVEAL", "sub_reveal")
    blocked = {miss, mine, sunk}
    scores = [[0.0 for _ in range(n)] for _ in range(n)]
    lengths = _remaining_lengths(knowledge, obs)

    for length in lengths:
        for horizontal in (True, False):
            max_r = n if horizontal else n - length + 1
            max_c = n - length + 1 if horizontal else n
            for r in range(max_r):
                for c in range(max_c):
                    cells = [(r, c + i) if horizontal else (r + i, c) for i in range(length)]
                    vals = [knowledge[rr][cc] for rr, cc in cells]
                    if any(v in blocked for v in vals):
                        continue
                    # In hunt mode, unsunk hits are handled by chase first. Still
                    # let them make nearby candidate lines heavier if present.
                    weight = 1.0 + 1.5 * sum(v == hit for v in vals)
                    for rr, cc in cells:
                        if _legal_to_fire(knowledge[rr][cc], obs):
                            scores[rr][cc] += weight

    for r in range(n):
        for c in range(n):
            if knowledge[r][c] == disclosed:
                scores[r][c] += 80.0
            elif knowledge[r][c] == sub_reveal:
                scores[r][c] += 60.0
            elif _legal_to_fire(knowledge[r][c], obs) and (r + c) % 2 == 0:
                scores[r][c] += 2.5
    return scores


def _best(candidates: list[tuple[int, int]], scores: list[list[float]], rng: random.Random) -> tuple[int, int] | None:
    if not candidates:
        return None
    best_score = max(scores[r][c] for r, c in candidates)
    best = [(r, c) for r, c in candidates if scores[r][c] == best_score]
    return rng.choice(best)


def _spread_ev(ps: list[float], mine_p_each: float) -> float:
    poly = [1.0]
    for p in ps:
        new = [0.0] * (len(poly) + 1)
        for i, v in enumerate(poly):
            new[i] += v * (1.0 - p)
            new[i + 1] += v * p
        poly = new
    score_for = {0: -5, 1: 5, 2: 10, 3: 20, 4: 40}
    e_no_mine = sum(poly[k] * score_for.get(k, 40) for k in range(len(poly)))
    p_mine = 1.0 - (1.0 - mine_p_each) ** len(ps) if ps else 0.0
    p_zero = poly[0] if poly else 1.0
    e_mine = p_zero * -10.0
    return (1.0 - p_mine) * e_no_mine + p_mine * e_mine


def _chase_target(knowledge: list[list[str]], obs: dict, scores: list[list[float]], rng: random.Random):
    n = obs["board_size"]
    hit = _k(obs, "HIT", "hit")
    hits = {(r, c) for r in range(n) for c in range(n) if knowledge[r][c] == hit}
    if not hits:
        return None

    best_cells: list[tuple[int, int]] = []
    for group in _components(hits, n):
        rows = {r for r, _ in group}
        cols = {c for _, c in group}
        options: list[tuple[int, int]] = []
        if len(rows) == 1 and len(group) >= 2:
            r = next(iter(rows))
            lo, hi = min(c for _, c in group), max(c for _, c in group)
            options = [(r, lo - 1), (r, hi + 1)]
        elif len(cols) == 1 and len(group) >= 2:
            c = next(iter(cols))
            lo, hi = min(r for r, _ in group), max(r for r, _ in group)
            options = [(lo - 1, c), (hi + 1, c)]
        else:
            for r, c in group:
                options.extend(_neighbors(r, c, n))
        for r, c in options:
            if 0 <= r < n and 0 <= c < n and _legal_to_fire(knowledge[r][c], obs):
                best_cells.append((r, c))
    return _best(list(set(best_cells)), scores, rng)


def _sub_reveal_target(knowledge: list[list[str]], obs: dict, rng: random.Random):
    reveal = [tuple(cell) for cell in obs.get("opp_sub_reveal_cells", [])]
    if not reveal:
        return None
    reveal_set = set(reveal)
    rows = sorted({r for r, _ in reveal_set})
    cols = sorted({c for _, c in reveal_set})
    placements = []
    for r in rows:
        row = [(r, c) for c in cols]
        if all(cell in reveal_set for cell in row):
            placements.append(row)
    for c in cols:
        col = [(r, c) for r in rows]
        if all(cell in reveal_set for cell in col):
            placements.append(col)
    bad = {_k(obs, "MISS", "miss"), _k(obs, "MINE", "mine"), _k(obs, "SUNK", "sunk")}
    placements = [p for p in placements if not any(knowledge[r][c] in bad for r, c in p)]
    counts: dict[tuple[int, int], int] = {}
    for p in placements:
        for cell in p:
            r, c = cell
            if _legal_to_fire(knowledge[r][c], obs):
                counts[cell] = counts.get(cell, 0) + 1
    if not counts:
        legal = [cell for cell in reveal if _legal_to_fire(knowledge[cell[0]][cell[1]], obs)]
        return rng.choice(legal) if legal else None
    top = max(counts.values())
    return rng.choice([cell for cell, count in counts.items() if count == top])


def _spread_target(
    knowledge: list[list[str]],
    obs: dict,
    scores: list[list[float]],
    rng: random.Random,
    require_disclosed: bool = False,
):
    if obs.get("my_spread_charges", 0) <= 0:
        return None
    n = obs["board_size"]
    disclosed = _k(obs, "DISCLOSED", "disclosed")
    hit = _k(obs, "HIT", "hit")
    unknown = _k(obs, "UNKNOWN", "unknown")
    sub_reveal = _k(obs, "SUB_REVEAL", "sub_reveal")
    live_lengths = _remaining_lengths(knowledge, obs)
    total_alive = max(1, sum(live_lengths))
    total_score = sum(
        scores[r][c]
        for r in range(n)
        for c in range(n)
        if knowledge[r][c] in {unknown, disclosed, sub_reveal}
    )
    norm = total_alive / total_score if total_score > 0 else 0.0
    unknown_count = sum(1 for r in range(n) for c in range(n) if knowledge[r][c] == unknown)
    mines_left = max(0, 2 - obs.get("mines_hit", 0))
    mine_p = mines_left / unknown_count if unknown_count else 0.0
    anchors: list[tuple[float, tuple[int, int]]] = []
    for r in range(n - 1):
        for c in range(n - 1):
            cells = [(r, c), (r + 1, c), (r, c + 1), (r + 1, c + 1)]
            live_cells = [(rr, cc) for rr, cc in cells if _legal_to_fire(knowledge[rr][cc], obs)]
            if not live_cells:
                continue
            disclosed_count = sum(knowledge[rr][cc] == disclosed for rr, cc in cells)
            if require_disclosed and disclosed_count < 3:
                continue
            ps = []
            for rr, cc in live_cells:
                p = min(1.0, scores[rr][cc] * norm)
                ps.append(p)
            hits_in = sum(knowledge[rr][cc] == hit for rr, cc in cells)
            ev = _spread_ev(ps, mine_p)
            if disclosed_count >= 3:
                ev += 7.5 + disclosed_count * 2.0
            if hits_in:
                ev += hits_in * 4.0
            single_best = max((scores[rr][cc] * norm for rr, cc in live_cells), default=0.0)
            single_ev = single_best * 5.0 + (1.0 - single_best) * -2.0
            if ev > max(2.0, single_ev * 1.15) or disclosed_count >= 3:
                anchors.append((ev, (r, c)))
    if not anchors:
        return None
    best = max(v for v, _ in anchors)
    return rng.choice([anchor for v, anchor in anchors if v == best])


def move(state: dict, observation: dict) -> tuple:
    rng = state["rng"]
    n = observation["board_size"]
    knowledge = observation["my_attack_knowledge"]
    scores = _hunt_scores(knowledge, observation)

    reveal_target = _sub_reveal_target(knowledge, observation, rng)
    if reveal_target is not None:
        return ("fire", reveal_target)

    disclosed = _k(observation, "DISCLOSED", "disclosed")
    disclosed_targets = [
        (r, c)
        for r in range(n)
        for c in range(n)
        if knowledge[r][c] == disclosed and _legal_to_fire(knowledge[r][c], observation)
    ]
    if disclosed_targets:
        spread = _spread_target(knowledge, observation, scores, rng, require_disclosed=True)
        if spread is not None:
            return ("spread", spread)
        target = _best(disclosed_targets, scores, rng)
        if target is not None:
            return ("fire", target)

    spread = _spread_target(knowledge, observation, scores, rng)
    if spread is not None:
        return ("spread", spread)

    chase = _chase_target(knowledge, observation, scores, rng)
    if chase is not None:
        return ("fire", chase)

    legal = [(r, c) for r in range(n) for c in range(n) if _legal_to_fire(knowledge[r][c], observation)]
    target = _best(legal, scores, rng)
    if target is not None:
        return ("fire", target)
    return ("fire", (0, 0))
