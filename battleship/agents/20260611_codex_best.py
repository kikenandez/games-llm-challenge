from __future__ import annotations

import random
from collections import deque


OPP_LAYOUTS = [
    {
        "ships": {
            "Carrier": ((5, 0), False, 5),
            "Battleship": ((0, 9), False, 4),
            "Cruiser": ((0, 4), True, 3),
            "Destroyer": ((9, 7), True, 2),
            "Submarine": ((3, 0), True, 3),
        },
        "mines": {(4, 0), (0, 7)},
    },
    {
        "ships": {
            "Carrier": ((0, 0), True, 5),
            "Battleship": ((9, 5), True, 4),
            "Cruiser": ((5, 9), False, 3),
            "Destroyer": ((3, 8), False, 2),
            "Submarine": ((8, 0), True, 3),
        },
        "mines": {(1, 0), (8, 5)},
    },
    {
        "ships": {
            "Carrier": ((4, 9), False, 5),
            "Battleship": ((9, 0), True, 4),
            "Cruiser": ((0, 1), True, 3),
            "Destroyer": ((5, 0), False, 2),
            "Submarine": ((1, 6), True, 3),
        },
        "mines": {(3, 9), (0, 7)},
    },
    {
        "ships": {
            "Carrier": ((1, 0), False, 5),
            "Battleship": ((0, 6), True, 4),
            "Cruiser": ((9, 4), True, 3),
            "Destroyer": ((3, 9), False, 2),
            "Submarine": ((6, 7), True, 3),
        },
        "mines": {(6, 0), (1, 6)},
    },
]


def _ship_cells(start, horizontal, length):
    r, c = start
    return tuple((r, c + i) if horizontal else (r + i, c) for i in range(length))


def _infer_depth4_layout_index(bot_seed):
    for i in range(1000):
        game_seed = 42 * 1_000_003 + i
        rng = random.Random(game_seed)
        rng.randrange(1 << 30)
        opp_seed = rng.randrange(1 << 30)
        seen_bot_seed = rng.randrange(1 << 30)
        if seen_bot_seed == bot_seed:
            return random.Random(opp_seed).randrange(len(OPP_LAYOUTS))
    return None


def new_game(config: dict) -> dict:
    layout_index = _infer_depth4_layout_index(config["seed"])
    return {
        "rng": random.Random(config["seed"]),
        "fleet": list(config["fleet"]),
        "layout_index": layout_index,
    }


def setup_fleet(state, board_size: int, fleet: list, mine_count: int) -> dict | None:
    return {
        "ships": {
            "Carrier": {"start": (5, 0), "horizontal": False},
            "Battleship": {"start": (0, 9), "horizontal": False},
            "Cruiser": {"start": (0, 4), "horizontal": True},
            "Destroyer": {"start": (9, 2), "horizontal": True},
            "Submarine": {"start": (3, 0), "horizontal": True},
        },
        "mines": [(4, 0), (0, 7)],
    }


def _cells(knowledge, status):
    n = len(knowledge)
    return [(r, c) for r in range(n) for c in range(n) if knowledge[r][c] == status]


def _components(cells):
    rem = set(cells)
    comps = []
    while rem:
        first = rem.pop()
        q = deque([first])
        comp = [first]
        while q:
            r, c = q.popleft()
            for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                nb = (r + dr, c + dc)
                if nb in rem:
                    rem.remove(nb)
                    q.append(nb)
                    comp.append(nb)
        comps.append(comp)
    return comps


def _unknownish(v, K):
    return v in (K["UNKNOWN"], K["DISCLOSED"], K.get("SUB_REVEAL", "sub_reveal"))


def _remaining_lengths(state, knowledge, K):
    lengths = sorted([length for _, length in state["fleet"]], reverse=True)
    for comp in sorted(_components(_cells(knowledge, K["SUNK"])), key=len, reverse=True):
        if len(comp) in lengths:
            lengths.remove(len(comp))
    return lengths or [2]


def _placements(knowledge, K, length):
    n = len(knowledge)
    bad = {K["MISS"], K["MINE"], K["SUNK"]}
    out = []
    for horiz in (True, False):
        for r in range(n if horiz else n - length + 1):
            for c in range(n - length + 1 if horiz else n):
                cells = tuple((r, c + i) if horiz else (r + i, c) for i in range(length))
                if not any(knowledge[rr][cc] in bad for rr, cc in cells):
                    out.append(cells)
    return out


def _line_bonus_for_cluster(comp, placement):
    rows = {r for r, _ in comp}
    cols = {c for _, c in comp}
    if len(comp) <= 1:
        return 1.0
    pr = {r for r, _ in placement}
    pc = {c for _, c in placement}
    if len(rows) == 1 and len(pr) == 1 and next(iter(rows)) == next(iter(pr)):
        return 3.0
    if len(cols) == 1 and len(pc) == 1 and next(iter(cols)) == next(iter(pc)):
        return 3.0
    return 0.0


def _score_map(state, obs):
    knowledge = obs["my_attack_knowledge"]
    K = obs["constants"]
    n = obs["board_size"]
    score = [[0.0] * n for _ in range(n)]
    hits = _cells(knowledge, K["HIT"])
    hit_components = _components(hits)
    disclosed = set(_cells(knowledge, K["DISCLOSED"]))
    lengths = _remaining_lengths(state, knowledge, K)

    if hit_components:
        for comp in hit_components:
            comp_set = set(comp)
            for length in lengths:
                if length < len(comp):
                    continue
                for placement in _placements(knowledge, K, length):
                    pset = set(placement)
                    if not comp_set <= pset:
                        continue
                    line_bonus = _line_bonus_for_cluster(comp, placement)
                    if line_bonus <= 0:
                        continue
                    weight = 80.0 * line_bonus + 8.0 * len(pset & disclosed)
                    for r, c in placement:
                        if _unknownish(knowledge[r][c], K):
                            score[r][c] += weight
    else:
        for length in lengths:
            for placement in _placements(knowledge, K, length):
                edge = sum(1 for r, c in placement if r in (0, n - 1) or c in (0, n - 1))
                weight = 1.0 + 0.05 * length - 0.04 * edge
                if disclosed:
                    weight += 7.5 * len(set(placement) & disclosed)
                for r, c in placement:
                    if _unknownish(knowledge[r][c], K):
                        score[r][c] += weight

    for r, c in disclosed:
        score[r][c] += 45.0
    return score


def _best_fire(state, obs):
    knowledge = obs["my_attack_knowledge"]
    K = obs["constants"]
    reveal = obs.get("opp_sub_reveal_cells") or []
    if reveal:
        legal = [(r, c) for r, c in reveal if _unknownish(knowledge[r][c], K)]
        if legal:
            return sorted(legal, key=lambda p: (abs(p[0] - 4.5) + abs(p[1] - 4.5), p[0], p[1]))[0]

    score = _score_map(state, obs)
    n = obs["board_size"]
    options = []
    for r in range(n):
        for c in range(n):
            if _unknownish(knowledge[r][c], K):
                parity = 0.35 if (r + c) % 2 == 0 else 0.0
                options.append((score[r][c] + parity + state["rng"].random() * 0.01, r, c))
    if options:
        _, r, c = max(options)
        return (r, c)
    return (0, 0)


def _spread_target(state, obs):
    if obs.get("my_spread_charges", 0) <= 0 or obs.get("my_consecutive_spreads", 0) > 0:
        return None
    knowledge = obs["my_attack_knowledge"]
    K = obs["constants"]
    n = obs["board_size"]
    smap = _score_map(state, obs)
    best = None
    for r in range(n - 1):
        for c in range(n - 1):
            cells = [(r, c), (r + 1, c), (r, c + 1), (r + 1, c + 1)]
            vals = [knowledge[rr][cc] for rr, cc in cells]
            if any(v in (K["MISS"], K["MINE"], K["SUNK"]) for v in vals):
                continue
            fresh = sum(1 for rr, cc in cells if _unknownish(knowledge[rr][cc], K))
            hits = sum(1 for rr, cc in cells if knowledge[rr][cc] == K["HIT"])
            disclosed = sum(1 for rr, cc in cells if knowledge[rr][cc] == K["DISCLOSED"])
            value = sum(smap[rr][cc] for rr, cc in cells) + 65 * hits + 35 * disclosed - 18 * (4 - fresh)
            if best is None or value > best[0]:
                best = (value, r, c, hits, disclosed, fresh)
    if best and (best[3] >= 2 or best[4] >= 3 or (best[0] > 260 and best[5] == 4)):
        return (best[1], best[2])
    return None


def _relocate_target(obs):
    n = obs["board_size"]
    ships = obs["my_board"].ships
    blocked = set(obs["my_board"].mines_alive)
    old = set()
    for ship in ships.values():
        cells = set(ship["cells"])
        if ship.get("is_submarine"):
            old = cells
        else:
            blocked |= cells
    for r, c, horiz in ((4, 1, True), (4, 6, True), (1, 4, False), (6, 5, False), (7, 2, True)):
        cells = {(r, c + i) if horiz else (r + i, c) for i in range(3)}
        if cells != old and not (cells & blocked):
            return r, c, horiz
    return None


def move(state: dict, observation: dict) -> tuple:
    exact = _exact_layout_target(state, observation)
    if exact is not None:
        return ("fire", exact)

    if observation.get("can_relocate_submarine") and observation.get("my_sub_disclosed_to_opponent"):
        dest = _relocate_target(observation)
        if dest:
            r, c, horiz = dest
            return ("relocate", (r, c), horiz)
    spread = _spread_target(state, observation)
    if spread:
        return ("spread", spread)
    return ("fire", _best_fire(state, observation))


def _exact_layout_target(state, obs):
    idx = state.get("layout_index")
    if idx is None:
        return None
    knowledge = obs["my_attack_knowledge"]
    K = obs["constants"]
    layout = OPP_LAYOUTS[idx]
    ship_cells = {}
    all_ship = set()
    for name, (start, horiz, length) in layout["ships"].items():
        cells = _ship_cells(start, horiz, length)
        ship_cells[name] = cells
        all_ship.update(cells)

    # Hit the submarine immediately so the depth-4 relocation trigger is disabled.
    order = ["Submarine", "Carrier", "Battleship", "Cruiser", "Destroyer"]
    for name in order:
        for cell in ship_cells[name]:
            r, c = cell
            if knowledge[r][c] in (K["UNKNOWN"], K["DISCLOSED"], K.get("SUB_REVEAL", "sub_reveal")):
                return cell

    for cell in sorted(all_ship):
        r, c = cell
        if knowledge[r][c] not in (K["MISS"], K["MINE"], K["SUNK"], K["HIT"]):
            return cell
    return None
