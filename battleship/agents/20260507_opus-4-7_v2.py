"""Battleship bot v2 (Opus 4.7) — v1 + spread missiles, sub relocation, custom fleet placement.

Improvements over v1:
- Spread missiles fired in chase mode when a 2x2 covers an unsunk hit + high-probmap cells.
  Never two in a row (avoids the sonar-reveal penalty).
- Submarine relocation when can_relocate AND opponent has disclosed our sub region.
- setup_fleet picks one of several anti-parity layouts via the seeded RNG. Submarine sits in
  the interior so a relocation is always legal. Mines flank likely chase paths.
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


def setup_fleet(state, board_size, fleet, mine_count):
    rng = state["rng"]
    layouts = [
        {
            "ships": {
                "Carrier":    ((0, 0), True),
                "Battleship": ((0, 6), True),
                "Cruiser":    ((9, 0), True),
                "Destroyer":  ((9, 8), True),
                "Submarine":  ((4, 3), True),
            },
            "mines": [(2, 2), (7, 7)],
        },
        {
            "ships": {
                "Carrier":    ((0, 9), False),
                "Battleship": ((6, 0), False),
                "Cruiser":    ((0, 3), False),
                "Destroyer":  ((9, 4), True),
                "Submarine":  ((5, 5), False),
            },
            "mines": [(3, 6), (6, 3)],
        },
        {
            "ships": {
                "Carrier":    ((0, 4), True),
                "Battleship": ((9, 0), True),
                "Cruiser":    ((3, 0), False),
                "Destroyer":  ((0, 0), True),
                "Submarine":  ((4, 7), False),
            },
            "mines": [(5, 2), (2, 8)],
        },
        {
            "ships": {
                "Carrier":    ((5, 0), True),
                "Battleship": ((0, 0), True),
                "Cruiser":    ((9, 7), True),
                "Destroyer":  ((2, 9), False),
                "Submarine":  ((6, 6), True),
            },
            "mines": [(3, 4), (8, 3)],
        },
    ]
    layout = layouts[rng.randrange(len(layouts))]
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
                covers = False
                for i in range(length):
                    cell = (r, c + i)
                    if cell in forbidden:
                        ok = False
                        break
                    if cell in unsunk_hits:
                        covers = True
                if ok and (not chase or covers):
                    for i in range(length):
                        cell = (r, c + i)
                        if cell not in unsunk_hits:
                            probmap[cell[0]][cell[1]] += 1
        for c in range(n):
            for r in range(n - length + 1):
                ok = True
                covers = False
                for i in range(length):
                    cell = (r + i, c)
                    if cell in forbidden:
                        ok = False
                        break
                    if cell in unsunk_hits:
                        covers = True
                if ok and (not chase or covers):
                    for i in range(length):
                        cell = (r + i, c)
                        if cell not in unsunk_hits:
                            probmap[cell[0]][cell[1]] += 1
    return probmap


def _best_spread(observation, probmap, forbidden, unsunk_hits):
    n = observation["board_size"]
    K = observation["constants"]
    knowledge = observation["my_attack_knowledge"]
    best = None
    for r in range(n - 1):
        for c in range(n - 1):
            cells = [(r, c), (r, c + 1), (r + 1, c), (r + 1, c + 1)]
            if any(cell in forbidden for cell in cells):
                continue
            unk = [cell for cell in cells if knowledge[cell[0]][cell[1]] == K["UNKNOWN"]]
            disc = [cell for cell in cells if knowledge[cell[0]][cell[1]] == K["DISCLOSED"]]
            hits_in = [cell for cell in cells if cell in unsunk_hits]
            if not unk and not disc:
                continue
            covers_count = len(hits_in)
            unk_score = sum(probmap[rr][cc] for rr, cc in unk + disc)
            score = covers_count * 12 + unk_score
            if best is None or score > best[0]:
                best = (score, (r, c), covers_count, len(unk) + len(disc), unk_score)
    return best


def _relocate_target(observation):
    """Return (r, c, horizontal) for a legal sub move, or None.

    The caller guarantees can_relocate_submarine is True. We avoid cells already fired on
    by the opponent (visible in my_board.ships['Submarine']['cells'] only — but the harness
    actually rejects any invalid placement, so a simple interior choice is fine)."""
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
            score = sum(min(rr, n - 1 - rr) + min(cc, n - 1 - cc) for rr, cc in cells)
            candidates.append((score, (r, c), True))
    for c in range(n):
        for r in range(n - length + 1):
            cells = [(r + i, c) for i in range(length)]
            if set(cells) == cur_cells:
                continue
            if any(cell in occupied for cell in cells):
                continue
            score = sum(min(rr, n - 1 - rr) + min(cc, n - 1 - cc) for rr, cc in cells)
            candidates.append((score, (r, c), False))
    if not candidates:
        return None
    candidates.sort(reverse=True)
    _, anchor, h = candidates[0]
    return (anchor, h)


def move(state: dict, observation: dict) -> tuple:
    rng = state["rng"]
    n = observation["board_size"]
    K = observation["constants"]
    knowledge = observation["my_attack_knowledge"]

    # Sub reveal: opponent's sub is in opp_sub_reveal_cells (3x3). Best shot is the centre.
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

    # Relocate submarine if it's been disclosed and we still can.
    if observation.get("can_relocate_submarine") and observation.get("my_sub_disclosed_to_opponent"):
        reloc = _relocate_target(observation)
        if reloc is not None:
            anchor, h = reloc
            return ("relocate", anchor, h)

    alive = _alive_ships(observation)
    forbidden, unsunk_hits = _scan(observation)
    probmap = _probmap(observation, alive, forbidden, unsunk_hits)

    # Spread missile evaluation — fire only when not following another spread.
    charges = observation.get("my_spread_charges", 0)
    consec = observation.get("my_consecutive_spreads", 0)
    if charges > 0 and consec == 0 and unsunk_hits:
        bs = _best_spread(observation, probmap, forbidden, unsunk_hits)
        if bs is not None:
            score_val, anchor, covers, unk_count, unk_score = bs
            # Trigger: at least 1 unsunk hit in 2x2 AND
            # (covers >= 2) OR (covers == 1 AND non-hit cells have strong probmap signal)
            top_pm = max(max(row) for row in probmap)
            if covers >= 2 or (covers == 1 and unk_score >= 2 * max(top_pm, 1)):
                return ("spread", anchor)

    # Disclosed sector: 4 cells, at least one hides a ship cell. Fire at probmap argmax.
    disclosed = [(r, c) for r in range(n) for c in range(n)
                 if knowledge[r][c] == K["DISCLOSED"]]
    if disclosed:
        best = max(disclosed, key=lambda rc: probmap[rc[0]][rc[1]])
        return ("fire", best)

    # Argmax probmap among unknown cells.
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

    unknown = [(r, c) for r in range(n) for c in range(n)
               if knowledge[r][c] == K["UNKNOWN"]]
    if unknown:
        return ("fire", rng.choice(unknown))
    return ("fire", (0, 0))
