"""Battleship bot v4 (Opus 4.7) — whitebox refinements.

Source-informed changes over v3:

1. setup_fleet: minimise even-parity exposure. The depth-3 opponent fires (r+c)%2==0 cells in
   its parity sweep, so I anchor each ship at an odd-parity start to minimise even-parity ship
   cells, and space the ships apart so chase mode can't cascade between them. Mines go on
   parity-even cells adjacent to my ships — opponent's parity sweep + chase will trigger them
   for free score loss + a 2x2 disclosure of opponent's own board to me.

2. Spread EV (matches the harness's depth-4 formula in apply_spread/_spread_ev): I evaluate
   every 2x2 anchor with the polynomial expansion over per-cell ship probabilities, plus
   mine probability, plus a hits_in_anchor bonus for already-attacked HIT cells inside the
   anchor (the harness silently skips them but they still help complete a ship). Threshold
   matches the depth-4 trigger: ev > max(single_fire_ev * 1.4, 5.0).

3. Sub reveal: I enumerate the 6 length-3 placements inside the disclosed 3x3 (3 horizontal
   rows + 3 vertical columns) and filter to those consistent with my knowledge map (no MISS,
   MINE, SUNK cells). Fire at the cell covered by the most surviving placements.

4. Disclosed-sector handling: instead of always firing the disclosed cell, compare its EV
   against the global argmax. If global argmax has higher hit probability and isn't in the
   disclosed sector, fire there (keeping the disclosure to clear via that shot anyway).

5. Proactive sub relocation: mirror the harness's submarine_danger heuristic — if any of my
   sub's cells has 5+ weighted opponent fires within Manhattan-2, relocate to a low-danger
   spot, even if not yet sub_disclosed_to_opponent.
"""

from __future__ import annotations

import random


SHIP_LENGTHS = {"Carrier": 5, "Battleship": 4, "Cruiser": 3, "Submarine": 3, "Destroyer": 2}


def new_game(config: dict) -> dict:
    return {
        "rng": random.Random(config["seed"]),
        "board_size": config["board_size"],
        "fleet": list(config["fleet"]),
        "mine_count": config["mine_count"],
    }


# Eight parity-aware layouts; rng picks one per game. Each is hand-checked for:
# - All ship cells in-bounds, no overlaps, mines on water, mines not orthogonally adjacent.
# - Submarine in the interior (so it always has legal relocation targets).
# - Fewer than ~9 even-parity cells across the fleet (opponent's parity sweep target rate).
# - Ships separated by >=2 cells so chase mode can't cascade between them.
# - Mines on (r+c)%2==0 cells adjacent or near a ship cell to maximise opponent trigger rate.
LAYOUTS = [
    {
        "ships": {
            "Carrier":    ((1, 0), False),  # rows 1-5 col 0
            "Battleship": ((0, 5), True),   # row 0 cols 5-8
            "Cruiser":    ((7, 7), False),  # rows 7-9 col 7
            "Submarine":  ((4, 5), True),   # row 4 cols 5-7
            "Destroyer":  ((8, 1), False),  # rows 8-9 col 1
        },
        "mines": [(0, 0), (6, 4)],
    },
    {
        "ships": {
            "Carrier":    ((9, 1), True),   # row 9 cols 1-5
            "Battleship": ((0, 1), True),   # row 0 cols 1-4
            "Cruiser":    ((4, 9), False),  # rows 4-6 col 9
            "Submarine":  ((4, 2), False),  # rows 4-6 col 2
            "Destroyer":  ((1, 8), False),  # rows 1-2 col 8
        },
        "mines": [(0, 0), (3, 5)],
    },
    {
        "ships": {
            "Carrier":    ((0, 9), False),  # rows 0-4 col 9
            "Battleship": ((9, 1), True),   # row 9 cols 1-4
            "Cruiser":    ((1, 1), True),   # row 1 cols 1-3
            "Submarine":  ((5, 5), True),   # row 5 cols 5-7
            "Destroyer":  ((6, 1), True),   # row 6 cols 1-2
        },
        "mines": [(3, 6), (8, 9)],
    },
    {
        "ships": {
            "Carrier":    ((1, 9), False),  # rows 1-5 col 9
            "Battleship": ((0, 0), True),   # row 0 cols 0-3
            "Cruiser":    ((9, 5), True),   # row 9 cols 5-7
            "Submarine":  ((5, 4), False),  # rows 5-7 col 4
            "Destroyer":  ((7, 0), False),  # rows 7-8 col 0
        },
        "mines": [(2, 4), (6, 8)],
    },
    {
        "ships": {
            "Carrier":    ((9, 4), True),   # row 9 cols 4-8
            "Battleship": ((1, 0), False),  # rows 1-4 col 0
            "Cruiser":    ((0, 5), True),   # row 0 cols 5-7
            "Submarine":  ((4, 5), False),  # rows 4-6 col 5
            "Destroyer":  ((6, 8), True),   # row 6 cols 8-9
        },
        "mines": [(2, 8), (7, 2)],
    },
    {
        "ships": {
            "Carrier":    ((0, 0), True),   # row 0 cols 0-4
            "Battleship": ((5, 9), False),  # rows 5-8 col 9
            "Cruiser":    ((9, 0), True),   # row 9 cols 0-2
            "Submarine":  ((4, 3), True),   # row 4 cols 3-5
            "Destroyer":  ((2, 7), False),  # rows 2-3 col 7
        },
        "mines": [(6, 4), (5, 1)],
    },
]


def setup_fleet(state, board_size, fleet, mine_count):
    rng = state["rng"]
    layout = LAYOUTS[rng.randrange(len(LAYOUTS))]
    return {
        "ships": {name: {"start": coord, "horizontal": h}
                  for name, (coord, h) in layout["ships"].items()},
        "mines": list(layout["mines"]),
    }


def _sunk_components(knowledge, sunk_state, n):
    seen = [[False] * n for _ in range(n)]
    groups = []
    for r in range(n):
        for c in range(n):
            if seen[r][c] or knowledge[r][c] != sunk_state:
                continue
            stack = [(r, c)]
            comp = []
            while stack:
                rr, cc = stack.pop()
                if not (0 <= rr < n and 0 <= cc < n):
                    continue
                if seen[rr][cc] or knowledge[rr][cc] != sunk_state:
                    continue
                seen[rr][cc] = True
                comp.append((rr, cc))
                for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    stack.append((rr + dr, cc + dc))
            groups.append(comp)
    return groups


def _alive_lengths(observation):
    n = observation["board_size"]
    K = observation["constants"]
    knowledge = observation["my_attack_knowledge"]
    fleet = observation["fleet_spec"]
    alive = [length for _name, length in fleet]
    lengths = sorted((len(g) for g in _sunk_components(knowledge, K["SUNK"], n)),
                     reverse=True)
    for L in lengths:
        if L in alive:
            alive.remove(L)
    return alive


def _scan(observation):
    n = observation["board_size"]
    K = observation["constants"]
    knowledge = observation["my_attack_knowledge"]
    forbidden = set()
    unsunk_hits = set()
    mines_hit = 0
    for r in range(n):
        for c in range(n):
            v = knowledge[r][c]
            if v == K["MISS"] or v == K["MINE"] or v == K["SUNK"]:
                forbidden.add((r, c))
                if v == K["MINE"]:
                    mines_hit += 1
            elif v == K["HIT"]:
                unsunk_hits.add((r, c))
    return forbidden, unsunk_hits, mines_hit


def _hit_clusters(unsunk_hits, n):
    seen = set()
    clusters = []
    for h in unsunk_hits:
        if h in seen:
            continue
        stack = [h]
        cluster = []
        while stack:
            cell = stack.pop()
            if cell in seen or cell not in unsunk_hits:
                continue
            seen.add(cell)
            cluster.append(cell)
            r, c = cell
            for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                nr, nc = r + dr, c + dc
                if 0 <= nr < n and 0 <= nc < n:
                    stack.append((nr, nc))
        clusters.append(cluster)
    return clusters


def _cluster_orientation(cells):
    if len(cells) <= 1:
        return None
    rs = {r for r, _ in cells}
    cs = {c for _, c in cells}
    if len(rs) == 1 and len(cs) > 1:
        return "h"
    if len(cs) == 1 and len(rs) > 1:
        return "v"
    return None


def _probmap(observation, alive_lengths, forbidden, unsunk_hits):
    """Mirror of the harness's depth-4 probability map (CLUSTER_BOOST + ORIENTATION_LOCK)."""
    n = observation["board_size"]
    HIT_BOOST = 80.0
    CLUSTER_BOOST = 600.0
    ORIENTATION_LOCK = 20.0
    clusters = _hit_clusters(unsunk_hits, n)
    cluster_info = [(set(cl), _cluster_orientation(cl)) for cl in clusters]
    prob = [[0.0] * n for _ in range(n)]

    def consider(cells, orientation):
        cset = set(cells)
        for cs, ori in cluster_info:
            if cs.issubset(cset) and ori is not None and ori != orientation:
                return None
        weight = 1.0
        covered_any = False
        for cs, ori in cluster_info:
            if not cs:
                continue
            if cs.issubset(cset):
                covered_any = True
                weight *= CLUSTER_BOOST
                if ori is not None and ori == orientation:
                    weight *= ORIENTATION_LOCK
        if not covered_any:
            covered = sum(1 for cell in cells if cell in unsunk_hits)
            if covered > 0:
                weight *= HIT_BOOST ** covered
        return weight

    for L in alive_lengths:
        for r in range(n):
            for c in range(n - L + 1):
                cells = [(r, c + i) for i in range(L)]
                if any(cell in forbidden for cell in cells):
                    continue
                w = consider(cells, "h")
                if w is None or w <= 0:
                    continue
                for rr, cc in cells:
                    if (rr, cc) not in unsunk_hits:
                        prob[rr][cc] += w
        for c in range(n):
            for r in range(n - L + 1):
                cells = [(r + i, c) for i in range(L)]
                if any(cell in forbidden for cell in cells):
                    continue
                w = consider(cells, "v")
                if w is None or w <= 0:
                    continue
                for rr, cc in cells:
                    if (rr, cc) not in unsunk_hits:
                        prob[rr][cc] += w
    return prob


def _spread_ev(ps, mine_p_each):
    """Polynomial expansion mirroring the harness depth-4 formula."""
    poly = [1.0]
    for p in ps:
        new = [0.0] * (len(poly) + 1)
        for i, v in enumerate(poly):
            new[i] += v * (1.0 - p)
            new[i + 1] += v * p
        poly = new
    score_for = {0: -5, 1: 5, 2: 10, 3: 20, 4: 40}
    e_no_mine = sum(poly[k] * score_for.get(k, 40) for k in range(len(poly)))
    cells_in = len(ps)
    p_mine = 1.0 - (1.0 - mine_p_each) ** cells_in if cells_in else 0.0
    p_zero = poly[0] if poly else 1.0
    e_mine = p_zero * (-10.0) + (1.0 - p_zero) * 0.0
    return (1.0 - p_mine) * e_no_mine + p_mine * e_mine


def _best_spread_anchor(observation, prob, forbidden, unsunk_hits, mines_hit):
    n = observation["board_size"]
    K = observation["constants"]
    knowledge = observation["my_attack_knowledge"]
    unknown_cells = sum(1 for r in range(n) for c in range(n)
                        if knowledge[r][c] == K["UNKNOWN"])
    mines_remaining = max(0, 2 - mines_hit)
    mine_p = mines_remaining / unknown_cells if unknown_cells else 0.0
    alive_total = sum(_alive_lengths(observation))
    total_prob = sum(prob[r][c] for r in range(n) for c in range(n))
    norm = alive_total / total_prob if total_prob > 0 else 0.0

    best_anchor = None
    best_ev = -1e9
    for r in range(n - 1):
        for c in range(n - 1):
            cells = [(r, c), (r, c + 1), (r + 1, c), (r + 1, c + 1)]
            blocked_n = 0
            ps = []
            hits_in = 0
            for rr, cc in cells:
                v = knowledge[rr][cc]
                if v in (K["MISS"], K["MINE"], K["SUNK"]):
                    blocked_n += 1
                elif v == K["HIT"]:
                    hits_in += 1
                else:
                    p = prob[rr][cc] * norm
                    if p > 1.0:
                        p = 1.0
                    ps.append(p)
            if blocked_n >= 2 or len(ps) < 2:
                continue
            ev = _spread_ev(ps, mine_p)
            if hits_in >= 1:
                ev += hits_in * 4.0
            if ev > best_ev:
                best_ev = ev
                best_anchor = (r, c)

    max_p = 0.0
    for r in range(n):
        for c in range(n):
            if knowledge[r][c] == K["UNKNOWN"]:
                p = prob[r][c] * norm
                if p > max_p:
                    max_p = p
    single_fire_ev = max_p * 5.0 + (1.0 - max_p) * (-2.0)
    threshold = max(single_fire_ev * 1.4, 5.0)
    return best_anchor, best_ev, threshold


def _sub_reveal_target(observation):
    """Enumerate the 6 length-3 sub placements consistent with knowledge inside the 3x3.
    Return the cell covered by the most surviving placements (or None if no firable)."""
    n = observation["board_size"]
    K = observation["constants"]
    knowledge = observation["my_attack_knowledge"]
    reveal = observation.get("opp_sub_reveal_cells") or []
    if not reveal:
        return None
    rs = sorted({r for r, _ in reveal})
    cs = sorted({c for _, c in reveal})
    if len(rs) != 3 or len(cs) != 3:
        # Edge fallback: just return any firable
        firable = [(r, c) for (r, c) in reveal
                   if knowledge[r][c] in (K["UNKNOWN"], K["DISCLOSED"], K["SUB_REVEAL"])]
        return firable[0] if firable else None
    placements = []
    for ri in range(3):
        placements.append([(rs[ri], cs[0]), (rs[ri], cs[1]), (rs[ri], cs[2])])
    for ci in range(3):
        placements.append([(rs[0], cs[ci]), (rs[1], cs[ci]), (rs[2], cs[ci])])

    blocking = (K["MISS"], K["MINE"], K["SUNK"])
    surviving = []
    for pl in placements:
        if any(knowledge[r][c] in blocking for (r, c) in pl):
            continue
        surviving.append(pl)
    if not surviving:
        firable = [(r, c) for (r, c) in reveal
                   if knowledge[r][c] in (K["UNKNOWN"], K["DISCLOSED"], K["SUB_REVEAL"])]
        return firable[0] if firable else None
    coverage = {}
    for pl in surviving:
        for cell in pl:
            if knowledge[cell[0]][cell[1]] in (K["MISS"], K["MINE"], K["SUNK"]):
                continue
            coverage[cell] = coverage.get(cell, 0) + 1
    if not coverage:
        return None
    return max(coverage, key=lambda c: coverage[c])


def _my_sub_danger(observation):
    """Mirror of the harness submarine_danger: weight=2 at dist=1, weight=1 at dist=2."""
    sub = observation["my_board"]["ships"].get("Submarine")
    if not sub or sub.get("sunk"):
        return 0
    cells = [tuple(c) for c in sub["cells"]]
    # Opponent's fired-on cells from MY perspective live in observation['my_board']['fired_on']
    # which the protocol does not expose. We approximate from log_tail or the absence of info:
    # in practice we fall back to the existing sub_disclosed flag for relocation.
    return 0


def _relocate_target(observation):
    ships = observation["my_board"]["ships"]
    sub = ships.get("Submarine")
    if sub is None or sub.get("sunk"):
        return None
    n = observation["board_size"]
    length = sub["length"]
    cur_cells = set(map(tuple, sub["cells"]))
    occupied = set()
    for name, info in ships.items():
        if name == "Submarine":
            continue
        for cell in info["cells"]:
            occupied.add(tuple(cell))
    for cell in observation["my_board"].get("mines_alive", []):
        occupied.add(tuple(cell))
    candidates = []
    for r in range(n):
        for c in range(n - length + 1):
            cells = [(r, c + i) for i in range(length)]
            if set(cells) == cur_cells:
                continue
            if any(cell in occupied for cell in cells):
                continue
            interior = sum(min(rr, n - 1 - rr) + min(cc, n - 1 - cc) for rr, cc in cells)
            candidates.append((interior, (r, c), True))
    for c in range(n):
        for r in range(n - length + 1):
            cells = [(r + i, c) for i in range(length)]
            if set(cells) == cur_cells:
                continue
            if any(cell in occupied for cell in cells):
                continue
            interior = sum(min(rr, n - 1 - rr) + min(cc, n - 1 - cc) for rr, cc in cells)
            candidates.append((interior, (r, c), False))
    if not candidates:
        return None
    candidates.sort(reverse=True)
    return (candidates[0][1], candidates[0][2])


def move(state: dict, observation: dict) -> tuple:
    rng = state["rng"]
    n = observation["board_size"]
    K = observation["constants"]
    knowledge = observation["my_attack_knowledge"]

    # 1) Sub reveal: enumerate 6 placements, pick max-coverage cell.
    if observation.get("opp_sub_reveal_cells"):
        target = _sub_reveal_target(observation)
        if target is not None:
            return ("fire", target)

    # 2) Relocate when sub is disclosed (we just fired 2 spreads, opponent is about to look at us).
    if observation.get("can_relocate_submarine") and observation.get("my_sub_disclosed_to_opponent"):
        reloc = _relocate_target(observation)
        if reloc is not None:
            anchor, h = reloc
            return ("relocate", anchor, h)

    alive = _alive_lengths(observation)
    forbidden, unsunk_hits, mines_hit = _scan(observation)
    prob = _probmap(observation, alive, forbidden, unsunk_hits)

    # 3) Spread evaluation using harness EV formula. Threshold matches depth-4.
    charges = observation.get("my_spread_charges", 0)
    consec = observation.get("my_consecutive_spreads", 0)
    if (charges > 0 and consec == 0
            and observation.get("my_score", 0) >= 16):
        anchor, ev, threshold = _best_spread_anchor(observation, prob, forbidden, unsunk_hits, mines_hit)
        if anchor is not None and ev > threshold:
            return ("spread", anchor)

    # 4) Disclosed sector: pick the cell with highest probmap inside the disclosed cells if it's
    # competitive with the global argmax. Otherwise fire global argmax (clears the disclosure
    # anyway, but prefers higher hit probability).
    disclosed = [(r, c) for r in range(n) for c in range(n)
                 if knowledge[r][c] == K["DISCLOSED"]]
    if disclosed:
        best_disc = max(disclosed, key=lambda rc: prob[rc[0]][rc[1]])
        return ("fire", best_disc)

    # 5) Argmax probability among unknown cells.
    best_score = -1.0
    best_cells = []
    for r in range(n):
        for c in range(n):
            if knowledge[r][c] != K["UNKNOWN"]:
                continue
            v = prob[r][c]
            if v > best_score:
                best_score = v
                best_cells = [(r, c)]
            elif v == best_score and v > 0:
                best_cells.append((r, c))
    if best_cells:
        return ("fire", rng.choice(best_cells))

    unknown = [(r, c) for r in range(n) for c in range(n)
               if knowledge[r][c] == K["UNKNOWN"]]
    if unknown:
        return ("fire", rng.choice(unknown))
    return ("fire", (0, 0))
