"""Battleship bot v5 — hit-streak prediction + better submarine tracking."""

import random


def setup_fleet(state, board_size, fleet, mine_count):
    """Defensive placement with mines guarding likely approach routes."""
    return {
        "ships": {
            "Carrier":    {"start": (0, 0), "horizontal": False},  # top-left edge
            "Battleship": {"start": (2, 8), "horizontal": False},  # right side interior
            "Cruiser":    {"start": (8, 1), "horizontal": True},   # bottom-left
            "Destroyer":  {"start": (5, 9), "horizontal": False},  # right edge
            "Submarine":  {"start": (4, 4), "horizontal": True},   # center for relocation
        },
        "mines": [(2, 5), (7, 8)],
    }


def new_game(config: dict) -> dict:
    """Initialize per-game state."""
    return {
        "rng": random.Random(config["seed"]),
        "config_seed": config["seed"],
        "board_size": config["board_size"],
        "fleet": config["fleet"],
        "sunk_ships": set(),
    }


def _get_alive_ships(fleet, sunk_ships):
    """Return list of (name, length) for alive ships."""
    return [(name, length) for name, length in fleet if name not in sunk_ships]


def _find_hit_streaks(knowledge, K, board_size):
    """Find all contiguous hit streaks (horizontal and vertical)."""
    visited = [[False] * board_size for _ in range(board_size)]
    streaks = []

    for r in range(board_size):
        for c in range(board_size):
            if knowledge[r][c] == K["HIT"] and not visited[r][c]:
                # Horizontal streak
                if c + 1 < board_size and knowledge[r][c + 1] == K["HIT"]:
                    cells = [(r, c)]
                    cc = c + 1
                    while cc < board_size and knowledge[r][cc] == K["HIT"] and not visited[r][cc]:
                        cells.append((r, cc))
                        visited[r][cc] = True
                        cc += 1
                    visited[r][c] = True
                    streaks.append(("H", cells))
                # Vertical streak
                elif r + 1 < board_size and knowledge[r + 1][c] == K["HIT"]:
                    cells = [(r, c)]
                    rr = r + 1
                    while rr < board_size and knowledge[rr][c] == K["HIT"] and not visited[rr][c]:
                        cells.append((rr, c))
                        visited[rr][c] = True
                        rr += 1
                    visited[r][c] = True
                    streaks.append(("V", cells))
                # Isolated hit
                else:
                    visited[r][c] = True
                    streaks.append(("?", [(r, c)]))

    return streaks


def _build_probability_map(board_size, alive_ships, knowledge, K, streaks):
    """Probability map accounting for hit streaks and mine density."""
    prob_map = [[0.0] * board_size for _ in range(board_size)]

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
                        # Boost if covers a hit-streak endpoint
                        boost = 1.0
                        for ori, cells in streaks:
                            if ori == "H" and all(c + i in [cell[1] for cell in cells] or
                                                 knowledge[r][c + i] != K["HIT"] for i in range(length)):
                                boost = 3.0
                        if valid:
                            count += boost
                    # Vertical placement
                    if r + length <= board_size:
                        valid = all(knowledge[r + i][c] not in (K["MISS"], K["MINE"]) for i in range(length))
                        boost = 1.0
                        for ori, cells in streaks:
                            if ori == "V" and all(r + i in [cell[0] for cell in cells] or
                                                 knowledge[r + i][c] != K["HIT"] for i in range(length)):
                                boost = 3.0
                        if valid:
                            count += boost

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

    # Update sunk ships
    my_board = observation.get("my_board", {})
    ships = my_board.get("ships", {})
    for name, ship_data in ships.items():
        if ship_data.get("sunk", False):
            state["sunk_ships"].add(name)

    alive_ships = _get_alive_ships(observation["fleet_spec"], state["sunk_ships"])
    streaks = _find_hit_streaks(knowledge, K, board_size)

    # 1) Disclosed sectors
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
        prob_map = _build_probability_map(board_size, alive_ships, knowledge, K, streaks)
        best = max(chase_targets, key=lambda p: prob_map[p[0]][p[1]])
        return ("fire", best)

    # 3) Parity sweep
    parity_cells = [(r, c) for r in range(board_size) for c in range(board_size)
                    if knowledge[r][c] == K["UNKNOWN"] and (r + c) % 2 == 0]

    if parity_cells:
        prob_map = _build_probability_map(board_size, alive_ships, knowledge, K, streaks)
        best = max(parity_cells, key=lambda p: prob_map[p[0]][p[1]])

        # Use spreads very conservatively (only if truly critical and high-confidence)
        if (my_spread_charges > 0 and total_normal_ammo < 15 and
            my_consecutive_spreads < 2 and ships_sunk_by_me < 4):
            hp = prob_map[best[0]][best[1]]
            if hp > 4:  # Only spread if very high-probability region
                r, c = best
                if r > 0 and c > 0:
                    return ("spread", (r - 1, c - 1))

        return ("fire", best)

    # 4) Fallback
    unknown = [(r, c) for r in range(board_size) for c in range(board_size)
               if knowledge[r][c] == K["UNKNOWN"]]

    if unknown:
        prob_map = _build_probability_map(board_size, alive_ships, knowledge, K, streaks)
        best = max(unknown, key=lambda p: prob_map[p[0]][p[1]])
        return ("fire", best)

    return ("fire", (0, 0))
