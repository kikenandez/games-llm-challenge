"""Battleship bot v2 — dynamic probability map + aggressive spread usage."""

import random


def new_game(config: dict) -> dict:
    """Initialize per-game state."""
    board_size = config["board_size"]
    fleet = config["fleet"]

    return {
        "rng": random.Random(config["seed"]),
        "board_size": board_size,
        "fleet": fleet,
        "shot_history": set(),
    }


def _update_probability_map(prob_map, board_size, fleet, knowledge, K):
    """Update probability map based on current game knowledge."""
    for r in range(board_size):
        for c in range(board_size):
            # Unknown cells have baseline probability
            if knowledge[r][c] != K["UNKNOWN"]:
                prob_map[r][c] = 0
            else:
                # Count compatible ship placements at this cell
                count = 0
                for name, length in fleet:
                    # Horizontal placement
                    if c + length <= board_size:
                        valid = True
                        for i in range(length):
                            if knowledge[r][c + i] == K["MISS"] or knowledge[r][c + i] == K["MINE"]:
                                valid = False
                                break
                        if valid:
                            count += 1
                    # Vertical placement
                    if r + length <= board_size:
                        valid = True
                        for i in range(length):
                            if knowledge[r + i][c] == K["MISS"] or knowledge[r + i][c] == K["MINE"]:
                                valid = False
                                break
                        if valid:
                            count += 1
                prob_map[r][c] = count


def move(state: dict, observation: dict) -> tuple:
    """Return action: fire, spread, or relocate."""
    rng = state["rng"]
    board_size = observation["board_size"]
    knowledge = observation["my_attack_knowledge"]
    K = observation["constants"]

    # Build probability map from current game state
    prob_map = [[0] * board_size for _ in range(board_size)]
    _update_probability_map(prob_map, board_size, state["fleet"], knowledge, K)

    # Rule v2 awareness
    my_ammo_pools = observation.get("my_ammo_pools", {})
    my_spread_charges = observation.get("my_spread_charges", 0)
    my_consecutive_spreads = observation.get("my_consecutive_spreads", 0)
    ships_sunk_by_me = observation.get("ships_sunk_by_me", 0)

    total_normal_ammo = sum(my_ammo_pools.values()) if my_ammo_pools else 77

    # 1) Disclosed sector follow-up (highest priority)
    disclosed = [
        (r, c)
        for r in range(board_size)
        for c in range(board_size)
        if knowledge[r][c] == K["DISCLOSED"]
    ]
    if disclosed:
        return ("fire", rng.choice(disclosed))

    # 2) Chase mode: extend hit streaks
    targets = []
    for r in range(board_size):
        for c in range(board_size):
            if knowledge[r][c] != K["HIT"]:
                continue
            for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                nr, nc = r + dr, c + dc
                if 0 <= nr < board_size and 0 <= nc < board_size and knowledge[nr][nc] == K["UNKNOWN"]:
                    targets.append((nr, nc))

    if targets:
        # Choose target by probability
        best = max(targets, key=lambda pos: prob_map[pos[0]][pos[1]])
        return ("fire", best)

    # 3) Get all unknown cells
    unknown = [
        (r, c)
        for r in range(board_size)
        for c in range(board_size)
        if knowledge[r][c] == K["UNKNOWN"]
    ]

    if not unknown:
        return ("fire", (0, 0))

    # 4) Ammo strategy: use spreads aggressively if low on ammo and spreading won't cause consecutive-penalty
    if (my_spread_charges > 0 and total_normal_ammo < 30 and
        my_consecutive_spreads < 2 and ships_sunk_by_me < 4):
        # Fire a spread into highest-probability region
        best_cell = max(unknown, key=lambda pos: prob_map[pos[0]][pos[1]])
        r, c = best_cell
        # Anchor spread at top-left valid position
        if c > 0 and r > 0:
            return ("spread", (r - 1, c - 1))
        elif c > 0:
            return ("spread", (max(0, r - 1), c - 1))
        elif r > 0:
            return ("spread", (r - 1, max(0, c - 1)))
        else:
            return ("spread", best_cell)

    # 5) Fire normal missile at highest probability unknown cell
    best_cell = max(unknown, key=lambda pos: prob_map[pos[0]][pos[1]])
    return ("fire", best_cell)
