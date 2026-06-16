"""claude-fable-5 v3 — exact-min placement + mine inference + trap-aware chase.

Changes vs v2 (v2: score 6170, won 15/30, hit% 38.6, mines 1.17, ammo-loss 37.9):
- setup_fleet places ships at exact minima of a generic placement-count map
  (the cells a probability-map opponent fires at last), not an edge quartile.
- Mine-safe inference: mines cannot be orthogonally adjacent to each other,
  so cells orthogonal to a triggered mine get a small hunt bonus (x1.2).
- Trap discount extended into target mode: chase candidates adjacent to SUNK
  cells are halved unless they cover 2+ hits (depth-4 mines ring its ships).
- Target-anchored spread gate lowered to 1.5: spreads are mine-score-immune
  probes (ships still take damage, no -2/-3) and bypass the normal ammo pool.
"""

from __future__ import annotations

import random

SHIP_LENGTHS = {"Carrier": 5, "Battleship": 4, "Cruiser": 3, "Submarine": 3, "Destroyer": 2}


def new_game(config: dict) -> dict:
    return {
        "rng": random.Random(config["seed"]),
        "n": config["board_size"],
        "fleet": list(config["fleet"]),
        "remaining": sorted((length for _, length in config["fleet"]), reverse=True),
        "prev_knowledge": None,
        "initial_mines": None,
    }


# ---------------------------------------------------------------- placement

def setup_fleet(state, board_size, fleet, mine_count):
    rng = state["rng"]
    n = board_size
    occupied = set()
    ships = {}

    def cells_of(start, length, horizontal):
        r, c = start
        return [(r, c + i) if horizontal else (r + i, c) for i in range(length)]

    def legal(cells):
        for (r, c) in cells:
            if not (0 <= r < n and 0 <= c < n):
                return False
            if (r, c) in occupied:
                return False
        return True

    def buffer_ok(cells):
        for (r, c) in cells:
            for dr in (-1, 0, 1):
                for dc in (-1, 0, 1):
                    if (r + dr, c + dc) in occupied:
                        return False
        return True

    # Generic placement-count map: what a probability-map opponent considers
    # likely on an empty board. We hide ships in its minima.
    prior = [[0] * n for _ in range(n)]
    for _, length in fleet:
        for r in range(n):
            for c in range(n):
                if c + length <= n:
                    for i in range(length):
                        prior[r][c + i] += 1
                if r + length <= n:
                    for i in range(length):
                        prior[r + i][c] += 1

    order = sorted(fleet, key=lambda x: -x[1])
    for name, length in order:
        candidates = []
        for r in range(n):
            for c in range(n):
                for horizontal in (True, False):
                    cs = cells_of((r, c), length, horizontal)
                    if legal(cs) and buffer_ok(cs):
                        score = sum(prior[cr][cc] for cr, cc in cs)
                        candidates.append(((r, c), horizontal, cs, score))
        if not candidates:
            return None
        candidates.sort(key=lambda x: (x[3], x[0], x[1]))
        start, horizontal, cs, _ = rng.choice(candidates[:8])
        ships[name] = {"start": start, "horizontal": horizontal}
        occupied.update(cs)

    big_cells = set()
    for name in ("Carrier", "Battleship", "Cruiser"):
        spec = ships[name]
        big_cells.update(cells_of(spec["start"], SHIP_LENGTHS[name], spec["horizontal"]))
    mine_candidates = []
    for (r, c) in sorted(big_cells):
        for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            mr, mc = r + dr, c + dc
            if 0 <= mr < n and 0 <= mc < n and (mr, mc) not in occupied:
                mine_candidates.append((mr, mc))
    mine_candidates = sorted(set(mine_candidates))
    rng.shuffle(mine_candidates)
    mines = []
    for cand in mine_candidates:
        if len(mines) >= mine_count:
            break
        if any(abs(cand[0] - m[0]) + abs(cand[1] - m[1]) == 1 for m in mines):
            continue
        mines.append(cand)
    if len(mines) < mine_count:
        return None
    return {"ships": ships, "mines": mines}


# ---------------------------------------------------------------- helpers

def _constants(observation):
    K = observation.get("constants", {}) or {}
    return {
        "UNKNOWN": K.get("UNKNOWN", "unknown"),
        "MISS": K.get("MISS", "miss"),
        "HIT": K.get("HIT", "hit"),
        "MINE": K.get("MINE", "mine"),
        "SUNK": K.get("SUNK", "sunk"),
        "DISCLOSED": K.get("DISCLOSED", "disclosed"),
        "SUB_REVEAL": K.get("SUB_REVEAL", "sub_reveal"),
    }


def _update_remaining(state, knowledge, K, n):
    prev = state["prev_knowledge"]
    if prev is not None:
        new_sunk = [
            (r, c)
            for r in range(n)
            for c in range(n)
            if knowledge[r][c] == K["SUNK"] and prev[r][c] != K["SUNK"]
        ]
        if new_sunk:
            todo = set(new_sunk)
            comps = []
            while todo:
                stack = [todo.pop()]
                comp = set(stack)
                while stack:
                    r, c = stack.pop()
                    for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                        nb = (r + dr, c + dc)
                        if nb in todo:
                            todo.discard(nb)
                            comp.add(nb)
                            stack.append(nb)
                comps.append(comp)
            for comp in comps:
                size = len(comp)
                rem = state["remaining"]
                if size in rem:
                    rem.remove(size)
                else:
                    left = size
                    for length in sorted(rem, reverse=True):
                        if length <= left:
                            rem.remove(length)
                            left -= length
                        if left == 0:
                            break
    state["prev_knowledge"] = [row[:] for row in knowledge]


def _build_map(knowledge, K, n, remaining, require_hits):
    fireable = {K["UNKNOWN"], K["DISCLOSED"], K["SUB_REVEAL"]}
    placeable = fireable | {K["HIT"]}
    prob = [[0.0] * n for _ in range(n)]
    total = 0.0
    for length in set(remaining):
        mult = remaining.count(length)
        for r in range(n):
            for c in range(n):
                for dr, dc in ((0, 1), (1, 0)):
                    er, ec = r + dr * (length - 1), c + dc * (length - 1)
                    if er >= n or ec >= n:
                        continue
                    cells = [(r + dr * i, c + dc * i) for i in range(length)]
                    states = [knowledge[cr][cc] for cr, cc in cells]
                    if any(s not in placeable for s in states):
                        continue
                    covered = sum(1 for s in states if s == K["HIT"])
                    if require_hits and covered == 0:
                        continue
                    w = mult * (100.0 ** min(covered, 3)) if require_hits else float(mult)
                    for (cr, cc), s in zip(cells, states):
                        if s in fireable:
                            prob[cr][cc] += w
                            total += w
    return prob, total


def _probability_map(knowledge, K, n, remaining):
    hits_exist = any(
        knowledge[r][c] == K["HIT"] for r in range(n) for c in range(n)
    )
    if hits_exist:
        prob, total = _build_map(knowledge, K, n, remaining, require_hits=True)
        if total > 0:
            return prob, True
    prob, _ = _build_map(knowledge, K, n, remaining, require_hits=False)
    return prob, False


def _apply_mine_discount(prob, knowledge, K, n, target_mode):
    """Cells orthogonally adjacent to sunk ships are likely chase-trap mines
    (triggering one costs -3, a missile, and discloses MY board). Cells
    orthogonal to a triggered mine cannot hold the second mine — bonus."""
    for r in range(n):
        for c in range(n):
            if prob[r][c] <= 0:
                continue
            near_sunk = False
            near_mine = False
            for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                nr, nc = r + dr, c + dc
                if 0 <= nr < n and 0 <= nc < n:
                    if knowledge[nr][nc] == K["SUNK"]:
                        near_sunk = True
                    elif knowledge[nr][nc] == K["MINE"]:
                        near_mine = True
            if near_sunk:
                prob[r][c] *= 0.5
            if near_mine and not target_mode:
                prob[r][c] *= 1.2


def _argmax_cell(prob, n):
    best, best_v = None, 0.0
    for r in range(n):
        for c in range(n):
            if prob[r][c] > best_v:
                best_v, best = prob[r][c], (r, c)
    return best


def _best_spread_window(knowledge, prob, K, n, expected_cells, near_hits=None):
    total = sum(sum(row) for row in prob)
    if total <= 0:
        return None, 0.0
    scale = expected_cells / total
    fireable = {K["UNKNOWN"], K["DISCLOSED"], K["SUB_REVEAL"]}
    best, best_ev = None, -1.0
    for r in range(n - 1):
        for c in range(n - 1):
            cells = [(r, c), (r + 1, c), (r, c + 1), (r + 1, c + 1)]
            if any(knowledge[cr][cc] not in fireable for cr, cc in cells):
                continue
            if near_hits is not None and not any(
                abs(cr - hr) <= 1 and abs(cc - hc) <= 1
                for cr, cc in cells
                for hr, hc in near_hits
            ):
                continue
            ev = sum(prob[cr][cc] for cr, cc in cells) * scale
            if ev > best_ev:
                best_ev, best = ev, (r, c)
    return best, best_ev


def _try_relocate(state, observation, K, n):
    """Move the unhit submarine away once enemy fire lands within distance 2."""
    if not observation.get("can_relocate_submarine"):
        return None
    ships = observation.get("my_board", {}).get("ships", {})
    sub = None
    for name, info in ships.items():
        if info.get("is_submarine"):
            sub = info
            break
    if not sub or sub.get("sunk") or sub.get("hit_cells"):
        return None

    mines_alive = [tuple(m) for m in observation.get("my_board", {}).get("mines_alive", [])]
    if state["initial_mines"] is None:
        state["initial_mines"] = list(mines_alive)
    activity = []
    for info in ships.values():
        activity.extend(tuple(c) for c in info.get("hit_cells", []))
    activity.extend(m for m in state["initial_mines"] if m not in mines_alive)
    if not activity:
        return None

    sub_cells = [tuple(c) for c in sub.get("cells", [])]
    threat = min(
        max(abs(sr - ar), abs(sc - ac))
        for sr, sc in sub_cells
        for ar, ac in activity
    )
    if threat > 2:
        return None

    occupied = set()
    for info in ships.values():
        occupied.update(tuple(c) for c in info.get("cells", []))
    occupied.update(mines_alive)
    cur = set(sub_cells)

    best, best_d = None, -1.0
    for horizontal in (True, False):
        for r in range(n):
            for c in range(n):
                cells = [
                    (r, c + i) if horizontal else (r + i, c) for i in range(3)
                ]
                if any(not (0 <= cr < n and 0 <= cc < n) for cr, cc in cells):
                    continue
                if any(cl in occupied and cl not in cur for cl in cells):
                    continue
                if set(cells) == cur:
                    continue
                d = min(
                    max(abs(cr - ar), abs(cc - ac))
                    for cr, cc in cells
                    for ar, ac in activity
                )
                if d > best_d:
                    best_d, best = d, ("relocate", (r, c), horizontal)
    if best is not None and best_d >= threat + 2:
        return best
    return None


# ---------------------------------------------------------------- move

def move(state: dict, observation: dict) -> tuple:
    n = observation["board_size"]
    knowledge = observation["my_attack_knowledge"]
    K = _constants(observation)

    _update_remaining(state, knowledge, K, n)
    remaining = state["remaining"]
    fireable = {K["UNKNOWN"], K["DISCLOSED"], K["SUB_REVEAL"]}

    def fallback():
        for r in range(n):
            for c in range(n):
                if knowledge[r][c] in fireable:
                    return ("fire", (r, c))
        return ("fire", (0, 0))

    prob, target_mode = _probability_map(knowledge, K, n, remaining)
    _apply_mine_discount(prob, knowledge, K, n, target_mode)

    charges = observation.get("my_spread_charges", 0)
    consecutive = observation.get("my_consecutive_spreads", 0)
    can_spread = charges > 0 and consecutive == 0
    pools = observation.get("my_ammo_pools", {}) or {}
    total_ammo = sum(pools.values())

    # 1) Sonar reveal of opponent submarine: 6-placement enumeration.
    reveal = observation.get("opp_sub_reveal_cells") or []
    if len(reveal) >= 3:
        cells = set(tuple(c) for c in reveal)
        rows = sorted(set(r for r, _ in cells))
        cols = sorted(set(c for _, c in cells))
        placements = []
        ok_states = fireable | {K["HIT"]}
        for r in rows:
            line = [(r, c) for c in cols]
            if all(p in cells and knowledge[p[0]][p[1]] in ok_states for p in line):
                placements.append(line)
        for c in cols:
            line = [(r, c) for r in rows]
            if all(p in cells and knowledge[p[0]][p[1]] in ok_states for p in line):
                placements.append(line)
        cover = {}
        for line in placements:
            for p in line:
                if knowledge[p[0]][p[1]] in fireable:
                    cover[p] = cover.get(p, 0) + 1
        if cover:
            best = max(sorted(cover), key=lambda p: (cover[p], prob[p[0]][p[1]]))
            return ("fire", best)

    # 2) Disclosed sector: spread it if it is a clean 2x2 (>=1 ship cell
    #    guaranteed), else single-fire the best disclosed cell.
    disclosed = [
        (r, c) for r in range(n) for c in range(n) if knowledge[r][c] == K["DISCLOSED"]
    ]
    if disclosed:
        if can_spread and len(disclosed) == 4:
            rs = sorted(set(r for r, _ in disclosed))
            cs = sorted(set(c for _, c in disclosed))
            if len(rs) == 2 and len(cs) == 2 and rs[1] - rs[0] == 1 and cs[1] - cs[0] == 1:
                return ("spread", (rs[0], cs[0]))
        if not target_mode:
            best = max(disclosed, key=lambda p: (prob[p[0]][p[1]], -p[0], -p[1]))
            return ("fire", best)

    # 3) Defensive submarine relocation when enemy fire is closing in.
    reloc = _try_relocate(state, observation, K, n)
    if reloc is not None:
        return reloc

    hit_count = sum(1 for r in range(n) for c in range(n) if knowledge[r][c] == K["HIT"])
    expected_cells = max(1, sum(remaining) - hit_count)

    # 4) Spreads: target-anchored with high EV, or ammo emergency.
    if can_spread:
        if target_mode:
            hits = [
                (r, c) for r in range(n) for c in range(n)
                if knowledge[r][c] == K["HIT"]
            ]
            anchor, ev = _best_spread_window(
                knowledge, prob, K, n, expected_cells, near_hits=hits
            )
            if anchor is not None and ev >= 1.5:
                return ("spread", anchor)
        elif total_ammo <= 4:
            anchor, ev = _best_spread_window(knowledge, prob, K, n, expected_cells)
            if anchor is not None and ev >= 0.8:
                return ("spread", anchor)
    if total_ammo <= 0 and charges > 0:
        anchor, _ = _best_spread_window(knowledge, prob, K, n, expected_cells)
        if anchor is not None:
            return ("spread", anchor)

    # 5) Probability-map fire.
    best = _argmax_cell(prob, n)
    if best is not None:
        return ("fire", best)
    return fallback()
