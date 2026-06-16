"""Battleship bot v1 — probability map + chase + ammo awareness."""

import random
from collections import defaultdict


def new_game(config: dict) -> dict:
    """Initialize per-game state."""
    board_size = config["board_size"]
    fleet = config["fleet"]

    # Build ship info: name -> length
    ships_info = {name: length for name, length in fleet}

    # Probability map: cell (r,c) -> count of ways ships could be there
    prob_map = [[0] * board_size for _ in range(board_size)]

    # Initialize probability map with all possible placements
    for r in range(board_size):
        for c in range(board_size):
            count = 0
            # Check horizontal placements
            for name, length in fleet:
                if c + length <= board_size:
                    count += 1
            # Check vertical placements
            for name, length in fleet:
                if r + length <= board_size:
                    count += 1
            prob_map[r][c] = count

    return {
        "rng": random.Random(config["seed"]),
        "board_size": board_size,
        "fleet": fleet,
        "ships_info": ships_info,
        "prob_map": prob_map,
        "last_hit": None,
        "hit_streak": [],
    }


def move(state: dict, observation: dict) -> tuple:
    """Return action: fire, spread, or relocate."""
    rng = state["rng"]
    board_size = observation["board_size"]
    knowledge = observation["my_attack_knowledge"]
    K = observation["constants"]

    # Rule v2 awareness
    my_ammo_pools = observation.get("my_ammo_pools", {})
    my_spread_charges = observation.get("my_spread_charges", 0)
    my_consecutive_spreads = observation.get("my_consecutive_spreads", 0)

    # Calculate remaining normal ammo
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

    # 2) Check if we should relocate submarine
    can_relocate = observation.get("can_relocate_submarine", False)
    if can_relocate:
        my_board = observation["my_board"]
        sub = my_board["ships"].get("Submarine")
        if sub and not sub["sunk"]:
            # Only relocate if we're in danger (opponent closing in)
            # For simplicity, skip relocation in v1
            pass

    # 3) Chase mode: extend hit streaks (orthogonal to hits)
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
        # Choose target by probability (favor high-probability cells)
        best = max(targets, key=lambda pos: state["prob_map"][pos[0]][pos[1]])
        return ("fire", best)

    # 4) Probability-based fire: target highest-probability unknown cells
    unknown = [
        (r, c)
        for r in range(board_size)
        for c in range(board_size)
        if knowledge[r][c] == K["UNKNOWN"]
    ]

    if unknown:
        # Use spreads strategically if ammo is tight
        if my_spread_charges > 0 and total_normal_ammo < 20 and my_consecutive_spreads < 2:
            # Fire a spread into a high-probability region
            best_cell = max(unknown, key=lambda pos: state["prob_map"][pos[0]][pos[1]])
            return ("spread", best_cell)

        # Fire normal missile at highest probability cell
        best_cell = max(unknown, key=lambda pos: state["prob_map"][pos[0]][pos[1]])
        return ("fire", best_cell)

    # 5) Fallback: random unknown or first available
    return ("fire", (0, 0))
