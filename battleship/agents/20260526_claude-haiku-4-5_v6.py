"""Battleship bot v6 — final: correct setup_fleet + aggressive hit-chase + ammo discipline."""

import random


def setup_fleet(state, board_size, fleet, mine_count):
    """Strategic placement: maximize deflection and survival."""
    return {
        "ships": {
            "Carrier":    ((0, 0), True),      # row 0, cols 0-4
            "Battleship": ((2, 9), False),     # col 9, rows 2-5
            "Cruiser":    ((5, 5), True),      # row 5, cols 5-7
            "Destroyer":  ((8, 0), True),      # row 8, cols 0-1
            "Submarine":  ((4, 2), False),     # col 2, rows 4-6
        },
        "mines": [(1, 5), (8, 5)],
    }


def new_game(config: dict) -> dict:
    """Initialize per-game state."""
    return {
        "rng": random.Random(config["seed"]),
        "board_size": config["board_size"],
        "fleet": config["fleet"],
        "sunk_ships": set(),
    }


def _get_alive_ships(fleet, sunk_ships):
    """Return list of (name, length) for alive ships."""
    return [(name, length) for name, length in fleet if name not in sunk_ships]


def _build_probability_map(board_size, alive_ships, knowledge, K):
    """Count compatible ship placements per cell."""
    prob_map = [[0.0] * board_size for _ in range(board_size)]

    for r in range(board_size):
        for c in range(board_size):
            if knowledge[r][c] != K["UNKNOWN"]:
                prob_map[r][c] = 0
            else:
                count = 0.0
                for name, length in alive_ships:
                    # Horizontal
                    if c + length <= board_size:
                        valid = all(knowledge[r][c + i] not in (K["MISS"], K["MINE"]) for i in range(length))
                        if valid:
                            count += 1.0
                    # Vertical
                    if r + length <= board_size:
                        valid = all(knowledge[r + i][c] not in (K["MISS"], K["MINE"]) for i in range(length))
                        if valid:
                            count += 1.0
                prob_map[r][c] = count

    return prob_map


def move(state: dict, observation: dict) -> tuple:
    """Return action."""
    rng = state["rng"]
    board_size = observation["board_size"]
    knowledge = observation["my_attack_knowledge"]
    K = observation["constants"]

    my_ammo_pools = observation.get("my_ammo_pools", {})
    my_spread_charges = observation.get("my_spread_charges", 0)
    my_consecutive_spreads = observation.get("my_consecutive_spreads", 0)
    ships_sunk_by_me = observation.get("ships_sunk_by_me", 0)
    total_normal_ammo = sum(my_ammo_pools.values()) if my_ammo_pools else 77

    # Track sunk opponent ships
    my_board = observation.get("my_board", {})
    ships = my_board.get("ships", {})
    for name, ship_data in ships.items():
        if ship_data.get("sunk", False):
            state["sunk_ships"].add(name)

    alive_ships = _get_alive_ships(observation["fleet_spec"], state["sunk_ships"])

    # 1) Disclosed sectors: immediate follow-up
    disclosed = [(r, c) for r in range(board_size) for c in range(board_size)
                 if knowledge[r][c] == K["DISCLOSED"]]
    if disclosed:
        return ("fire", rng.choice(disclosed))

    # 2) Hit-chase: aggressive extension of hit streaks
    chase_targets = []
    for r in range(board_size):
        for c in range(board_size):
            if knowledge[r][c] == K["HIT"]:
                for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    nr, nc = r + dr, c + dc
                    if 0 <= nr < board_size and 0 <= nc < board_size and knowledge[nr][nc] == K["UNKNOWN"]:
                        chase_targets.append((nr, nc))

    if chase_targets:
        # Remove duplicates
        chase_targets = list(set(chase_targets))
        prob_map = _build_probability_map(board_size, alive_ships, knowledge, K)
        best = max(chase_targets, key=lambda p: prob_map[p[0]][p[1]])
        return ("fire", best)

    # 3) Parity sweep with probability weighting
    parity_cells = [(r, c) for r in range(board_size) for c in range(board_size)
                    if knowledge[r][c] == K["UNKNOWN"] and (r + c) % 2 == 0]

    if parity_cells:
        prob_map = _build_probability_map(board_size, alive_ships, knowledge, K)
        best = max(parity_cells, key=lambda p: prob_map[p[0]][p[1]])

        # Only use spreads if in dire ammo situation and have good high-prob target
        if (my_spread_charges > 1 and total_normal_ammo < 15 and
            my_consecutive_spreads < 2 and prob_map[best[0]][best[1]] > 3):
            r, c = best
            # Valid 2x2 anchor
            spread_r = max(0, r - 1)
            spread_c = max(0, c - 1)
            if spread_r + 1 < board_size and spread_c + 1 < board_size:
                return ("spread", (spread_r, spread_c))

        return ("fire", best)

    # 4) Fallback: all unknowns by probability
    unknown = [(r, c) for r in range(board_size) for c in range(board_size)
               if knowledge[r][c] == K["UNKNOWN"]]

    if unknown:
        prob_map = _build_probability_map(board_size, alive_ships, knowledge, K)
        best = max(unknown, key=lambda p: prob_map[p[0]][p[1]])
        return ("fire", best)

    return ("fire", (0, 0))
