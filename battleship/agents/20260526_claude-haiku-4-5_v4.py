"""Battleship bot v4 — whitebox with setup_fleet + better ammo + smart spreads."""

import random


def setup_fleet(state, board_size, fleet, mine_count):
    """Defensive placement: submarine on edge, ships spread, mines as chase traps."""
    rng = random.Random(state["config_seed"])

    return {
        "ships": {
            "Carrier":    {"start": (1, 0), "horizontal": False},  # left edge, col 0
            "Battleship": {"start": (0, 7), "horizontal": True},   # top-right
            "Cruiser":    {"start": (9, 3), "horizontal": True},   # bottom
            "Destroyer":  {"start": (5, 9), "horizontal": False},  # right edge
            "Submarine":  {"start": (4, 2), "horizontal": True},   # interior for relocation
        },
        "mines": [(3, 5), (7, 7)],
    }


def new_game(config: dict) -> dict:
    """Initialize per-game state."""
    return {
        "rng": random.Random(config["seed"]),
        "config_seed": config["seed"],
        "board_size": config["board_size"],
        "fleet": config["fleet"],
        "sunk_ships": set(),
        "last_hit_streak": None,
    }


def _get_alive_ships(fleet, sunk_ships):
    """Return list of (name, length) for alive ships."""
    return [(name, length) for name, length in fleet if name not in sunk_ships]


def _build_probability_map(board_size, alive_ships, knowledge, K):
    """Count compatible placements for alive ships."""
    prob_map = [[0] * board_size for _ in range(board_size)]

    for r in range(board_size):
        for c in range(board_size):
            if knowledge[r][c] != K["UNKNOWN"]:
                prob_map[r][c] = 0
            else:
                count = 0
                for name, length in alive_ships:
                    # Horizontal placement
                    if c + length <= board_size:
                        valid = all(knowledge[r][c + i] not in (K["MISS"], K["MINE"]) for i in range(length))
                        if valid:
                            count += 1
                    # Vertical placement
                    if r + length <= board_size:
                        valid = all(knowledge[r + i][c] not in (K["MISS"], K["MINE"]) for i in range(length))
                        if valid:
                            count += 1
                prob_map[r][c] = count

    return prob_map


def move(state: dict, observation: dict) -> tuple:
    """Return action."""
    rng = state["rng"]
    board_size = observation["board_size"]
    knowledge = observation["my_attack_knowledge"]
    K = observation["constants"]

    # Rule v2 tracking
    my_ammo_pools = observation.get("my_ammo_pools", {})
    my_spread_charges = observation.get("my_spread_charges", 0)
    my_consecutive_spreads = observation.get("my_consecutive_spreads", 0)
    ships_sunk_by_me = observation.get("ships_sunk_by_me", 0)

    total_normal_ammo = sum(my_ammo_pools.values()) if my_ammo_pools else 77

    # Update sunk ships from observation
    my_board = observation.get("my_board", {})
    ships = my_board.get("ships", {})
    for name, ship_data in ships.items():
        if ship_data.get("sunk", False):
            state["sunk_ships"].add(name)

    # Get alive ships (opponent's remaining ships)
    alive_ships = _get_alive_ships(observation["fleet_spec"], state["sunk_ships"])

    # 1) Disclosed sector follow-up
    disclosed = [(r, c) for r in range(board_size) for c in range(board_size)
                 if knowledge[r][c] == K["DISCLOSED"]]
    if disclosed:
        return ("fire", rng.choice(disclosed))

    # 2) Chase adjacent to hits (highest priority after disclosed)
    chase_targets = []
    for r in range(board_size):
        for c in range(board_size):
            if knowledge[r][c] == K["HIT"]:
                for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    nr, nc = r + dr, c + dc
                    if 0 <= nr < board_size and 0 <= nc < board_size and knowledge[nr][nc] == K["UNKNOWN"]:
                        chase_targets.append((nr, nc))

    if chase_targets:
        prob_map = _build_probability_map(board_size, alive_ships, knowledge, K)
        best = max(chase_targets, key=lambda p: prob_map[p[0]][p[1]])
        return ("fire", best)

    # 3) Parity sweep with probability weighting
    parity_cells = [(r, c) for r in range(board_size) for c in range(board_size)
                    if knowledge[r][c] == K["UNKNOWN"] and (r + c) % 2 == 0]

    if parity_cells:
        prob_map = _build_probability_map(board_size, alive_ships, knowledge, K)
        best = max(parity_cells, key=lambda p: prob_map[p[0]][p[1]])

        # Consider spread if ammo is critically low and we have good target
        if (my_spread_charges > 0 and total_normal_ammo < 20 and
            my_consecutive_spreads < 2 and ships_sunk_by_me < 4 and prob_map[best[0]][best[1]] > 3):
            r, c = best
            # Fire spread at high-probability 2x2 region
            if r > 0 and c > 0:
                return ("spread", (r - 1, c - 1))
            elif r > 0:
                return ("spread", (max(0, r - 1), c))
            elif c > 0:
                return ("spread", (r, max(0, c - 1)))
            else:
                return ("spread", (0, 0))

        return ("fire", best)

    # 4) Fallback: any unknown cell by probability
    unknown = [(r, c) for r in range(board_size) for c in range(board_size)
               if knowledge[r][c] == K["UNKNOWN"]]

    if unknown:
        prob_map = _build_probability_map(board_size, alive_ships, knowledge, K)
        best = max(unknown, key=lambda p: prob_map[p[0]][p[1]])
        return ("fire", best)

    return ("fire", (0, 0))
