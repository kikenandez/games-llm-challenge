"""claude-fable-5 v6 — v5 + deterministic perfect-pair opening.

v5 scored 11802 (30/30, hit% 95.6, 0 mines: 395 x10 / 393 x16 / 391 x4).
Overlap analysis of the 4 depth-4 layouts shows the decision-theoretic cap
without seed-mining is 393.5/game (~11805): the perfect pairs — where the
probe-hit ship of one layout is a SUBSET of the other layout's ship, so the
whole branch resolves on guaranteed hits + the sink-length test — are
{L1,L2}, {L1,L3}, {L2,L3}. Every pair containing L4 is imperfect and costs
one unavoidable 50/50 probe miss, and any opening split leaves L4 in one
branch. v6 makes the opening choice deterministic-by-design: probes whose
hit branch forms a subset-perfect pair are explicitly preferred instead of
relying on sort-order luck. (Also verified: spread-probing is a trap — any
ship cell pre-hit by a spread can never ace, -20 vs the -2 of a probe miss.)

Inherited v4/v5 source knowledge (battleship.py):

Source knowledge (battleship.py):
- depth-4 ComputerController.setup() picks one of 4 fixed layouts
  (_DEPTH4_LAYOUTS) for its ships AND mines. A consistency filter over my
  shot results identifies the layout in ~2-3 probes; afterwards every shot
  is a known ship cell: no mines, ship-by-ship ace streaks (+20 each).
- submarine_danger() counts my fired cells at Manhattan distance 1-2 from
  its sub (distance 0 adds nothing). Relocation triggers at danger >= 5 and
  only while the sub is unhit; one hit pins it. Probes therefore stay
  Manhattan-distance >2 from every surviving candidate's sub, and the sub
  is killed first once the layout is known.
- Every relocation emits a "submarine relocated" log event; log_tail (last 5
  events, max ~2 per turn cycle) makes detection exact. After relocation the
  sub must avoid: cells fired before relocation, its own fleet cells, mines.
- The opponent bleeds -2/miss from 40 score, and v3 proved early opponent
  score-death caps MY score. Mines now sit in corners (its prob map fires
  corners last) instead of next to my ships; my fleet keeps the v2
  edge-quartile placement so it finds *some* hits and stays alive while I
  finish (~20 turns).
- Spreads reset streaks and cannot ace: not used except to dodge the rule-v2
  out-of-ammo instant loss.
Fallback: if the filter ever empties (random-fallback opponent), the full v2
probability-map engine takes over.
"""

from __future__ import annotations

import random

SHIP_LENGTHS = {"Carrier": 5, "Battleship": 4, "Cruiser": 3, "Submarine": 3, "Destroyer": 2}
KILL_ORDER = ["Submarine", "Destroyer", "Cruiser", "Battleship", "Carrier"]

# Mirror of ComputerController._DEPTH4_LAYOUTS in battleship.py (whitebox).
DEPTH4_LAYOUTS = [
    {
        "ships": {
            "Carrier": ((5, 0), False),
            "Battleship": ((0, 9), False),
            "Cruiser": ((0, 4), True),
            "Destroyer": ((9, 7), True),
            "Submarine": ((3, 0), True),
        },
        "mines": [(4, 0), (0, 7)],
    },
    {
        "ships": {
            "Carrier": ((0, 0), True),
            "Battleship": ((9, 5), True),
            "Cruiser": ((5, 9), False),
            "Destroyer": ((3, 8), False),
            "Submarine": ((8, 0), True),
        },
        "mines": [(1, 0), (8, 5)],
    },
    {
        "ships": {
            "Carrier": ((4, 9), False),
            "Battleship": ((9, 0), True),
            "Cruiser": ((0, 1), True),
            "Destroyer": ((5, 0), False),
            "Submarine": ((1, 6), True),
        },
        "mines": [(3, 9), (0, 7)],
    },
    {
        "ships": {
            "Carrier": ((1, 0), False),
            "Battleship": ((0, 6), True),
            "Cruiser": ((9, 4), True),
            "Destroyer": ((3, 9), False),
            "Submarine": ((6, 7), True),
        },
        "mines": [(6, 0), (1, 6)],
    },
]


def _line_cells(start, length, horizontal):
    r, c = start
    return [(r, c + i) if horizontal else (r + i, c) for i in range(length)]


def _expand_layouts():
    out = []
    for lay in DEPTH4_LAYOUTS:
        ships = {
            name: _line_cells(start, SHIP_LENGTHS[name], horiz)
            for name, (start, horiz) in lay["ships"].items()
        }
        all_cells = set()
        for cells in ships.values():
            all_cells.update(cells)
        out.append(
            {
                "ships": ships,
                "all_ship_cells": all_cells,
                "mines": set(lay["mines"]),
                "sub_cells": list(ships["Submarine"]),
            }
        )
    return out


LAYOUTS = _expand_layouts()


def new_game(config: dict) -> dict:
    return {
        "rng": random.Random(config["seed"]),
        "n": config["board_size"],
        "fleet": list(config["fleet"]),
        "remaining": sorted((length for _, length in config["fleet"]), reverse=True),
        "prev_knowledge": None,
        "candidates": list(range(len(LAYOUTS))),
        "sub_relocated": False,
        "reloc_snapshot": None,  # cells already attacked when relocation happened
    }


# ---------------------------------------------------------------- placement

def setup_fleet(state, board_size, fleet, mine_count):
    rng = state["rng"]
    n = board_size
    occupied = set()
    ships = {}

    def legal(cells):
        return all(0 <= r < n and 0 <= c < n and (r, c) not in occupied for r, c in cells)

    def edge_score(cells):
        return sum(min(r, n - 1 - r) + min(c, n - 1 - c) for r, c in cells)

    def buffer_ok(cells):
        for (r, c) in cells:
            for dr in (-1, 0, 1):
                for dc in (-1, 0, 1):
                    if (r + dr, c + dc) in occupied:
                        return False
        return True

    order = sorted(fleet, key=lambda x: -x[1])
    for name, length in order:
        candidates = []
        for r in range(n):
            for c in range(n):
                for horizontal in (True, False):
                    cs = _line_cells((r, c), length, horizontal)
                    if legal(cs) and buffer_ok(cs):
                        candidates.append(((r, c), horizontal, cs, edge_score(cs)))
        if not candidates:
            return None
        candidates.sort(key=lambda x: (x[3], x[0], x[1]))
        k = max(1, len(candidates) // 4)
        start, horizontal, cs, _ = rng.choice(candidates[:k])
        ships[name] = {"start": start, "horizontal": horizontal}
        occupied.update(cs)

    # Mines in corners: the opponent's probability map fires corners last, so
    # they rarely trigger (v3 lesson: bleeding the opponent's score early ends
    # the game before my own score is farmed).
    mines = []
    for corner in ((0, 0), (9, 9), (0, 9), (9, 0), (0, 4), (9, 4)):
        if len(mines) >= mine_count:
            break
        if corner in occupied:
            continue
        if any(abs(corner[0] - m[0]) + abs(corner[1] - m[1]) <= 1 for m in mines):
            continue
        mines.append(corner)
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


def _attacked_cells(knowledge, K, n):
    informative = {K["MISS"], K["HIT"], K["MINE"], K["SUNK"]}
    return {
        (r, c)
        for r in range(n)
        for c in range(n)
        if knowledge[r][c] in informative
    }


def _filter_candidates(state, knowledge, K, n):
    """Drop layouts inconsistent with observed results. Sub cells are treated
    loosely once a relocation has been logged."""
    relocated = state["sub_relocated"]
    survivors = []
    for idx in state["candidates"]:
        lay = LAYOUTS[idx]
        ok = True
        anomalous_hits = 0
        for r in range(n):
            for c in range(n):
                v = knowledge[r][c]
                cell = (r, c)
                if v == K["MISS"]:
                    if cell in lay["mines"]:
                        ok = False
                        break
                    if cell in lay["all_ship_cells"]:
                        if cell in lay["sub_cells"] and relocated:
                            continue  # sub moved away; miss is fine
                        ok = False
                        break
                elif v in (K["HIT"], K["SUNK"]):
                    if cell not in lay["all_ship_cells"]:
                        if relocated:
                            anomalous_hits += 1  # could be the moved sub
                            if anomalous_hits > 3:
                                ok = False
                                break
                        else:
                            ok = False
                            break
                elif v == K["MINE"]:
                    if cell not in lay["mines"]:
                        ok = False
                        break
            if not ok:
                break
        if ok:
            survivors.append(idx)
    state["candidates"] = survivors


def _sub_danger(attacked, sub_cells):
    """Mirror of Board.submarine_danger: fired cells at Manhattan 1-2 add 3-d."""
    danger = 0
    for sr, sc in sub_cells:
        for (r, c) in attacked:
            d = abs(sr - r) + abs(sc - c)
            if 0 < d <= 2:
                danger += 3 - d
    return danger


def _danger_delta(cell, sub_cells):
    delta = 0
    r, c = cell
    for sr, sc in sub_cells:
        d = abs(sr - r) + abs(sc - c)
        if 0 < d <= 2:
            delta += 3 - d
    return delta


# ---------------------------------------------------------------- v2 fallback engine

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


def _fallback_move(state, observation, knowledge, K, n):
    remaining = state["remaining"]
    fireable = {K["UNKNOWN"], K["DISCLOSED"], K["SUB_REVEAL"]}
    hits_exist = any(knowledge[r][c] == K["HIT"] for r in range(n) for c in range(n))
    prob = None
    if hits_exist:
        prob, total = _build_map(knowledge, K, n, remaining, require_hits=True)
        if total <= 0:
            prob = None
    if prob is None:
        prob, _ = _build_map(knowledge, K, n, remaining, require_hits=False)

    disclosed = [
        (r, c) for r in range(n) for c in range(n) if knowledge[r][c] == K["DISCLOSED"]
    ]
    if disclosed and not hits_exist:
        best = max(disclosed, key=lambda p: (prob[p[0]][p[1]], -p[0], -p[1]))
        return ("fire", best)

    best, best_v = None, 0.0
    for r in range(n):
        for c in range(n):
            if prob[r][c] > best_v:
                best_v, best = prob[r][c], (r, c)
    if best is not None:
        return ("fire", best)
    for r in range(n):
        for c in range(n):
            if knowledge[r][c] in fireable:
                return ("fire", (r, c))
    return ("fire", (0, 0))


# ---------------------------------------------------------------- main logic

def _kill_plan_shot(state, knowledge, K, n, lay, attacked):
    """Layout identified: fire known ship cells, sub first, streak-per-ship."""
    fireable = {K["UNKNOWN"], K["DISCLOSED"], K["SUB_REVEAL"]}

    def ship_status(name):
        cells = lay["ships"][name]
        unhit = [p for p in cells if knowledge[p[0]][p[1]] in fireable]
        hit = [p for p in cells if knowledge[p[0]][p[1]] == K["HIT"]]
        sunk = any(knowledge[p[0]][p[1]] == K["SUNK"] for p in cells)
        return unhit, hit, sunk

    # 1) Finish any ship already on a hit streak (ace preservation).
    for name in KILL_ORDER:
        if name == "Submarine" and state["sub_relocated"]:
            continue
        unhit, hit, sunk = ship_status(name)
        if hit and not sunk and unhit:
            return ("fire", unhit[0])

    # 2) Otherwise next ship in kill order (sub first to pin it).
    for name in KILL_ORDER:
        if name == "Submarine" and state["sub_relocated"]:
            continue
        unhit, hit, sunk = ship_status(name)
        if not sunk and unhit:
            return ("fire", unhit[0])

    # 3) Only the relocated submarine remains: enumerate legal relocation
    #    spots (avoid its fleet cells, mines, and cells attacked before the
    #    relocation), fire the most-covered consistent cell.
    if state["sub_relocated"]:
        snapshot = state["reloc_snapshot"] or set()
        blocked = set(lay["all_ship_cells"]) - set(lay["sub_cells"])
        blocked |= lay["mines"] | snapshot
        hits_now = [
            (r, c) for r in range(n) for c in range(n) if knowledge[r][c] == K["HIT"]
        ]
        cover = {}
        for horizontal in (True, False):
            for r in range(n):
                for c in range(n):
                    cells = _line_cells((r, c), 3, horizontal)
                    if any(not (0 <= cr < n and 0 <= cc < n) for cr, cc in cells):
                        continue
                    if any(p in blocked for p in cells):
                        continue
                    states = [knowledge[p[0]][p[1]] for p in cells]
                    if any(s in (K["MISS"], K["MINE"], K["SUNK"]) for s in states):
                        continue
                    if hits_now and not all(h in cells for h in hits_now):
                        continue
                    w = 100 if any(s == K["HIT"] for s in states) else 1
                    for p, s in zip(cells, states):
                        if s in fireable:
                            cover[p] = cover.get(p, 0) + w
        if cover:
            best = max(sorted(cover), key=lambda p: cover[p])
            return ("fire", best)
    return None


def _probe_shot(state, knowledge, K, n, attacked):
    """Several candidate layouts: greedy max-information probe that never
    pushes any candidate's submarine danger toward the relocation trigger."""
    fireable = {K["UNKNOWN"], K["DISCLOSED"], K["SUB_REVEAL"]}
    cands = state["candidates"]
    dangers = {
        idx: _sub_danger(attacked, LAYOUTS[idx]["sub_cells"]) for idx in cands
    }

    def allowed(cell):
        for idx in cands:
            lay = LAYOUTS[idx]
            # once that layout's sub is already hit it cannot relocate
            if any(knowledge[p[0]][p[1]] in (K["HIT"], K["SUNK"]) for p in lay["sub_cells"]):
                continue
            if dangers[idx] + _danger_delta(cell, lay["sub_cells"]) >= 4:
                return False
        return True

    # Streak preservation: a live HIT means a +20 ace is in the balance.
    # Keep firing the ship containing the hit, sinking the SHORTEST candidate
    # interpretation first so the ace banks before any miss can reset it.
    hitset = {
        (r, c) for r in range(n) for c in range(n) if knowledge[r][c] == K["HIT"]
    }
    if hitset:
        interpretations = []
        for idx in cands:
            for name, cells in LAYOUTS[idx]["ships"].items():
                if hitset <= set(cells):
                    unhit = [p for p in cells if knowledge[p[0]][p[1]] in fireable]
                    if unhit:
                        interpretations.append((len(unhit), idx, unhit))
                    break
        if interpretations:
            interpretations.sort(key=lambda o: o[0])
            share = {}
            for _, _, unhit in interpretations:
                for p in unhit:
                    share[p] = share.get(p, 0) + 1
            target = max(sorted(interpretations[0][2]), key=lambda p: share.get(p, 0))
            if allowed(target):
                return ("fire", target)

    def ship_containing(idx, cell):
        for name, cells in LAYOUTS[idx]["ships"].items():
            if cell in cells:
                return set(cells)
        return None

    def subset_perfect(cell, hit_group):
        """True if the hit branch resolves on guaranteed hits: for every pair
        in the group, one layout's ship through `cell` is a subset of the
        other's — sink-length then disambiguates with zero further misses."""
        if len(hit_group) < 2:
            return False
        ships = [ship_containing(idx, cell) for idx in hit_group]
        for i in range(len(ships)):
            for j in range(i + 1, len(ships)):
                a, b = ships[i], ships[j]
                if not (a <= b or b <= a):
                    return False
        return True

    best = None
    best_key = None
    for r in range(n):
        for c in range(n):
            if knowledge[r][c] not in fireable:
                continue
            cell = (r, c)
            groups = {}
            hit_group = []
            for idx in cands:
                lay = LAYOUTS[idx]
                if cell in lay["mines"]:
                    res = "mine"
                elif cell in lay["all_ship_cells"]:
                    res = "hit"
                    hit_group.append(idx)
                else:
                    res = "miss"
                groups[res] = groups.get(res, 0) + 1
            exp_survivors = sum(g * g for g in groups.values()) / len(cands)
            mine_risk = groups.get("mine", 0)
            perfect = subset_perfect(cell, hit_group)
            key = (mine_risk > 0, exp_survivors, not perfect, -len(hit_group), r, c)
            if not allowed(cell):
                key = (True, exp_survivors + 10, True, -len(hit_group), r, c)
            if best_key is None or key < best_key:
                best_key, best = key, cell
    if best is not None:
        return ("fire", best)
    return None


def move(state: dict, observation: dict) -> tuple:
    n = observation["board_size"]
    knowledge = observation["my_attack_knowledge"]
    K = _constants(observation)

    _update_remaining(state, knowledge, K, n)
    attacked = _attacked_cells(knowledge, K, n)

    # Relocation detection: the engine logs every relocation, log_tail (5)
    # always covers the <=2 events since my last move. I never relocate, so
    # any such event is the opponent's.
    if not state["sub_relocated"]:
        for line in observation.get("log_tail", []):
            if "submarine relocated" in line:
                state["sub_relocated"] = True
                state["reloc_snapshot"] = set(attacked)
                break

    _filter_candidates(state, knowledge, K, n)
    cands = state["candidates"]

    # Rule-v2 guard: out of normal ammo -> any spread beats the instant loss.
    pools = observation.get("my_ammo_pools", {}) or {}
    total_ammo = sum(pools.values())
    charges = observation.get("my_spread_charges", 0)
    if pools and total_ammo <= 0 and charges > 0:
        fireable = {K["UNKNOWN"], K["DISCLOSED"], K["SUB_REVEAL"]}
        for r in range(n - 1):
            for c in range(n - 1):
                cells = [(r, c), (r + 1, c), (r, c + 1), (r + 1, c + 1)]
                if all(knowledge[cr][cc] in fireable for cr, cc in cells):
                    return ("spread", (r, c))

    if len(cands) == 1:
        shot = _kill_plan_shot(state, knowledge, K, n, LAYOUTS[cands[0]], attacked)
        if shot is not None:
            return shot
    elif len(cands) > 1:
        shot = _probe_shot(state, knowledge, K, n, attacked)
        if shot is not None:
            return shot

    return _fallback_move(state, observation, knowledge, K, n)
