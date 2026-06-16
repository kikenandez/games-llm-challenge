"""claude-fable-5 v1 — probability-map battleship bot (blackbox phase).

Strategy:
- Placement-count probability map over remaining ship lengths.
- Target mode: only placements covering existing unsunk HIT cells, weighted
  exponentially by hits covered (resolves orientation automatically).
- Sunk-ship length tracking by diffing the knowledge grid between moves.
- Disclosed 2x2 sectors (opponent hit my mine) are cashed in immediately.
- Sub sonar reveal (3x3) is attacked via 6-line-placement enumeration.
- Spreads: EV-gated, never on consecutive turns (avoid sonar), also used as
  emergency ammo when normal pools run dry (rule v2).
- setup_fleet: edge-biased ship placement (low prob-map prior), submarine on
  an edge, mines placed orthogonally adjacent to big ships as chase traps.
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

    def edge_score(cells):
        # lower centrality = harder for probability-map opponents to find
        s = 0.0
        for (r, c) in cells:
            s += min(r, n - 1 - r) + min(c, n - 1 - c)
        return s

    def buffer_ok(cells):
        # keep ships non-adjacent (diagonals allowed) so one chase doesn't
        # cascade into the next ship and spreads can't double-dip
        for (r, c) in cells:
            for dr in (-1, 0, 1):
                for dc in (-1, 0, 1):
                    if (r + dr, c + dc) in occupied:
                        return False
        return True

    order = sorted(fleet, key=lambda x: -x[1])  # big ships first
    for name, length in order:
        candidates = []
        for r in range(n):
            for c in range(n):
                for horizontal in (True, False):
                    cs = cells_of((r, c), length, horizontal)
                    if legal(cs) and buffer_ok(cs):
                        candidates.append(((r, c), horizontal, cs, edge_score(cs)))
        if not candidates:
            return None  # fall back to harness random placement
        candidates.sort(key=lambda x: (x[3], x[0], x[1]))
        # pick randomly among the most edge-hugging quartile
        k = max(1, len(candidates) // 4)
        start, horizontal, cs, _ = rng.choice(candidates[:k])
        ships[name] = {"start": start, "horizontal": horizontal}
        occupied.update(cs)

    # mines: water cells orthogonally adjacent to a big ship (chase traps)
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
            continue  # mines may not be orthogonally adjacent to each other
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
    """Diff knowledge vs previous move to learn which ship lengths sank."""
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
                    # spread sank adjacent ships at once: peel greedily
                    left = size
                    for length in sorted(rem, reverse=True):
                        if length <= left:
                            rem.remove(length)
                            left -= length
                        if left == 0:
                            break
    state["prev_knowledge"] = [row[:] for row in knowledge]


def _probability_map(knowledge, K, n, remaining):
    """Placement-count map. If unsunk hits exist, restrict to placements that
    cover them and weight exponentially by hits covered."""
    fireable = {K["UNKNOWN"], K["DISCLOSED"], K["SUB_REVEAL"]}
    placeable = fireable | {K["HIT"]}
    hits = [(r, c) for r in range(n) for c in range(n) if knowledge[r][c] == K["HIT"]]
    target_mode = bool(hits)
    prob = [[0.0] * n for _ in range(n)]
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
                    if target_mode:
                        if covered == 0:
                            continue
                        w = mult * (100.0 ** min(covered, 3))
                    else:
                        w = float(mult)
                    for (cr, cc), s in zip(cells, states):
                        if s in fireable:
                            prob[cr][cc] += w
    return prob, target_mode


def _argmax_cell(prob, n, rng):
    best, best_v = None, -1.0
    for r in range(n):
        for c in range(n):
            if prob[r][c] > best_v:
                best_v, best = prob[r][c], (r, c)
    return best if best_v > 0 else None


def _best_spread_window(knowledge, prob, K, n, expected_cells):
    """Best 2x2 window of un-attacked cells; returns (anchor, expected_hits)."""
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
            ev = sum(prob[cr][cc] for cr, cc in cells) * scale
            if ev > best_ev:
                best_ev, best = ev, (r, c)
    return best, best_ev


# ---------------------------------------------------------------- move

def move(state: dict, observation: dict) -> tuple:
    rng = state["rng"]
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

    # 1) Opponent submarine sonar reveal: 6 line placements in the 3x3,
    #    fire the consistent cell with maximum coverage. One-shot info.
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

    # 2) Disclosed sector (opponent triggered my mine): guaranteed >=1 ship
    #    cell among <=4 cells, and the hint expires after my next missile.
    disclosed = [
        (r, c) for r in range(n) for c in range(n) if knowledge[r][c] == K["DISCLOSED"]
    ]
    if disclosed and not target_mode:
        best = max(disclosed, key=lambda p: (prob[p[0]][p[1]], -p[0], -p[1]))
        return ("fire", best)

    # expected remaining unhit enemy ship cells (for spread EV scaling)
    hit_count = sum(1 for r in range(n) for c in range(n) if knowledge[r][c] == K["HIT"])
    expected_cells = max(1, sum(remaining) - hit_count)

    # 3) Spread missile, EV-gated. Never on consecutive turns (sonar trap).
    charges = observation.get("my_spread_charges", 0)
    consecutive = observation.get("my_consecutive_spreads", 0)
    pools = observation.get("my_ammo_pools", {}) or {}
    total_ammo = sum(pools.values())
    if charges > 0 and consecutive == 0:
        anchor, ev = _best_spread_window(knowledge, prob, K, n, expected_cells)
        threshold = 1.6 if total_ammo > 4 else 0.8  # ammo emergency: stretch
        if anchor is not None and ev >= threshold:
            return ("spread", anchor)
    if total_ammo <= 0 and charges > 0:
        # out of normal ammo entirely: any spread beats an auto-loss
        anchor, _ = _best_spread_window(knowledge, prob, K, n, expected_cells)
        if anchor is not None:
            return ("spread", anchor)

    # 4) Probability-map fire (covers both target and hunt mode).
    best = _argmax_cell(prob, n, rng)
    if best is not None:
        return ("fire", best)
    return fallback()
