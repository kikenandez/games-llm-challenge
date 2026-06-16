"""Battleship bot v3 — parity + probability + mine awareness."""

import random


def new_game(config: dict) -> dict:
    """Initialize per-game state."""
    return {
        "rng": random.Random(config["seed"]),
        "board_size": config["board_size"],
        "fleet": config["fleet"],
        "mine_zones": [],
    }


def _get_probability_map(board_size, fleet, knowledge, K):
    """Build probability map from current knowledge."""
    prob_map = [[0] * board_size for _ in range(board_size)]

    for r in range(board_size):
        for c in range(board_size):
            if knowledge[r][c] != K["UNKNOWN"]:
                prob_map[r][c] = 0
            else:
                count = 0
                for name, length in fleet:
                    # Horizontal
                    if c + length <= board_size:
                        valid = all(knowledge[r][c + i] != K["MISS"] and knowledge[r][c + i] != K["MINE"]
                                  for i in range(length))
                        if valid:
                            count += 1
                    # Vertical
                    if r + length <= board_size:
                        valid = all(knowledge[r + i][c] != K["MISS"] and knowledge[r + i][c] != K["MINE"]
                                  for i in range(length))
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

    my_ammo_pools = observation.get("my_ammo_pools", {})
    my_spread_charges = observation.get("my_spread_charges", 0)
    my_consecutive_spreads = observation.get("my_consecutive_spreads", 0)
    ships_sunk_by_me = observation.get("ships_sunk_by_me", 0)
    total_normal_ammo = sum(my_ammo_pools.values()) if my_ammo_pools else 77

    # Build current probability map
    prob_map = _get_probability_map(board_size, state["fleet"], knowledge, K)

    # 1) Disclosed sector (top priority)
    disclosed = [(r, c) for r in range(board_size) for c in range(board_size)
                 if knowledge[r][c] == K["DISCLOSED"]]
    if disclosed:
        return ("fire", rng.choice(disclosed))

    # 2) Chase adjacent to hits
    chase_targets = []
    for r in range(board_size):
        for c in range(board_size):
            if knowledge[r][c] == K["HIT"]:
                for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    nr, nc = r + dr, c + dc
                    if 0 <= nr < board_size and 0 <= nc < board_size and knowledge[nr][nc] == K["UNKNOWN"]:
                        chase_targets.append((nr, nc))

    if chase_targets:
        best = max(chase_targets, key=lambda p: prob_map[p[0]][p[1]])
        return ("fire", best)

    # 3) Parity sweep with probability weighting
    parity_cells = [(r, c) for r in range(board_size) for c in range(board_size)
                    if knowledge[r][c] == K["UNKNOWN"] and (r + c) % 2 == 0]

    if parity_cells:
        # Prefer high-probability parity cells
        best = max(parity_cells, key=lambda p: prob_map[p[0]][p[1]])
        return ("fire", best)

    # 4) All unknowns
    unknown = [(r, c) for r in range(board_size) for c in range(board_size)
               if knowledge[r][c] == K["UNKNOWN"]]

    if unknown:
        # Use spread if ammo is critically low and we have charges
        if (my_spread_charges > 0 and total_normal_ammo < 25 and
            my_consecutive_spreads < 2 and ships_sunk_by_me < 4):
            best = max(unknown, key=lambda p: prob_map[p[0]][p[1]])
            r, c = best
            # Return valid spread anchor
            if r > 0 and c > 0:
                return ("spread", (r - 1, c - 1))
            elif r > 0:
                return ("spread", (r - 1, 0))
            elif c > 0:
                return ("spread", (0, c - 1))
            else:
                return ("spread", (0, 0))

        best = max(unknown, key=lambda p: prob_map[p[0]][p[1]])
        return ("fire", best)

    return ("fire", (0, 0))
