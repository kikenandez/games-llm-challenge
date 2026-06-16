"""Sample Battleship bot — parity hunt + neighbor chase + disclosed-sector follow-up.

This is the baseline reference. It plays competently but never relocates the
submarine, never models the joint distribution of remaining ships, and
ignores mine-density signals. An LLM bot should beat it on hit rate and
mean missiles to win.

Protocol: in-process Python import (Protocol A). See battleship/README.md.
"""

from __future__ import annotations

import random


def new_game(config: dict) -> dict:
    """Called once per game.

    config keys:
        seed (int)            — base RNG seed for this game (consume it!)
        board_size (int)      — 10
        fleet (list[tuple])   — [(name, length), ...]
        mine_count (int)      — 2
        start_score (int)     — 40
        miss_penalty (int)    — 2
        mine_penalty (int)    — 3
        hit_score (int)       — 5
        ace_sink_bonus (int)  — 20
        ship_scores (dict)    — per-ship sink bonus

    Return any state object the harness will pass back to move()."""
    return {
        "rng": random.Random(config["seed"]),
        "board_size": config["board_size"],
        "fleet": list(config["fleet"]),
        "mine_count": config["mine_count"],
    }


# Optional: define `setup_fleet` to control your fleet/mine placement.
# If absent (or returns None), the harness places everything randomly using
# the seeded RNG, which is what this baseline bot relies on. The example
# below shows the return shape — uncomment and adapt to opt in.
#
# def setup_fleet(state, board_size, fleet, mine_count):
#     """Return:
#         {"ships": {name: {"start": (r, c), "horizontal": bool}, ...},
#          "mines": [(r, c), (r, c), ...]}
#     The harness validates against placement rules (no overlap, in-bounds,
#     mines on water, mines not orthogonally adjacent). Invalid placements
#     trigger a warning and fall back to random.
#
#     Tuple shape ((r, c), horizontal) is also accepted in place of dicts."""
#     return {
#         "ships": {
#             "Carrier":    {"start": (0, 0), "horizontal": False},   # column on left edge
#             "Battleship": {"start": (0, 9), "horizontal": False},   # column on right edge
#             "Cruiser":    {"start": (9, 0), "horizontal": True},    # row on bottom edge
#             "Destroyer":  {"start": (9, 8), "horizontal": True},
#             "Submarine":  {"start": (4, 4), "horizontal": True},    # interior so it can relocate
#         },
#         "mines": [(2, 4), (7, 4)],
#     }


def move(state: dict, observation: dict) -> tuple:
    """Return one action.

    Action shapes:
        ("fire", (row, col))
        ("relocate", (row, col), horizontal: bool)

    observation keys:
        my_score, opp_score (int)
        my_attack_knowledge (10x10 of strings: 'unknown' | 'miss' | 'hit' |
                             'mine' | 'sunk' | 'disclosed')
        my_board.ships (dict[name -> {cells, hit_cells, sunk, relocated, ...}])
        my_board.mines_alive (list of (r, c))
        can_relocate_submarine (bool)
        missiles_used, hits, misses, mines_hit, ships_sunk_by_me, ships_sunk_against_me
        log_tail (list[str])
        fleet_spec, board_size, constants
    """
    rng = state["rng"]
    n = observation["board_size"]
    knowledge = observation["my_attack_knowledge"]
    K = observation["constants"]

    # 1) A disclosed sector means the defender just told us a ship cell is
    #    inside this 2x2. Cash that information in immediately.
    disclosed = [
        (r, c)
        for r in range(n)
        for c in range(n)
        if knowledge[r][c] == K["DISCLOSED"]
    ]
    if disclosed:
        return ("fire", rng.choice(disclosed))

    # 2) Chase mode: any unknown cell orthogonally adjacent to a HIT.
    targets: list[tuple[int, int]] = []
    for r in range(n):
        for c in range(n):
            if knowledge[r][c] != K["HIT"]:
                continue
            for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                nr, nc = r + dr, c + dc
                if 0 <= nr < n and 0 <= nc < n and knowledge[nr][nc] == K["UNKNOWN"]:
                    targets.append((nr, nc))
    if targets:
        return ("fire", rng.choice(targets))

    # 3) Parity hunt: every other cell catches all ships of length >= 2.
    parity = [
        (r, c)
        for r in range(n)
        for c in range(n)
        if knowledge[r][c] == K["UNKNOWN"] and (r + c) % 2 == 0
    ]
    if parity:
        return ("fire", rng.choice(parity))

    # 4) Fall back to any remaining unknown cell.
    unknown = [
        (r, c)
        for r in range(n)
        for c in range(n)
        if knowledge[r][c] == K["UNKNOWN"]
    ]
    if unknown:
        return ("fire", rng.choice(unknown))
    return ("fire", (0, 0))
