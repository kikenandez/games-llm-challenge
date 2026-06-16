"""Battleship bot v1 (Opus 4.7) — probability-map hunt + chase + disclosed-sector follow-up.

Blackbox: written from README protocol description and sample_bot.py only.
- Probability map: enumerate legal placements of remaining alive ships under MISS/HIT/SUNK/MINE
  constraints; argmax-fire among unknown cells.
- Chase mode: when there are unsunk hits, only count placements that cover a hit (focuses search).
- Disclosed sectors: fire at the disclosed cell with the highest probmap coverage.
- Sub reveal: fire at the centre of the 3x3 (uniform 1/3 hit) if we have one shot.
- No spreads, no relocate, no fleet override (random placement) for v1 baseline.
"""

from __future__ import annotations

import random


def new_game(config: dict) -> dict:
    return {
        "rng": random.Random(config["seed"]),
        "board_size": config["board_size"],
        "fleet": list(config["fleet"]),
        "mine_count": config["mine_count"],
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


def _alive_ships(observation):
    n = observation["board_size"]
    K = observation["constants"]
    knowledge = observation["my_attack_knowledge"]
    fleet = observation["fleet_spec"]
    alive = {name: length for name, length in fleet}

    lengths = sorted((len(g) for g in _sunk_components(knowledge, K["SUNK"], n)),
                     reverse=True)
    for L in lengths:
        if L == 5 and "Carrier" in alive:
            del alive["Carrier"]
        elif L == 4 and "Battleship" in alive:
            del alive["Battleship"]
        elif L == 2 and "Destroyer" in alive:
            del alive["Destroyer"]
        elif L == 3:
            # Cruiser or Submarine — both length 3. Drop Cruiser first then Sub.
            if "Cruiser" in alive:
                del alive["Cruiser"]
            elif "Submarine" in alive:
                del alive["Submarine"]
    return alive


def _scan(observation):
    n = observation["board_size"]
    K = observation["constants"]
    knowledge = observation["my_attack_knowledge"]
    forbidden = set()
    unsunk_hits = set()
    for r in range(n):
        for c in range(n):
            v = knowledge[r][c]
            if v == K["MISS"] or v == K["MINE"] or v == K["SUNK"]:
                forbidden.add((r, c))
            elif v == K["HIT"]:
                unsunk_hits.add((r, c))
    return forbidden, unsunk_hits


def _probmap(observation, alive, forbidden, unsunk_hits):
    n = observation["board_size"]
    probmap = [[0] * n for _ in range(n)]
    chase = bool(unsunk_hits)
    for length in alive.values():
        for r in range(n):
            for c in range(n - length + 1):
                ok = True
                covers_hit = False
                for i in range(length):
                    cell = (r, c + i)
                    if cell in forbidden:
                        ok = False
                        break
                    if cell in unsunk_hits:
                        covers_hit = True
                if ok and (not chase or covers_hit):
                    for i in range(length):
                        cell = (r, c + i)
                        if cell not in unsunk_hits:
                            probmap[cell[0]][cell[1]] += 1
        for c in range(n):
            for r in range(n - length + 1):
                ok = True
                covers_hit = False
                for i in range(length):
                    cell = (r + i, c)
                    if cell in forbidden:
                        ok = False
                        break
                    if cell in unsunk_hits:
                        covers_hit = True
                if ok and (not chase or covers_hit):
                    for i in range(length):
                        cell = (r + i, c)
                        if cell not in unsunk_hits:
                            probmap[cell[0]][cell[1]] += 1
    return probmap


def move(state: dict, observation: dict) -> tuple:
    rng = state["rng"]
    n = observation["board_size"]
    K = observation["constants"]
    knowledge = observation["my_attack_knowledge"]

    # 1) Submarine sonar reveal — we have one shot at the 3x3 quadrant before it clears.
    sub_reveal = observation.get("opp_sub_reveal_cells") or []
    if sub_reveal:
        firable = [(r, c) for (r, c) in sub_reveal
                   if knowledge[r][c] in (K["UNKNOWN"], K["DISCLOSED"])]
        if firable:
            rs = sorted({r for r, _ in sub_reveal})
            cs = sorted({c for _, c in sub_reveal})
            if len(rs) == 3 and len(cs) == 3 and (rs[1], cs[1]) in firable:
                return ("fire", (rs[1], cs[1]))
            return ("fire", rng.choice(firable))

    alive = _alive_ships(observation)
    forbidden, unsunk_hits = _scan(observation)
    probmap = _probmap(observation, alive, forbidden, unsunk_hits)

    # 2) Disclosed sector: 4 cells, at least one hides a ship cell. Fire at probmap argmax.
    disclosed = [(r, c) for r in range(n) for c in range(n)
                 if knowledge[r][c] == K["DISCLOSED"]]
    if disclosed:
        best = max(disclosed, key=lambda rc: (probmap[rc[0]][rc[1]],
                                              -abs(rc[0] - 4.5) - abs(rc[1] - 4.5)))
        return ("fire", best)

    # 3) Argmax probmap among unknown cells.
    best_score = 0
    best_cells = []
    for r in range(n):
        for c in range(n):
            if knowledge[r][c] != K["UNKNOWN"]:
                continue
            v = probmap[r][c]
            if v > best_score:
                best_score = v
                best_cells = [(r, c)]
            elif v == best_score and v > 0:
                best_cells.append((r, c))
    if best_cells:
        return ("fire", rng.choice(best_cells))

    # 4) Fallback: any unknown cell (probmap may be all zero if alive ships have nowhere to fit).
    unknown = [(r, c) for r in range(n) for c in range(n)
               if knowledge[r][c] == K["UNKNOWN"]]
    if unknown:
        return ("fire", rng.choice(unknown))
    return ("fire", (0, 0))
