"""Battleship: Mines & Submarines.

Controls:
  1 / 2 / 3 : choose Human vs Human, Human vs Computer, Computer vs Computer
  Mouse     : place ships, mines, fire shots, press buttons
  R         : rotate ship/submarine placement; restart from game over
  Enter     : continue handoff screens; return to menu from game over
  M         : toggle mute
  Esc       : quit

The pure rule model lives first, followed by computer/human controllers and a
small Pygame interface.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import io
import math
import os
import random
import struct
import time
from typing import Optional
import wave

import pygame

try:
    import imageio.v2 as imageio  # type: ignore
    HAS_IMAGEIO = True
except ImportError:
    imageio = None  # type: ignore
    HAS_IMAGEIO = False


BOARD_SIZE = 10
MINE_COUNT = 2
FLEET_SPEC = [
    ("Carrier", 5),
    ("Battleship", 4),
    ("Cruiser", 3),
    ("Destroyer", 2),
    ("Submarine", 3),
]
SHIP_SCORES = {
    "Carrier": 50,
    "Battleship": 40,
    "Cruiser": 30,
    "Submarine": 30,
    "Destroyer": 20,
}
START_SCORE = 40
MISS_PENALTY = 2
MINE_PENALTY = 3
HIT_SCORE = 5
ACE_SINK_BONUS = 20

# --- Depth-4 ComputerController version ---
# Bumped every time the depth-4 algorithm is upgraded. Surfaces in the
# result block (depth_4_version row) so prior --depth 4 runs can be told
# apart. See .claude/skills/battleship-ratchet.md for the upgrade workflow.
DEPTH4_VERSION = "4.2"

# --- Depth-5 ComputerController version ---
# Depth-5 is the live ratchet tier. It reuses depth-4's firing engine but
# replaces the fixed _DEPTH4_LAYOUTS table with full-space randomized
# placement, closing the white-box layout-prediction exploit that let bots
# mirror the 4-entry table and hit every ship cell. Surfaces in the result
# block (depth_5_version row). See .claude/skills/ for the upgrade workflow.
DEPTH5_VERSION = "5.0"

# --- Submarine spread missile ---
SPREAD_CHARGES = 3
SPREAD_REVEAL_THRESHOLD = 2   # 2 consecutive spreads triggers the 3x3 sub reveal
# Composite spread scoring: outcome -> delta
SPREAD_SCORE_BY_HITS = {0: -5, 1: 5, 2: 10, 3: 20, 4: 40}
SPREAD_SCORE_MINE_NO_HIT = -10
SPREAD_SCORE_MINE_WITH_HIT = 0
SPREAD_SCORE_TWO_MINES = -30

# --- Rules ---
# rule v1: classic (no ammo limit; default for backward compatibility).
# rule v2: per-ship ammo. Each player starts with the per-ship pool below
# (77 normal + 3 special). When a ship sinks, its unused normal pool is
# forfeit. Spread missiles draw from the existing 3 spread_charges (special
# pool) — those forfeit with the sub. When a player has zero ammo (normal
# pools all empty AND no spread charges) the player loses that game.
RULE_ALLOCATIONS = {
    "v1": None,
    "v2": {
        "Carrier": 23,
        "Battleship": 19,
        "Cruiser": 16,
        "Destroyer": 9,
        "Submarine": 10,
    },
}

WATER = None
UNKNOWN = "unknown"
MISS = "miss"
HIT = "hit"
SUNK = "sunk"
MINE = "mine"
DISCLOSED = "disclosed"
SUB_REVEAL = "sub_reveal"  # 3x3 reveal of opponent's submarine after spread overuse

WIDTH, HEIGHT = 1180, 760
FPS = 60

# --- Arcade neon palette ---
BLACK   = (6, 6, 12)
WHITE   = (240, 240, 248)
CYAN    = (80, 230, 240)
GREEN   = (60, 240, 110)
YELLOW  = (240, 220, 80)
ORANGE  = (255, 160, 60)
RED     = (240, 70, 90)
MAGENTA = (220, 90, 220)
GRID    = (40, 50, 70)

# --- Role mapping ---
COL_BG = BLACK
COL_PANEL = (12, 14, 28)
COL_PANEL_HI = (24, 28, 56)
COL_GRID = GRID
COL_WATER = (10, 14, 28)
COL_WATER_DARK = (6, 8, 18)
COL_SHIP = CYAN
COL_SHIP_HI = (170, 250, 255)
COL_SUBMARINE = MAGENTA
COL_SUBMARINE_HI = (255, 180, 255)
COL_HIT = RED
COL_MISS = WHITE
COL_MINE = YELLOW
COL_SUNK = (90, 10, 24)
COL_VALID = GREEN
COL_INVALID = RED
COL_TEXT = WHITE
COL_DIM = (110, 120, 150)
COL_ACCENT = CYAN
COL_BUTTON = (16, 22, 44)
COL_BUTTON_HOVER = (32, 56, 96)
COL_SCAN = (0, 0, 0, 38)


Coord = tuple[int, int]


@dataclass
class Cell:
    ship_id: Optional[str] = None
    has_mine: bool = False
    was_fired_on: bool = False
    result: Optional[str] = None


@dataclass
class Ship:
    name: str
    length: int
    cells: list[Coord] = field(default_factory=list)
    hit_cells: set[Coord] = field(default_factory=set)
    is_submarine: bool = False
    relocated: bool = False

    def is_sunk(self) -> bool:
        return len(self.hit_cells) >= self.length

    def is_damaged(self) -> bool:
        return bool(self.hit_cells)


@dataclass
class FireResult:
    coord: Coord
    outcome: str
    ship_name: Optional[str] = None
    sunk_ship: Optional[str] = None
    disclosed_sector: Optional[list[Coord]] = None
    invalid: bool = False

    def log_text(self) -> str:
        prefix = coord_to_label(self.coord)
        if self.invalid:
            return f"{prefix} invalid"
        if self.outcome == MISS:
            return f"{prefix} miss"
        if self.outcome == MINE:
            if not self.disclosed_sector:
                suffix = ", defender gets no sector"
            else:
                suffix = f", defender gets sector {sector_label(self.disclosed_sector)}"
            return f"{prefix} mine{suffix}"
        if self.outcome == HIT:
            if self.sunk_ship:
                return f"{prefix} hit, {self.sunk_ship.lower()} sunk"
            return f"{prefix} hit"
        return f"{prefix} {self.outcome}"


@dataclass
class SpreadResult:
    top_left: Coord
    cells: list[Coord] = field(default_factory=list)
    cell_results: list[FireResult] = field(default_factory=list)
    hits: int = 0
    mines: int = 0
    sunk_ships: list[str] = field(default_factory=list)
    score_delta: int = 0
    revealed_self: bool = False
    invalid: bool = False
    reason: Optional[str] = None

    def log_text(self) -> str:
        anchor = coord_to_label(self.top_left)
        if self.invalid:
            return f"spread @ {anchor} invalid ({self.reason})"
        bits = [f"spread @ {anchor}", f"{self.hits}H/{self.mines}M"]
        if self.sunk_ships:
            bits.append("sunk " + ", ".join(s.lower() for s in self.sunk_ships))
        sign = "+" if self.score_delta >= 0 else ""
        bits.append(f"{sign}{self.score_delta}")
        if self.revealed_self:
            bits.append("(sub revealed)")
        return " | ".join(bits)


@dataclass
class PlayerStats:
    score: int = START_SCORE
    missiles_used: int = 0
    hits: int = 0
    misses: int = 0
    mines_hit: int = 0
    ships_sunk: int = 0
    ace_hits: int = 0
    spreads_fired: int = 0
    current_streak_ship: Optional[str] = None
    current_streak_cells: list[Coord] = field(default_factory=list)

    def hit_rate(self) -> float:
        if self.missiles_used == 0:
            return 0.0
        return 100.0 * self.hits / self.missiles_used

    def reset_streak(self) -> None:
        self.current_streak_ship = None
        self.current_streak_cells.clear()


def clear_temporary_disclosures(knowledge: list[list[str]]) -> None:
    for r in range(BOARD_SIZE):
        for c in range(BOARD_SIZE):
            if knowledge[r][c] == DISCLOSED:
                knowledge[r][c] = UNKNOWN


class Board:
    def __init__(self) -> None:
        self.grid = [[Cell() for _ in range(BOARD_SIZE)] for _ in range(BOARD_SIZE)]
        self.ships: dict[str, Ship] = {
            name: Ship(name=name, length=length, is_submarine=(name == "Submarine"))
            for name, length in FLEET_SPEC
        }

    def in_bounds(self, r: int, c: int) -> bool:
        return 0 <= r < BOARD_SIZE and 0 <= c < BOARD_SIZE

    def cells_for(self, start: Coord, length: int, horizontal: bool) -> list[Coord]:
        r, c = start
        cells = []
        for i in range(length):
            rr = r if horizontal else r + i
            cc = c + i if horizontal else c
            cells.append((rr, cc))
        return cells

    def can_place_ship(
        self,
        ship_name: str,
        start: Coord,
        horizontal: bool,
        ignore_ship: Optional[str] = None,
    ) -> bool:
        ship = self.ships[ship_name]
        cells = self.cells_for(start, ship.length, horizontal)
        for r, c in cells:
            if not self.in_bounds(r, c):
                return False
            occupant = self.grid[r][c].ship_id
            if occupant is not None and occupant != ignore_ship:
                return False
        return True

    def place_ship(self, ship_name: str, start: Coord, horizontal: bool) -> bool:
        if not self.can_place_ship(ship_name, start, horizontal):
            return False
        ship = self.ships[ship_name]
        for r, c in ship.cells:
            if self.grid[r][c].ship_id == ship_name:
                self.grid[r][c].ship_id = None
        ship.cells = self.cells_for(start, ship.length, horizontal)
        ship.hit_cells.clear()
        for r, c in ship.cells:
            self.grid[r][c].ship_id = ship_name
        return True

    def can_place_mine(self, coord: Coord) -> bool:
        r, c = coord
        if not self.in_bounds(r, c):
            return False
        cell = self.grid[r][c]
        if cell.ship_id is not None or cell.has_mine:
            return False
        for nr, nc in neighbors4(coord):
            if self.in_bounds(nr, nc) and self.grid[nr][nc].has_mine:
                return False
        return True

    def place_mine(self, coord: Coord) -> bool:
        if not self.can_place_mine(coord):
            return False
        r, c = coord
        self.grid[r][c].has_mine = True
        return True

    def fire_at(self, coord: Coord) -> FireResult:
        r, c = coord
        if not self.in_bounds(r, c) or self.grid[r][c].was_fired_on:
            return FireResult(coord, "invalid", invalid=True)

        cell = self.grid[r][c]
        cell.was_fired_on = True

        if cell.has_mine:
            cell.has_mine = False
            cell.result = MINE
            return FireResult(coord=coord, outcome=MINE)

        if cell.ship_id is None:
            cell.result = MISS
            return FireResult(coord=coord, outcome=MISS)

        ship = self.ships[cell.ship_id]
        ship.hit_cells.add(coord)
        cell.result = HIT
        sunk = ship.name if ship.is_sunk() else None
        if sunk:
            for sr, sc in ship.cells:
                if self.grid[sr][sc].was_fired_on:
                    self.grid[sr][sc].result = SUNK
        return FireResult(coord=coord, outcome=HIT, ship_name=ship.name, sunk_ship=sunk)

    def can_relocate_submarine(self) -> bool:
        sub = self.ships["Submarine"]
        return sub.cells and not sub.relocated and not sub.hit_cells and not sub.is_sunk()

    def can_relocate_submarine_to(self, start: Coord, horizontal: bool) -> bool:
        if not self.can_relocate_submarine():
            return False
        sub = self.ships["Submarine"]
        new_cells = self.cells_for(start, sub.length, horizontal)
        if set(new_cells) == set(sub.cells):
            return False
        for r, c in new_cells:
            if not self.in_bounds(r, c):
                return False
            cell = self.grid[r][c]
            if cell.was_fired_on or cell.has_mine:
                return False
            if cell.ship_id is not None and cell.ship_id != "Submarine":
                return False
        return True

    def relocate_submarine(self, start: Coord, horizontal: bool) -> bool:
        if not self.can_relocate_submarine_to(start, horizontal):
            return False
        sub = self.ships["Submarine"]
        for r, c in sub.cells:
            if self.grid[r][c].ship_id == "Submarine":
                self.grid[r][c].ship_id = None
        sub.cells = self.cells_for(start, sub.length, horizontal)
        for r, c in sub.cells:
            self.grid[r][c].ship_id = "Submarine"
        sub.relocated = True
        return True

    def disclose_ship_sector(
        self, knowledge: list[list[str]], rng: random.Random
    ) -> Optional[list[Coord]]:
        candidates: list[tuple[int, int, list[Coord]]] = []
        for r in range(BOARD_SIZE - 1):
            for c in range(BOARD_SIZE - 1):
                sector = [(r, c), (r, c + 1), (r + 1, c), (r + 1, c + 1)]
                if not any(knowledge[sr][sc] == UNKNOWN for sr, sc in sector):
                    continue
                possible_hits = []
                sub_cells = 0
                for sr, sc in sector:
                    cell = self.grid[sr][sc]
                    if cell.was_fired_on or knowledge[sr][sc] != UNKNOWN or cell.ship_id is None:
                        continue
                    ship = self.ships[cell.ship_id]
                    if ship.is_sunk():
                        continue
                    possible_hits.append((sr, sc))
                    if ship.is_submarine and not ship.relocated:
                        sub_cells += 1
                if not possible_hits:
                    continue
                # Prefer sectors with exactly one eligible ship cell, so the clue
                # is useful but still asks the attacker to gamble inside the 2x2.
                extra_hits = abs(len(possible_hits) - 1)
                candidates.append((extra_hits, sub_cells, sector))
        if not candidates:
            return None
        best = min((extra_hits, sub_cells) for extra_hits, sub_cells, _sector in candidates)
        options = [sector for extra_hits, sub_cells, sector in candidates if (extra_hits, sub_cells) == best]
        return rng.choice(options)

    def clear_disclosed_sectors_touching(self, knowledge: list[list[str]], old_cells: list[Coord]) -> None:
        old = set(old_cells)
        for r in range(BOARD_SIZE):
            for c in range(BOARD_SIZE):
                if knowledge[r][c] != DISCLOSED:
                    continue
                touches_old_sub = any((abs(r - sr) <= 1 and abs(c - sc) <= 1) for sr, sc in old)
                if touches_old_sub:
                    knowledge[r][c] = UNKNOWN

    def all_ships_sunk(self) -> bool:
        return all(ship.cells and ship.is_sunk() for ship in self.ships.values())

    def random_place_fleet(self, rng: random.Random) -> None:
        for name, _length in FLEET_SPEC:
            placed = False
            for _ in range(2000):
                if self.place_ship(
                    name,
                    (rng.randrange(BOARD_SIZE), rng.randrange(BOARD_SIZE)),
                    bool(rng.randrange(2)),
                ):
                    placed = True
                    break
            if not placed:
                raise RuntimeError(f"could not place {name}")

    def random_place_mines(self, rng: random.Random, count: int = MINE_COUNT) -> None:
        placed = 0
        for _ in range(3000):
            if placed >= count:
                return
            r = rng.randrange(1, BOARD_SIZE - 1)
            c = rng.randrange(1, BOARD_SIZE - 1)
            if rng.random() < 0.18:
                r = rng.randrange(BOARD_SIZE)
                c = rng.randrange(BOARD_SIZE)
            if self.place_mine((r, c)):
                placed += 1
        raise RuntimeError("could not place mines")

    def legal_fire_cells(self) -> list[Coord]:
        return [
            (r, c)
            for r in range(BOARD_SIZE)
            for c in range(BOARD_SIZE)
            if not self.grid[r][c].was_fired_on
        ]

    def submarine_danger(self) -> int:
        sub = self.ships["Submarine"]
        danger = 0
        for sr, sc in sub.cells:
            for r in range(max(0, sr - 2), min(BOARD_SIZE, sr + 3)):
                for c in range(max(0, sc - 2), min(BOARD_SIZE, sc + 3)):
                    dist = abs(sr - r) + abs(sc - c)
                    if 0 < dist <= 2 and self.grid[r][c].was_fired_on:
                        danger += 3 - dist
        return danger


@dataclass
class PlayerState:
    name: str
    is_human: bool
    board: Board = field(default_factory=Board)
    stats: PlayerStats = field(default_factory=PlayerStats)
    attack_knowledge: list[list[str]] = field(
        default_factory=lambda: [[UNKNOWN for _ in range(BOARD_SIZE)] for _ in range(BOARD_SIZE)]
    )
    controller: Optional["BaseController"] = None
    setup_ship_index: int = 0
    setup_mines_placed: int = 0
    spread_charges: int = SPREAD_CHARGES
    consecutive_spreads: int = 0
    sub_disclosed_pending: bool = False  # True between firing 2nd spread and opponent's next action
    # Rule v2: per-ship normal-missile pools. Empty dict means rule disabled.
    ammo_pools: dict = field(default_factory=dict)
    ammo_lost: int = 0  # cumulative normal ammo forfeit by ship sinks (rule v2 stat)

    def setup_complete(self) -> bool:
        return self.setup_ship_index >= len(FLEET_SPEC) and self.setup_mines_placed >= MINE_COUNT

    def has_ammo(self) -> bool:
        """True if rule v2 is inactive, or any normal pool / spread charge remains."""
        if not self.ammo_pools:
            return True
        if self.spread_charges > 0:
            return True
        return any(v > 0 for v in self.ammo_pools.values())

    def consume_normal_ammo(self) -> Optional[str]:
        """Deduct 1 from the biggest non-empty normal pool. Returns the ship
        name drained, or None if no normal ammo. No-op when rule disabled
        (ammo_pools empty)."""
        if not self.ammo_pools:
            return None
        best_name = None
        best_val = 0
        for name, val in self.ammo_pools.items():
            if val > best_val:
                best_val = val
                best_name = name
        if best_name is None:
            return ""  # signals exhausted (empty string vs None)
        self.ammo_pools[best_name] -= 1
        return best_name

    def forfeit_ship_ammo(self, ship_name: str) -> int:
        """Called when our ship `ship_name` sinks. Forfeits its unused normal
        pool. Sub also forfeits its remaining spread charges. Returns total
        normal ammo forfeit (for stats)."""
        if not self.ammo_pools:
            return 0
        lost = self.ammo_pools.get(ship_name, 0)
        self.ammo_pools[ship_name] = 0
        self.ammo_lost += lost
        if ship_name == "Submarine":
            # spread charges go with the sub anyway, but make it explicit
            self.spread_charges = 0
        return lost


class GameState:
    def __init__(self, mode: str, seed: Optional[int] = None, opp_depth: int = 3) -> None:
        if mode == "hvh":
            p1_human, p2_human = True, True
            names = ("Admiral 1", "Admiral 2")
        elif mode == "hvc":
            p1_human, p2_human = True, False
            names = ("Human", "Computer")
        else:
            p1_human, p2_human = False, False
            names = ("Computer A", "Computer B")

        self.rng = random.Random(seed)
        self.players = [
            PlayerState(names[0], p1_human),
            PlayerState(names[1], p2_human),
        ]
        for player in self.players:
            if player.is_human:
                player.controller = HumanController()
            else:
                sub_seed = self.rng.randrange(1 << 30)
                player.controller = ComputerController(seed=sub_seed, depth=opp_depth)
        self.current = 0
        self.winner: Optional[int] = None
        self.log: list[str] = []
        self.mode = mode

    def attacker(self) -> PlayerState:
        return self.players[self.current]

    def defender(self) -> PlayerState:
        return self.players[1 - self.current]

    def apply_fire(self, coord: Coord, advance_turn: bool = True) -> FireResult:
        attacker = self.attacker()
        defender = self.defender()
        # Rule v2: charge a normal-missile from biggest pool first. If exhausted,
        # the fire fails as out_of_ammo and the attacker loses the game.
        if attacker.ammo_pools:
            drained = attacker.consume_normal_ammo()
            if drained is None or drained == "":
                self.winner = 1 - self.current
                self.log_event(f"{attacker.name}: out of normal ammo")
                self.log_event(f"{self.players[self.winner].name} wins (ammo)")
                return FireResult(coord=coord, outcome="no_ammo", invalid=True)
        pre_defender_sub_hits = set(defender.board.ships["Submarine"].hit_cells)
        result = defender.board.fire_at(coord)
        if result.invalid:
            return result

        attacker.consecutive_spreads = 0
        stats = attacker.stats
        stats.missiles_used += 1
        r, c = coord
        if result.outcome == MISS:
            attacker.attack_knowledge[r][c] = MISS
            stats.misses += 1
            stats.score -= MISS_PENALTY
            stats.reset_streak()
        elif result.outcome == MINE:
            attacker.attack_knowledge[r][c] = MINE
            stats.mines_hit += 1
            stats.score -= MINE_PENALTY
            stats.reset_streak()
            sector = attacker.board.disclose_ship_sector(defender.attack_knowledge, self.rng)
            result.disclosed_sector = sector
            if sector is not None:
                for dr, dc in sector:
                    if defender.attack_knowledge[dr][dc] == UNKNOWN:
                        defender.attack_knowledge[dr][dc] = DISCLOSED
        elif result.outcome == HIT:
            attacker.attack_knowledge[r][c] = HIT
            stats.hits += 1
            stats.score += HIT_SCORE
            if stats.current_streak_ship == result.ship_name:
                stats.current_streak_cells.append(coord)
            else:
                stats.current_streak_ship = result.ship_name
                stats.current_streak_cells = [coord]
            if result.sunk_ship:
                ship = defender.board.ships[result.sunk_ship]
                for sr, sc in ship.cells:
                    if attacker.attack_knowledge[sr][sc] == HIT:
                        attacker.attack_knowledge[sr][sc] = SUNK
                stats.ships_sunk += 1
                stats.score += SHIP_SCORES.get(result.sunk_ship, 25)
                # Rule v2: defender forfeits unused ammo of the just-sunk ship
                if defender.ammo_pools:
                    forfeit = defender.forfeit_ship_ammo(result.sunk_ship)
                    if forfeit:
                        self.log_event(
                            f"{defender.name}: forfeits {forfeit} ammo with {result.sunk_ship}"
                        )
                if (
                    stats.current_streak_ship == result.sunk_ship
                    and len(set(stats.current_streak_cells)) == ship.length
                ):
                    stats.ace_hits += 1
                    stats.score += ACE_SINK_BONUS
                    self.log_event(f"{attacker.name}: ace sink bonus +{ACE_SINK_BONUS}")
                stats.reset_streak()

        clear_temporary_disclosures(attacker.attack_knowledge)
        self._resolve_pending_reveal(attacker, defender, pre_defender_sub_hits)

        self.log_event(f"{attacker.name}: {result.log_text()}")
        if defender.board.all_ships_sunk():
            self.winner = self.current
            self.log_event(f"{attacker.name} wins")
        elif stats.score <= 0:
            self.winner = 1 - self.current
            self.log_event(f"{attacker.name} ran out of command score")
            self.log_event(f"{self.players[self.winner].name} wins")
        elif attacker.ammo_pools and not attacker.has_ammo():
            self.winner = 1 - self.current
            self.log_event(f"{attacker.name}: out of ammo")
            self.log_event(f"{self.players[self.winner].name} wins (ammo)")
        elif advance_turn:
            self.current = 1 - self.current
        return result

    def apply_spread(self, top_left: Coord, advance_turn: bool = True) -> SpreadResult:
        attacker = self.attacker()
        defender = self.defender()
        # Validation
        if not spread_in_bounds(top_left):
            return SpreadResult(top_left=top_left, invalid=True, reason="out of bounds")
        if attacker.spread_charges <= 0:
            return SpreadResult(top_left=top_left, invalid=True, reason="no spread charges left")
        attacker_sub = attacker.board.ships["Submarine"]
        if attacker_sub.is_sunk() or not attacker_sub.cells:
            return SpreadResult(top_left=top_left, invalid=True, reason="submarine unavailable")
        cells = spread_cells(top_left)
        if all(defender.board.grid[r][c].was_fired_on for (r, c) in cells):
            return SpreadResult(top_left=top_left, invalid=True, reason="all 4 cells already fired")

        pre_defender_sub_hits = set(defender.board.ships["Submarine"].hit_cells)

        # Resolve each cell (skip already-fired cells)
        cell_results: list[FireResult] = []
        hits = 0
        mines = 0
        misses = 0
        sunk_ships: list[str] = []
        for cell in cells:
            r, c = cell
            if defender.board.grid[r][c].was_fired_on:
                cell_results.append(FireResult(coord=cell, outcome="skipped", invalid=True))
                continue
            cr = defender.board.fire_at(cell)
            cell_results.append(cr)
            if cr.invalid:
                continue
            if cr.outcome == HIT:
                hits += 1
                if cr.sunk_ship:
                    sunk_ships.append(cr.sunk_ship)
            elif cr.outcome == MINE:
                mines += 1
            elif cr.outcome == MISS:
                misses += 1

        # Update attacker's knowledge per cell
        for cell, cr in zip(cells, cell_results):
            if cr.invalid:
                continue
            r, c = cell
            if cr.outcome == MISS:
                attacker.attack_knowledge[r][c] = MISS
            elif cr.outcome == HIT:
                attacker.attack_knowledge[r][c] = HIT
            elif cr.outcome == MINE:
                attacker.attack_knowledge[r][c] = MINE
        # Mark SUNK on sunk ships
        for name in sunk_ships:
            ship = defender.board.ships[name]
            for sr, sc in ship.cells:
                if attacker.attack_knowledge[sr][sc] == HIT:
                    attacker.attack_knowledge[sr][sc] = SUNK
            # Rule v2: defender forfeits unused ammo of the just-sunk ship
            if defender.ammo_pools:
                forfeit = defender.forfeit_ship_ammo(name)
                if forfeit:
                    self.log_event(
                        f"{defender.name}: forfeits {forfeit} ammo with {name}"
                    )

        # Composite scoring
        if mines >= 2:
            delta = SPREAD_SCORE_TWO_MINES
        elif mines == 1 and hits == 0:
            delta = SPREAD_SCORE_MINE_NO_HIT
        elif mines == 1:
            delta = SPREAD_SCORE_MINE_WITH_HIT
        else:
            delta = SPREAD_SCORE_BY_HITS.get(hits, 0)
        # Sink bonuses only if no mine in spread
        if mines == 0 and sunk_ships:
            for name in sunk_ships:
                delta += SHIP_SCORES.get(name, 25)

        stats = attacker.stats
        stats.score += delta
        stats.spreads_fired += 1
        stats.hits += hits
        stats.mines_hit += mines
        stats.misses += misses
        stats.ships_sunk += len(sunk_ships)
        stats.missiles_used += 1
        stats.reset_streak()

        attacker.spread_charges -= 1
        attacker.consecutive_spreads += 1

        revealed = False
        if attacker.consecutive_spreads >= SPREAD_REVEAL_THRESHOLD:
            sub = attacker.board.ships["Submarine"]
            if sub.cells and not sub.is_sunk():
                attacker.sub_disclosed_pending = True
                for (rr, cc) in sub_reveal_cells(sub, self.rng):
                    if defender.attack_knowledge[rr][cc] == UNKNOWN:
                        defender.attack_knowledge[rr][cc] = SUB_REVEAL
                revealed = True

        clear_temporary_disclosures(attacker.attack_knowledge)
        self._resolve_pending_reveal(attacker, defender, pre_defender_sub_hits)

        result = SpreadResult(
            top_left=top_left,
            cells=cells,
            cell_results=cell_results,
            hits=hits,
            mines=mines,
            sunk_ships=sunk_ships,
            score_delta=delta,
            revealed_self=revealed,
        )
        self.log_event(f"{attacker.name}: {result.log_text()}")

        if defender.board.all_ships_sunk():
            self.winner = self.current
            self.log_event(f"{attacker.name} wins")
        elif stats.score <= 0:
            self.winner = 1 - self.current
            self.log_event(f"{attacker.name} ran out of command score")
            self.log_event(f"{self.players[self.winner].name} wins")
        elif attacker.ammo_pools and not attacker.has_ammo():
            self.winner = 1 - self.current
            self.log_event(f"{attacker.name}: out of ammo")
            self.log_event(f"{self.players[self.winner].name} wins (ammo)")
        elif advance_turn:
            self.current = 1 - self.current
        return result

    def _resolve_pending_reveal(
        self,
        attacker: PlayerState,
        defender: PlayerState,
        pre_defender_sub_hits: set,
    ) -> None:
        """If the defender previously triggered a sub reveal (by spread overuse),
        resolve it now: clear the SUB_REVEAL marks from the attacker's knowledge,
        and if no new sub cells were hit by the just-resolved action, restore the
        defender's submarine relocation right (sub.relocated -> False)."""
        if not defender.sub_disclosed_pending:
            return
        sub = defender.board.ships["Submarine"]
        new_sub_hits = set(sub.hit_cells) - pre_defender_sub_hits
        if not new_sub_hits and not sub.is_sunk():
            sub.relocated = False
            self.log_event(f"{defender.name}: sonar near-miss — submarine may relocate again")
        defender.sub_disclosed_pending = False
        for r in range(BOARD_SIZE):
            for c in range(BOARD_SIZE):
                if attacker.attack_knowledge[r][c] == SUB_REVEAL:
                    attacker.attack_knowledge[r][c] = UNKNOWN

    def finish_turn(self) -> None:
        if self.winner is None:
            self.current = 1 - self.current

    def apply_relocate(self, start: Coord, horizontal: bool) -> bool:
        player = self.attacker()
        opponent = self.defender()
        pre_opponent_sub_hits = set(opponent.board.ships["Submarine"].hit_cells)
        old_cells = list(player.board.ships["Submarine"].cells)
        ok = player.board.relocate_submarine(start, horizontal)
        if ok:
            player.stats.reset_streak()
            player.consecutive_spreads = 0
            player.board.clear_disclosed_sectors_touching(opponent.attack_knowledge, old_cells)
            self._resolve_pending_reveal(player, opponent, pre_opponent_sub_hits)
            self.log_event(f"{player.name}: submarine relocated")
            self.current = 1 - self.current
        return ok

    def log_event(self, text: str) -> None:
        self.log.append(text)
        self.log = self.log[-9:]


class BaseController:
    def setup(self, player: PlayerState) -> None:
        raise NotImplementedError

    def choose_action(self, game: GameState) -> tuple[str, Optional[Coord], bool]:
        raise NotImplementedError


class HumanController(BaseController):
    pass


class ComputerController(BaseController):
    """Heuristic opponent. depth tunes strength:
       1 = random shots, no relocation
       2 = parity sweep, no chase, no relocation
       3 = parity + neighbor chase + reactive submarine relocation (default)
       4 = probability-map firing + cluster chase + EV-aware spreads
           (best vs human; harder benchmark opponent)"""

    # Hand-validated layouts for depth=4. Critical: the submarine MUST sit at
    # an edge, NOT the center, because opponent probability-map bots fire
    # interior cells first and otherwise sink the sub in 2-3 shots, which
    # under rule v2 immediately forfeits all 3 spread charges. Sub on edge
    # buys ~10 extra turns of survivability and lets depth 4 actually use
    # its spread economy. Mines are placed orth-adjacent to ship cells so
    # opponent chase mode steps on them and discloses a 2x2 sector to us.
    _DEPTH4_LAYOUTS: list = [
        {
            "ships": {
                "Carrier":    {"start": (5, 0), "horizontal": False},  # col 0 r5-9
                "Battleship": {"start": (0, 9), "horizontal": False},  # col 9 r0-3
                "Cruiser":    {"start": (0, 4), "horizontal": True},   # row 0 c4-6
                "Destroyer":  {"start": (9, 7), "horizontal": True},   # row 9 c7-8
                "Submarine":  {"start": (3, 0), "horizontal": True},   # row 3 c0-2 (edge)
            },
            "mines": [(4, 0), (0, 7)],
        },
        {
            "ships": {
                "Carrier":    {"start": (0, 0), "horizontal": True},   # row 0 c0-4
                "Battleship": {"start": (9, 5), "horizontal": True},   # row 9 c5-8
                "Cruiser":    {"start": (5, 9), "horizontal": False},  # col 9 r5-7
                "Destroyer":  {"start": (3, 8), "horizontal": False},  # col 8 r3-4
                "Submarine":  {"start": (8, 0), "horizontal": True},   # row 8 c0-2 (edge)
            },
            "mines": [(1, 0), (8, 5)],
        },
        {
            "ships": {
                "Carrier":    {"start": (4, 9), "horizontal": False},  # col 9 r4-8
                "Battleship": {"start": (9, 0), "horizontal": True},   # row 9 c0-3
                "Cruiser":    {"start": (0, 1), "horizontal": True},   # row 0 c1-3
                "Destroyer":  {"start": (5, 0), "horizontal": False},  # col 0 r5-6
                "Submarine":  {"start": (1, 6), "horizontal": True},   # row 1 c6-8 (edge)
            },
            "mines": [(3, 9), (0, 7)],
        },
        {
            "ships": {
                "Carrier":    {"start": (1, 0), "horizontal": False},  # col 0 r1-5
                "Battleship": {"start": (0, 6), "horizontal": True},   # row 0 c6-9
                "Cruiser":    {"start": (9, 4), "horizontal": True},   # row 9 c4-6
                "Destroyer":  {"start": (3, 9), "horizontal": False},  # col 9 r3-4
                "Submarine":  {"start": (6, 7), "horizontal": True},   # row 6 c7-9 (edge)
            },
            "mines": [(6, 0), (1, 6)],
        },
    ]

    def __init__(self, seed: Optional[int] = None, depth: int = 3) -> None:
        self.rng = random.Random(seed)
        self.depth = max(1, min(5, depth))
        # depth-4 cross-turn state
        self._prev_sunk_cells: set = set()
        self._sunk_ship_lengths: list = []

    def setup(self, player: PlayerState) -> None:
        if self.depth >= 5:
            # Depth-5: full-space randomized placement. No enumerable layout
            # table for a white-box bot to mirror — the consistency-filter and
            # table-copy exploits that beat depth-4 have no finite candidate set
            # to collapse onto. The two survivability *principles* the depth-4
            # table encoded are preserved stochastically: the submarine starts
            # on an edge (outlives interior-first probability bots), and mines
            # sit orthogonally adjacent to a ship cell (opponent chase mode
            # steps on them, disclosing a 2x2 sector to us).
            if self._depth5_place(player):
                player.setup_ship_index = len(FLEET_SPEC)
                player.setup_mines_placed = MINE_COUNT
                return
            # fall through to plain random placement on the rare failure
        elif self.depth >= 4:
            layout = self.rng.choice(self._DEPTH4_LAYOUTS)
            ok = self._apply_layout(player, layout)
            if ok:
                player.setup_ship_index = len(FLEET_SPEC)
                player.setup_mines_placed = MINE_COUNT
                return
            # fallback to random if validation fails
        player.board.random_place_fleet(self.rng)
        player.board.random_place_mines(self.rng)
        player.setup_ship_index = len(FLEET_SPEC)
        player.setup_mines_placed = MINE_COUNT

    def _apply_layout(self, player: PlayerState, layout: dict) -> bool:
        """Place ships + mines from a curated layout. Returns True on success."""
        board = player.board
        ship_specs = layout.get("ships", {})
        mine_specs = layout.get("mines", [])
        for name, _length in FLEET_SPEC:
            spec = ship_specs.get(name)
            if not spec:
                return False
            if not board.place_ship(name, tuple(spec["start"]), bool(spec["horizontal"])):
                return False
        for m in mine_specs:
            if not board.place_mine(tuple(m)):
                return False
        return True

    def _depth5_place(self, player: PlayerState) -> bool:
        """Randomized full-space placement for depth-5 (the live ratchet tier).

        Ships are rejection-sampled across the whole board on self.rng, so the
        placement is a different valid configuration essentially every game and
        there is no fixed table to mirror in white-box mode. Two principles from
        the curated depth-4 table are kept: the submarine starts on an edge, and
        each mine is dropped orthogonally adjacent to a ship cell. Returns True
        on success; on failure the caller falls back to plain random placement.
        """
        board = player.board
        rng = self.rng

        # 1) Ships. Submarine first, constrained to an edge start; the rest
        #    anywhere legal. place_ship() already rejects overlaps/out-of-bounds.
        order = sorted(FLEET_SPEC, key=lambda nl: (nl[0] != "Submarine", -nl[1]))
        for name, _length in order:
            placed = False
            for _ in range(4000):
                horizontal = bool(rng.randrange(2))
                if name == "Submarine":
                    # Pick a start on the board edge (row/col 0 or BOARD_SIZE-1).
                    if rng.randrange(2):
                        r = rng.choice((0, BOARD_SIZE - 1))
                        c = rng.randrange(BOARD_SIZE)
                    else:
                        r = rng.randrange(BOARD_SIZE)
                        c = rng.choice((0, BOARD_SIZE - 1))
                else:
                    r = rng.randrange(BOARD_SIZE)
                    c = rng.randrange(BOARD_SIZE)
                if board.place_ship(name, (r, c), horizontal):
                    placed = True
                    break
            if not placed:
                return False

        # 2) Mines orthogonally adjacent to a random ship cell, so opponent
        #    chase mode tends to step on them. Fall back to any legal cell.
        ship_cells = [c for ship in board.ships.values() for c in ship.cells]
        mines_placed = 0
        for _ in range(4000):
            if mines_placed >= MINE_COUNT:
                break
            base = rng.choice(ship_cells)
            adj = [nb for nb in neighbors4(base) if board.in_bounds(*nb)]
            rng.shuffle(adj)
            spot = next((nb for nb in adj if board.place_mine(nb)), None)
            if spot is not None:
                mines_placed += 1
        # Top up with any legal cell if adjacency was too crowded.
        guard = 0
        while mines_placed < MINE_COUNT and guard < 4000:
            guard += 1
            if board.place_mine((rng.randrange(BOARD_SIZE), rng.randrange(BOARD_SIZE))):
                mines_placed += 1
        return mines_placed >= MINE_COUNT

    def choose_action(self, game: GameState) -> tuple[str, Optional[Coord], bool]:
        player = game.attacker()
        defender = game.defender()
        # depth-4 also relocates when the sub has been disclosed to the
        # opponent (consec-spread sonar reveal restored relocation right).
        relocate_disclosed = self.depth >= 4 and player.sub_disclosed_pending
        if (
            self.depth >= 3
            and player.board.can_relocate_submarine()
            and (player.board.submarine_danger() >= 5 or relocate_disclosed)
        ):
            move = self.find_relocation(player.board)
            if move is not None:
                return ("relocate", move[0], move[1])
        if self.depth >= 4:
            action = self._choose_depth4_action(player, defender)
            if action is not None:
                return action
        return ("fire", self.choose_shot(player, defender), True)

    # ---- depth=4: probability map + cluster chase + EV-aware spreads ----

    def _depth4_alive_lengths(self, knowledge: list[list[str]]) -> list[int]:
        """Track sunk-ship lengths across turns by detecting newly SUNK cells."""
        cur_sunk: set = set()
        for r in range(BOARD_SIZE):
            for c in range(BOARD_SIZE):
                if knowledge[r][c] == SUNK:
                    cur_sunk.add((r, c))
        new_sunk = cur_sunk - self._prev_sunk_cells
        if new_sunk:
            self._sunk_ship_lengths.append(len(new_sunk))
        self._prev_sunk_cells = cur_sunk
        alive = [length for _name, length in FLEET_SPEC]
        for sl in self._sunk_ship_lengths:
            if sl in alive:
                alive.remove(sl)
        return alive

    def _depth4_clusters(self, knowledge: list[list[str]]) -> list[list[Coord]]:
        seen = [[False] * BOARD_SIZE for _ in range(BOARD_SIZE)]
        out: list[list[Coord]] = []
        for r in range(BOARD_SIZE):
            for c in range(BOARD_SIZE):
                if knowledge[r][c] != HIT or seen[r][c]:
                    continue
                stack = [(r, c)]
                cells: list[Coord] = []
                while stack:
                    rr, cc = stack.pop()
                    if not (0 <= rr < BOARD_SIZE and 0 <= cc < BOARD_SIZE):
                        continue
                    if seen[rr][cc] or knowledge[rr][cc] != HIT:
                        continue
                    seen[rr][cc] = True
                    cells.append((rr, cc))
                    stack.extend(neighbors4((rr, cc)))
                out.append(cells)
        return out

    @staticmethod
    def _cluster_orientation(cells: list[Coord]) -> Optional[str]:
        if len(cells) <= 1:
            return None
        rs = {r for r, _ in cells}
        cs = {c for _, c in cells}
        if len(rs) > 1 and len(cs) == 1:
            return "V"
        if len(cs) > 1 and len(rs) == 1:
            return "H"
        return None

    def _depth4_probability_map(
        self,
        knowledge: list[list[str]],
        alive_lengths: list[int],
        clusters: list[list[Coord]],
    ) -> list[list[float]]:
        prob = [[0.0] * BOARD_SIZE for _ in range(BOARD_SIZE)]
        active_hits: set = set()
        for r in range(BOARD_SIZE):
            for c in range(BOARD_SIZE):
                if knowledge[r][c] == HIT:
                    active_hits.add((r, c))
        cluster_info: list[tuple[set, Optional[str]]] = []
        for cluster in clusters:
            cluster_info.append((set(cluster), self._cluster_orientation(cluster)))
        HIT_BOOST = 80.0
        CLUSTER_BOOST = 600.0
        ORIENTATION_LOCK = 20.0

        def blocked(r, c):
            v = knowledge[r][c]
            return v == MISS or v == MINE or v == SUNK

        def consider(cells, orientation):
            cell_set = set(cells)
            for cs, ori in cluster_info:
                if cs.issubset(cell_set) and ori is not None and ori != orientation:
                    return None
            weight = 1.0
            covered_any_cluster = False
            for cs, ori in cluster_info:
                if not cs:
                    continue
                if cs.issubset(cell_set):
                    covered_any_cluster = True
                    weight *= CLUSTER_BOOST
                    if ori is not None and ori == orientation:
                        weight *= ORIENTATION_LOCK
            if not covered_any_cluster:
                covered = sum(1 for cell in cells if cell in active_hits)
                if covered > 0:
                    weight *= HIT_BOOST ** covered
            return weight

        for L in alive_lengths:
            for r in range(BOARD_SIZE):
                for c in range(BOARD_SIZE - L + 1):
                    cells = [(r, c + i) for i in range(L)]
                    if any(blocked(rr, cc) for rr, cc in cells):
                        continue
                    w = consider(cells, "H")
                    if w is None or w <= 0:
                        continue
                    for rr, cc in cells:
                        if (rr, cc) not in active_hits:
                            prob[rr][cc] += w
            for c in range(BOARD_SIZE):
                for r in range(BOARD_SIZE - L + 1):
                    cells = [(r + i, c) for i in range(L)]
                    if any(blocked(rr, cc) for rr, cc in cells):
                        continue
                    w = consider(cells, "V")
                    if w is None or w <= 0:
                        continue
                    for rr, cc in cells:
                        if (rr, cc) not in active_hits:
                            prob[rr][cc] += w
        return prob

    @staticmethod
    def _choose_sub_reveal_target(
        knowledge: list[list[str]], sub_cells: list[Coord]
    ) -> Optional[Coord]:
        """Within the 3x3 sub_reveal box, the sub is one of 6 length-3
        placements (3 horizontal rows + 3 vertical cols). Eliminate any
        placement that would cross a MISS/MINE/SUNK cell, then pick the
        unknown cell covered by the most surviving placements."""
        if not sub_cells:
            return None
        rs = sorted({r for r, _ in sub_cells})
        cs = sorted({c for _, c in sub_cells})
        if len(rs) != 3 or len(cs) != 3 or rs[2] - rs[0] != 2 or cs[2] - cs[0] != 2:
            for cell in sub_cells:
                r, c = cell
                if knowledge[r][c] not in (MISS, HIT, MINE, SUNK):
                    return cell
            return None
        r0, c0 = rs[0], cs[0]
        placements: list[list[Coord]] = []
        for dr in range(3):
            placements.append([(r0 + dr, c0 + i) for i in range(3)])
        for dc in range(3):
            placements.append([(r0 + i, c0 + dc) for i in range(3)])
        valid = []
        for p in placements:
            if any(knowledge[r][c] in (MISS, MINE, SUNK) for r, c in p):
                continue
            valid.append(p)
        if not valid:
            for cell in sub_cells:
                r, c = cell
                if knowledge[r][c] not in (MISS, HIT, MINE, SUNK):
                    return cell
            return None
        counts: dict[Coord, int] = {}
        for p in valid:
            for cell in p:
                counts[cell] = counts.get(cell, 0) + 1
        best, best_n = None, -1
        for cell, cnt in counts.items():
            r, c = cell
            if knowledge[r][c] in (MISS, HIT, MINE, SUNK):
                continue
            if cnt > best_n:
                best_n = cnt
                best = cell
        return best

    @staticmethod
    def _spread_ev(ps: list[float], mine_p_each: float) -> float:
        poly = [1.0]
        for p in ps:
            new = [0.0] * (len(poly) + 1)
            for i, v in enumerate(poly):
                new[i] += v * (1.0 - p)
                new[i + 1] += v * p
            poly = new
        score_for = {0: -5, 1: 5, 2: 10, 3: 20, 4: 40}
        e_no_mine = sum(poly[k] * score_for.get(k, 40) for k in range(len(poly)))
        cells_in = len(ps)
        p_mine = 1.0 - (1.0 - mine_p_each) ** cells_in if cells_in else 0.0
        p_zero = poly[0] if poly else 1.0
        e_mine = p_zero * (-10.0) + (1.0 - p_zero) * 0.0
        return (1.0 - p_mine) * e_no_mine + p_mine * e_mine

    def _choose_depth4_action(
        self, player: PlayerState, defender: PlayerState
    ) -> Optional[tuple[str, Optional[Coord], bool]]:
        knowledge = player.attack_knowledge
        alive = self._depth4_alive_lengths(knowledge)
        if not alive:
            return None  # fall through to legacy fire

        # If the opponent fired two consecutive spreads, their sub's 3x3 region
        # is marked SUB_REVEAL on our attack board — best EV shot of the game.
        sub_reveal_cells_list: list[Coord] = []
        for r in range(BOARD_SIZE):
            for c in range(BOARD_SIZE):
                if knowledge[r][c] == SUB_REVEAL:
                    sub_reveal_cells_list.append((r, c))
        if sub_reveal_cells_list:
            target = self._choose_sub_reveal_target(knowledge, sub_reveal_cells_list)
            if target is not None:
                return ("fire", target, True)

        clusters = self._depth4_clusters(knowledge)
        prob = self._depth4_probability_map(knowledge, alive, clusters)

        # disclosed sector — fire there with prob tiebreak
        disclosed: list[Coord] = []
        for r in range(BOARD_SIZE):
            for c in range(BOARD_SIZE):
                if knowledge[r][c] == DISCLOSED:
                    disclosed.append((r, c))
        if disclosed:
            disclosed.sort(key=lambda rc: -prob[rc[0]][rc[1]])
            return ("fire", disclosed[0], True)

        # spread when EV is high and a charge is available
        if (
            player.spread_charges > 0
            and player.consecutive_spreads == 0
            and player.stats.score >= 16
            and not player.board.ships["Submarine"].is_sunk()
        ):
            unknown_cells = sum(
                1
                for r in range(BOARD_SIZE)
                for c in range(BOARD_SIZE)
                if knowledge[r][c] == UNKNOWN
            )
            mines_remaining = max(0, MINE_COUNT - player.stats.mines_hit)
            mine_p = mines_remaining / unknown_cells if unknown_cells else 0.0
            total_alive_cells = sum(alive)
            total_prob = sum(prob[r][c] for r in range(BOARD_SIZE) for c in range(BOARD_SIZE))
            norm = total_alive_cells / total_prob if total_prob > 0 else 0.0

            best_anchor = None
            best_ev = -1e9
            for r in range(BOARD_SIZE - 1):
                for c in range(BOARD_SIZE - 1):
                    cells = [(r, c), (r, c + 1), (r + 1, c), (r + 1, c + 1)]
                    blocked_n = 0
                    ps: list[float] = []
                    hits_in = 0
                    for rr, cc in cells:
                        v = knowledge[rr][cc]
                        if v in (MISS, MINE, SUNK):
                            blocked_n += 1
                            ps.append(0.0)
                        elif v == HIT:
                            hits_in += 1
                        else:
                            p = prob[rr][cc] * norm
                            if p > 1.0:
                                p = 1.0
                            ps.append(p)
                    if blocked_n >= 2 or len(ps) < 2:
                        continue
                    ev = self._spread_ev(ps, mine_p)
                    if hits_in >= 1:
                        ev += hits_in * 4.0
                    if ev > best_ev:
                        best_ev = ev
                        best_anchor = (r, c)
            # Hybrid threshold: drop the bar dramatically when chase clusters
            # exist, since cluster_boost in the prob map pushes 2x2 EV to 6-30
            # almost for free. Only require high EV for blind spreads.
            max_p = 0.0
            for r in range(BOARD_SIZE):
                for c in range(BOARD_SIZE):
                    if knowledge[r][c] == UNKNOWN and prob[r][c] * norm > max_p:
                        max_p = prob[r][c] * norm
            single_fire_ev = max_p * 5.0 + (1.0 - max_p) * (-2.0)
            in_chase = bool(clusters)
            if in_chase:
                spread_threshold = max(single_fire_ev, 2.0)
            else:
                spread_threshold = 4.5
            if best_anchor is not None and best_ev > spread_threshold:
                return ("spread", best_anchor, True)

        # otherwise fall through to argmax probability fire (do here, not legacy)
        best_p = -1.0
        best_cells: list[Coord] = []
        for r in range(BOARD_SIZE):
            for c in range(BOARD_SIZE):
                if knowledge[r][c] != UNKNOWN:
                    continue
                if prob[r][c] > best_p:
                    best_p = prob[r][c]
                    best_cells = [(r, c)]
                elif prob[r][c] == best_p:
                    best_cells.append((r, c))
        if best_cells:
            return ("fire", self.rng.choice(best_cells), True)
        return None

    def find_relocation(self, board: Board) -> Optional[tuple[Coord, bool]]:
        candidates: list[tuple[int, Coord, bool]] = []
        for horizontal in (True, False):
            for r in range(BOARD_SIZE):
                for c in range(BOARD_SIZE):
                    start = (r, c)
                    if board.can_relocate_submarine_to(start, horizontal):
                        score = 0
                        for sr, sc in board.cells_for(start, 3, horizontal):
                            edge_dist = min(sr, sc, BOARD_SIZE - 1 - sr, BOARD_SIZE - 1 - sc)
                            score += edge_dist
                            for rr in range(max(0, sr - 2), min(BOARD_SIZE, sr + 3)):
                                for cc in range(max(0, sc - 2), min(BOARD_SIZE, sc + 3)):
                                    if board.grid[rr][cc].was_fired_on:
                                        score -= 4 - min(3, abs(sr - rr) + abs(sc - cc))
                        candidates.append((score, start, horizontal))
        if not candidates:
            return None
        best = max(score for score, _start, _horizontal in candidates)
        options = [(start, horizontal) for score, start, horizontal in candidates if score == best]
        return self.rng.choice(options)

    def choose_shot(self, player: PlayerState, defender: PlayerState) -> Coord:
        knowledge = player.attack_knowledge
        if self.depth >= 3:
            disclosed = [
                (r, c)
                for r in range(BOARD_SIZE)
                for c in range(BOARD_SIZE)
                if knowledge[r][c] == DISCLOSED
            ]
            if disclosed:
                return self.rng.choice(disclosed)
            targets: list[Coord] = []
            for r in range(BOARD_SIZE):
                for c in range(BOARD_SIZE):
                    if knowledge[r][c] != HIT:
                        continue
                    for nr, nc in neighbors4((r, c)):
                        if in_bounds(nr, nc) and knowledge[nr][nc] == UNKNOWN:
                            targets.append((nr, nc))
            if targets:
                return self.rng.choice(targets)
        if self.depth >= 2:
            parity = [
                (r, c)
                for r in range(BOARD_SIZE)
                for c in range(BOARD_SIZE)
                if knowledge[r][c] == UNKNOWN and (r + c) % 2 == 0
            ]
            if parity:
                return self.rng.choice(parity)
        unknown = [
            (r, c)
            for r in range(BOARD_SIZE)
            for c in range(BOARD_SIZE)
            if knowledge[r][c] == UNKNOWN
        ]
        if unknown:
            return self.rng.choice(unknown)
        return self.rng.choice(defender.board.legal_fire_cells())


class BotController(BaseController):
    """Wraps an external Protocol A bot module (new_game, move).

    The bot is responsible only for action selection. Fleet/mine placement
    is randomized by the harness using a seeded RNG so determinism comes
    from the harness, not the bot."""

    def __init__(self, bot_module, seed: int, name: str = "Bot") -> None:
        self.bot_module = bot_module
        self.rng = random.Random(seed)
        self.name = name
        config = {
            "seed": seed,
            "board_size": BOARD_SIZE,
            "fleet": [(name, length) for name, length in FLEET_SPEC],
            "mine_count": MINE_COUNT,
            "start_score": START_SCORE,
            "miss_penalty": MISS_PENALTY,
            "mine_penalty": MINE_PENALTY,
            "hit_score": HIT_SCORE,
            "ace_sink_bonus": ACE_SINK_BONUS,
            "ship_scores": dict(SHIP_SCORES),
        }
        self.state = bot_module.new_game(config)

    def setup(self, player: PlayerState) -> None:
        custom = None
        hook = getattr(self.bot_module, "setup_fleet", None)
        if hook is not None:
            try:
                custom = hook(
                    self.state,
                    BOARD_SIZE,
                    [(name, length) for name, length in FLEET_SPEC],
                    MINE_COUNT,
                )
            except Exception as exc:
                print(f"warning: bot setup_fleet raised {exc!r}; using random placement")
                custom = None
        applied = False
        if custom is not None:
            applied = self._apply_custom_setup(player, custom)
            if not applied:
                print("warning: bot setup_fleet returned an invalid placement; using random fallback")
                # Replace the half-placed board with a fresh one before falling back
                player.board = Board()
        if not applied:
            player.board.random_place_fleet(self.rng)
            player.board.random_place_mines(self.rng)
        player.setup_ship_index = len(FLEET_SPEC)
        player.setup_mines_placed = MINE_COUNT

    def _apply_custom_setup(self, player: PlayerState, custom: dict) -> bool:
        if not isinstance(custom, dict):
            return False
        ships = custom.get("ships")
        mines = custom.get("mines")
        if not isinstance(ships, dict) or not isinstance(mines, (list, tuple)):
            return False
        # Place every ship in FLEET_SPEC order; each entry may be a dict
        # {"start": (r,c), "horizontal": bool} or a tuple ((r,c), bool).
        for name, _length in FLEET_SPEC:
            spec = ships.get(name)
            if spec is None:
                return False
            try:
                if isinstance(spec, dict):
                    start = tuple(spec["start"])
                    horizontal = bool(spec["horizontal"])
                else:
                    start = tuple(spec[0])
                    horizontal = bool(spec[1])
                if len(start) != 2:
                    return False
                start = (int(start[0]), int(start[1]))
            except (KeyError, TypeError, ValueError, IndexError):
                return False
            if not player.board.place_ship(name, start, horizontal):
                return False
        if len(mines) != MINE_COUNT:
            return False
        for coord in mines:
            try:
                coord = (int(coord[0]), int(coord[1]))
            except (TypeError, ValueError, IndexError):
                return False
            if not player.board.place_mine(coord):
                return False
        return True

    def choose_action(self, game: GameState) -> tuple[str, Optional[Coord], bool]:
        observation = self._build_observation(game)
        result = self.bot_module.move(self.state, observation)
        return self._parse_action(result, game)

    def _build_observation(self, game: GameState) -> dict:
        me = game.attacker()
        opp = game.defender()
        my_board = me.board
        my_sub_alive = my_board.ships["Submarine"].cells and not my_board.ships["Submarine"].is_sunk()
        # Disclosed sub region appears on my attack_knowledge as SUB_REVEAL when
        # the opponent overused spreads. It clears after my next action.
        opp_sub_reveal = [
            (r, c)
            for r in range(BOARD_SIZE)
            for c in range(BOARD_SIZE)
            if me.attack_knowledge[r][c] == SUB_REVEAL
        ]
        return {
            "my_score": me.stats.score,
            "opp_score": opp.stats.score,
            "missiles_used": me.stats.missiles_used,
            "hits": me.stats.hits,
            "misses": me.stats.misses,
            "mines_hit": me.stats.mines_hit,
            "ships_sunk_by_me": me.stats.ships_sunk,
            "ships_sunk_against_me": opp.stats.ships_sunk,
            "my_attack_knowledge": [row[:] for row in me.attack_knowledge],
            "my_board": {
                "ships": {
                    name: {
                        "cells": list(ship.cells),
                        "hit_cells": sorted(ship.hit_cells),
                        "sunk": ship.is_sunk(),
                        "relocated": ship.relocated,
                        "is_submarine": ship.is_submarine,
                        "length": ship.length,
                    }
                    for name, ship in my_board.ships.items()
                },
                "mines_alive": [
                    (r, c)
                    for r in range(BOARD_SIZE)
                    for c in range(BOARD_SIZE)
                    if my_board.grid[r][c].has_mine
                ],
            },
            "can_relocate_submarine": my_board.can_relocate_submarine(),
            "my_spread_charges": me.spread_charges if my_sub_alive else 0,
            "my_consecutive_spreads": me.consecutive_spreads,
            "my_sub_disclosed_to_opponent": me.sub_disclosed_pending,
            "opp_sub_reveal_cells": opp_sub_reveal,
            # Rule v2: per-ship normal-ammo pools (empty dict when rule disabled).
            "my_ammo_pools": dict(me.ammo_pools),
            "my_ammo_lost": me.ammo_lost,
            "log_tail": list(game.log[-5:]),
            "fleet_spec": [(name, length) for name, length in FLEET_SPEC],
            "board_size": BOARD_SIZE,
            "constants": {
                "UNKNOWN": UNKNOWN,
                "MISS": MISS,
                "HIT": HIT,
                "MINE": MINE,
                "SUNK": SUNK,
                "DISCLOSED": DISCLOSED,
                "SUB_REVEAL": SUB_REVEAL,
            },
        }

    def _parse_action(self, result, game: GameState) -> tuple[str, Optional[Coord], bool]:
        # Normalize: accept tuples or dicts.
        # Tuple shapes: ("fire", (r,c)), ("relocate", (r,c), bool), ("spread", (r,c))
        # Dict shape:   {"action": "fire"|"relocate"|"spread", "coord"|"start": ...}
        if isinstance(result, dict):
            kind = result.get("action")
            if kind == "fire":
                coord = tuple(result["coord"])
                return ("fire", coord, True)
            if kind == "spread":
                coord = tuple(result.get("coord") or result.get("top_left"))
                return ("spread", coord, True)
            if kind == "relocate":
                start = tuple(result["start"])
                horizontal = bool(result.get("horizontal", True))
                return ("relocate", start, horizontal)
            return self._fallback_fire(game)
        if isinstance(result, tuple) and result:
            kind = result[0]
            if kind == "fire" and len(result) >= 2:
                return ("fire", tuple(result[1]), True)
            if kind == "spread" and len(result) >= 2:
                return ("spread", tuple(result[1]), True)
            if kind == "relocate" and len(result) >= 3:
                return ("relocate", tuple(result[1]), bool(result[2]))
        return self._fallback_fire(game)

    def _fallback_fire(self, game: GameState) -> tuple[str, Optional[Coord], bool]:
        legal = game.defender().board.legal_fire_cells()
        return ("fire", self.rng.choice(legal) if legal else (0, 0), True)


def in_bounds(r: int, c: int) -> bool:
    return 0 <= r < BOARD_SIZE and 0 <= c < BOARD_SIZE


def neighbors4(coord: Coord) -> list[Coord]:
    r, c = coord
    return [(r - 1, c), (r + 1, c), (r, c - 1), (r, c + 1)]


def spread_cells(top_left: Coord) -> list[Coord]:
    r, c = top_left
    return [(r, c), (r, c + 1), (r + 1, c), (r + 1, c + 1)]


def spread_in_bounds(top_left: Coord) -> bool:
    r, c = top_left
    return 0 <= r <= BOARD_SIZE - 2 and 0 <= c <= BOARD_SIZE - 2


def sub_reveal_cells(submarine: Ship, rng: random.Random) -> list[Coord]:
    """Pick a 3x3 region that fully contains the submarine. The sub's position
    within the 3x3 is randomized — for a length-3 sub there are exactly three
    valid placements (sub at top/middle/bottom of the box for a horizontal sub,
    or left/middle/right for a vertical sub), so firing at the center of the
    revealed quadrant is roughly a 1-in-3 gamble rather than a guaranteed hit.
    Edge cases near the board boundary fall back to the closest legal box."""
    if not submarine.cells:
        return []
    rows = [r for r, _ in submarine.cells]
    cols = [c for _, c in submarine.cells]
    rmin, rmax = min(rows), max(rows)
    cmin, cmax = min(cols), max(cols)
    options: list[tuple[int, int]] = []
    for tl_r in range(rmax - 2, rmin + 1):
        for tl_c in range(cmax - 2, cmin + 1):
            if tl_r < 0 or tl_c < 0:
                continue
            if tl_r + 2 >= BOARD_SIZE or tl_c + 2 >= BOARD_SIZE:
                continue
            options.append((tl_r, tl_c))
    if not options:
        tl_r = max(0, min(BOARD_SIZE - 3, rmin - 1))
        tl_c = max(0, min(BOARD_SIZE - 3, cmin - 1))
        options.append((tl_r, tl_c))
    tl = rng.choice(options)
    return [(tl[0] + dr, tl[1] + dc) for dr in range(3) for dc in range(3)]


def coord_to_label(coord: Coord) -> str:
    r, c = coord
    return f"{chr(ord('A') + c)}{r + 1}"


def sector_label(sector: list[Coord]) -> str:
    rows = [r for r, _c in sector]
    cols = [c for _r, c in sector]
    return f"{coord_to_label((min(rows), min(cols)))}-{coord_to_label((max(rows), max(cols)))}"


def label_to_coord(label: str) -> Optional[Coord]:
    label = label.strip().upper()
    if len(label) < 2:
        return None
    c = ord(label[0]) - ord("A")
    try:
        r = int(label[1:]) - 1
    except ValueError:
        return None
    if in_bounds(r, c):
        return (r, c)
    return None


def _envelope(t: float, duration: float, attack: float = 0.01, release: float = 0.05) -> float:
    fade_in = min(1.0, t / attack) if attack > 0 else 1.0
    fade_out = min(1.0, (duration - t) / release) if release > 0 else 1.0
    return max(0.0, min(fade_in, fade_out))


def _make_sound(gen, duration: float, volume: float = 0.35) -> Optional[pygame.mixer.Sound]:
    if pygame.mixer.get_init() is None:
        return None
    sample_rate = 22050
    n = int(duration * sample_rate)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        frames = bytearray()
        for i in range(n):
            t = i / sample_rate
            sample = gen(t, duration) * _envelope(t, duration) * volume
            sample = max(-1.0, min(1.0, sample))
            frames.extend(struct.pack("<h", int(sample * 32767)))
        wav.writeframes(bytes(frames))
    buf.seek(0)
    try:
        return pygame.mixer.Sound(file=buf)
    except pygame.error:
        return None


class Sounds:
    def __init__(self) -> None:
        self.muted = False
        self.available = False
        self.clips: dict[str, Optional[pygame.mixer.Sound]] = {}
        try:
            if pygame.mixer.get_init() is None:
                pygame.mixer.init(frequency=22050, size=-16, channels=2, buffer=512)
            self.available = pygame.mixer.get_init() is not None
        except pygame.error:
            self.available = False
        if self.available:
            self._build_clips()

    def _build_clips(self) -> None:
        self.clips["fire"] = _make_sound(self._sweep(720, 180), 0.22, 0.38)
        self.clips["hit"] = _make_sound(lambda t, d: self._noise(t, d) * 0.7 + math.sin(2 * math.pi * 90 * t), 0.28, 0.48)
        self.clips["miss"] = _make_sound(self._sweep(260, 90), 0.24, 0.28)
        self.clips["mine"] = _make_sound(lambda t, d: self._noise(t, d) * (1 - t / d), 0.46, 0.55)
        self.clips["sunk"] = _make_sound(lambda t, d: math.sin(2 * math.pi * 120 * t) + 0.5 * math.sin(2 * math.pi * 80 * t), 0.65, 0.45)
        self.clips["relocate"] = _make_sound(self._sweep(180, 520), 0.38, 0.32)
        self.clips["suspense"] = _make_sound(lambda t, d: math.sin(2 * math.pi * 55 * t) * 0.8 + math.sin(2 * math.pi * 82 * t) * 0.25, 1.6, 0.16)
        self.clips["defeat"] = _make_sound(self._sweep(220, 55), 1.2, 0.45)

    def _sweep(self, start: float, end: float):
        def gen(t: float, duration: float) -> float:
            phase = 2 * math.pi * (start * t + (end - start) * t * t / (2 * duration))
            return math.sin(phase)
        return gen

    def _noise(self, _t: float, _duration: float) -> float:
        return random.random() * 2 - 1

    def play(self, name: str) -> None:
        if self.muted or not self.available:
            return
        clip = self.clips.get(name)
        if clip is not None:
            clip.play()

    def start_suspense(self) -> None:
        if self.muted or not self.available:
            return
        clip = self.clips.get("suspense")
        if clip is not None:
            clip.play(loops=-1, fade_ms=500)

    def toggle_mute(self) -> None:
        self.muted = not self.muted
        if self.muted:
            pygame.mixer.stop()
        else:
            self.start_suspense()


class Button:
    def __init__(self, rect: pygame.Rect, text: str, action: str) -> None:
        self.rect = rect
        self.text = text
        self.action = action

    def draw(self, screen: pygame.Surface, font: pygame.font.Font, mouse: Coord) -> None:
        hover = self.rect.collidepoint(mouse)
        body = pygame.Surface(self.rect.size, pygame.SRCALPHA)
        body.fill((28, 50, 96, 220) if hover else (16, 22, 44, 200))
        screen.blit(body, self.rect.topleft)
        edge = COL_ACCENT if hover else (90, 140, 180)
        layers = 3 if hover else 2
        draw_glow_rect(screen, edge, self.rect, width=2 if hover else 1, layers=layers, radius=6)
        text = font.render(self.text, True, COL_TEXT)
        screen.blit(text, text.get_rect(center=self.rect.center))


class BattleshipApp:
    def __init__(self) -> None:
        pygame.mixer.pre_init(22050, -16, 2, 512)
        pygame.init()
        self.sounds = Sounds()
        self.sounds.start_suspense()
        pygame.display.set_caption("Battleship: Mines & Submarines")
        self.screen = pygame.display.set_mode((WIDTH, HEIGHT))
        self.clock = pygame.time.Clock()
        self.font = pygame.font.SysFont("consolas", 18)
        self.small = pygame.font.SysFont("consolas", 14)
        self.big = pygame.font.SysFont("consolas", 36, bold=True)
        self.mid = pygame.font.SysFont("consolas", 24, bold=True)
        self.game: Optional[GameState] = None
        # Interactive game uses max-strength CPU (depth 4) and rule v2 ammo budget.
        self.depth = 4
        self.rule = "v2"
        self.state = "menu"
        self.rotation_horizontal = True
        self.hover_cell: Optional[Coord] = None
        self.handoff_text = ""
        self.handoff_target_state = "playing"
        self.pending_setup_player = 0
        self.ai_next_time = 0.0
        self.status = "Choose a mode"
        self.relocating = False
        self.buttons: list[Button] = []
        self.pending_result: Optional[FireResult] = None
        self.pending_result_player = 0
        self.pending_spread: Optional[SpreadResult] = None
        self.pending_spread_player = 0
        self.spread_reveal_times: list[float] = []
        self.spread_impact_played: list[bool] = []
        self.resolving_until = 0.0
        self.impact_sound_time = 0.0
        self.impact_sound_played = False
        self.game_over_sound_played = False

        self.attack_rect = pygame.Rect(54, 170, 360, 360)
        self.own_rect = pygame.Rect(466, 170, 360, 360)
        self.setup_rect = pygame.Rect(94, 170, 400, 400)
        self.ai_left_rect = pygame.Rect(54, 150, 310, 310)
        self.ai_right_rect = pygame.Rect(406, 150, 310, 310)

        # --- Animated battle-style background ---
        self.bg_layer = self._build_background()
        self.contacts = self._init_contacts()
        self.radar_angle = 0.0
        self.radar_origin = (-160.0, HEIGHT + 160.0)
        self._sweep_surf = pygame.Surface((WIDTH, HEIGHT), pygame.SRCALPHA)
        self._scanlines = scanline_overlay(WIDTH, HEIGHT)
        self._vignette = vignette_overlay(WIDTH, HEIGHT)
        self.score_pops: list[dict] = []
        self.prev_scores: dict[int, int] = {}
        self.frame = 0

    def _build_background(self) -> pygame.Surface:
        bg = pygame.Surface((WIDTH, HEIGHT))
        # Vertical deep-sea gradient: near-black up top, deep navy at the bottom
        for i in range(HEIGHT):
            t = i / max(1, HEIGHT - 1)
            r = int(4 + 4 * t)
            g = int(6 + 14 * t)
            b = int(14 + 34 * t)
            pygame.draw.line(bg, (r, g, b), (0, i), (WIDTH, i))
        # Tactical grid (40 px) — faint cyan
        grid = pygame.Surface((WIDTH, HEIGHT), pygame.SRCALPHA)
        for x in range(0, WIDTH + 1, 40):
            pygame.draw.line(grid, (40, 90, 130, 26), (x, 0), (x, HEIGHT))
        for y in range(0, HEIGHT + 1, 40):
            pygame.draw.line(grid, (40, 90, 130, 26), (0, y), (WIDTH, y))
        # Horizon line at ~62%
        horizon_y = int(HEIGHT * 0.62)
        pygame.draw.line(grid, (60, 130, 180, 70), (0, horizon_y), (WIDTH, horizon_y), 1)
        # Crosshairs at quarter points (very faint)
        for fx in (0.25, 0.5, 0.75):
            x = int(WIDTH * fx)
            pygame.draw.line(grid, (50, 110, 160, 18), (x, 0), (x, HEIGHT), 1)
        bg.blit(grid, (0, 0))
        return bg

    def _init_contacts(self) -> list[dict]:
        rng = random.Random(0xBA771E5)
        return [
            {
                "x": rng.uniform(0, WIDTH),
                "y": rng.uniform(0, HEIGHT),
                "vx": rng.choice([-1, 1]) * rng.uniform(0.10, 0.35),
                "vy": rng.uniform(-0.04, 0.04),
                "alpha": rng.randint(35, 110),
                "size": rng.choice([1, 1, 2, 2, 3]),
                "color": rng.choice([CYAN, (180, 230, 255), (140, 200, 240)]),
                "blink": rng.randint(0, 240),
            }
            for _ in range(48)
        ]

    def _update_background(self) -> None:
        self.radar_angle += 0.009
        for c in self.contacts:
            c["x"] += c["vx"]
            c["y"] += c["vy"]
            if c["x"] < -10:
                c["x"] = WIDTH + 5
            elif c["x"] > WIDTH + 10:
                c["x"] = -5
            if c["y"] < -10:
                c["y"] = HEIGHT + 5
            elif c["y"] > HEIGHT + 10:
                c["y"] = -5
            c["blink"] = (c["blink"] + 1) % 360

    def _draw_background(self) -> None:
        self.screen.blit(self.bg_layer, (0, 0))
        # Sonar contacts (drifting dots with soft halo, slow blink)
        for c in self.contacts:
            blink = 0.7 + 0.3 * math.sin(c["blink"] * 0.04)
            a = int(c["alpha"] * blink)
            s = c["size"]
            surf = pygame.Surface((s * 6, s * 6), pygame.SRCALPHA)
            pygame.draw.circle(surf, (*c["color"], a // 3), (s * 3, s * 3), s * 3)
            pygame.draw.circle(surf, (*c["color"], a), (s * 3, s * 3), s)
            self.screen.blit(surf, (int(c["x"]) - s * 3, int(c["y"]) - s * 3))
        # Radar sweep cone from off-screen bottom-left
        self._sweep_surf.fill((0, 0, 0, 0))
        ox, oy = self.radar_origin
        radius = max(WIDTH, HEIGHT) * 1.6
        for i in range(20):
            a = self.radar_angle - i * 0.020
            alpha = int(55 * (1 - i / 20) ** 1.6)
            if alpha <= 0:
                continue
            ex = ox + math.cos(a) * radius
            ey = oy + math.sin(a) * radius
            pygame.draw.line(self._sweep_surf, (*CYAN, alpha), (ox, oy), (ex, ey), 2)
        # Concentric range rings
        for ring_r in (260, 460, 680, 920):
            pygame.draw.circle(self._sweep_surf, (*CYAN, 16), (int(ox), int(oy)), ring_r, 1)
        self.screen.blit(self._sweep_surf, (0, 0))

    def _draw_crt_overlay(self) -> None:
        self.screen.blit(self._scanlines, (0, 0))
        self.screen.blit(self._vignette, (0, 0))

    def capture_frames(self, writer, frames: int = 4, mouse: Coord = (0, 0)) -> None:
        """Render the current state and append `frames` copies to the writer.

        Each frame ticks the ambient layers (background drift, radar sweep,
        score popups) so static turns still look alive. Used by the benchmark
        recorder."""
        for _ in range(frames):
            self._tick_ambient()
            self.draw(mouse)
            # surfarray returns (W, H, 3); imageio wants (H, W, 3)
            arr = pygame.surfarray.array3d(self.screen).swapaxes(0, 1)
            writer.append_data(arr)

    def _track_score_pops(self) -> None:
        if self.game is None:
            return
        for i, p in enumerate(self.game.players):
            prev = self.prev_scores.get(i)
            if prev is None:
                self.prev_scores[i] = p.stats.score
                continue
            if p.stats.score != prev:
                self._push_score_pop(i, p.stats.score - prev)
                self.prev_scores[i] = p.stats.score

    def _push_score_pop(self, player_idx: int, delta: int) -> None:
        if delta == 0:
            return
        text = f"{'+' if delta > 0 else ''}{delta}"
        color = COL_VALID if delta > 0 else COL_INVALID
        x = WIDTH - 410 + player_idx * 195 + 100
        self.score_pops.append(
            {"text": text, "color": color, "x": x, "y": 78.0, "ttl": 70, "max_ttl": 70}
        )

    def _update_score_pops(self) -> None:
        for p in self.score_pops:
            p["y"] -= 0.55
            p["ttl"] -= 1
        self.score_pops = [p for p in self.score_pops if p["ttl"] > 0]

    def _draw_score_pops(self) -> None:
        for p in self.score_pops:
            alpha = int(255 * p["ttl"] / p["max_ttl"])
            surf = self.mid.render(p["text"], True, p["color"])
            surf.set_alpha(alpha)
            self.screen.blit(surf, (int(p["x"]), int(p["y"])))

    def run(self) -> None:
        running = True
        try:
            while running:
                mouse = pygame.mouse.get_pos()
                for event in pygame.event.get():
                    if event.type == pygame.QUIT:
                        running = False
                    elif event.type == pygame.KEYDOWN:
                        if event.key == pygame.K_ESCAPE:
                            running = False
                        else:
                            self.handle_key(event.key)
                    elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
                        self.handle_click(event.pos)

                self.update()
                self.draw(mouse)
                pygame.display.flip()
                self.clock.tick(FPS)
        finally:
            pygame.quit()

    def start_game(self, mode: str) -> None:
        self.game = GameState(mode, opp_depth=self.depth)
        alloc = RULE_ALLOCATIONS.get(self.rule)
        if alloc:
            for player in self.game.players:
                player.ammo_pools = dict(alloc)
        self.state = "setup"
        self.game_over_sound_played = False
        self.sounds.start_suspense()
        self.pending_setup_player = 0
        self.rotation_horizontal = True
        self.relocating = False
        self.pending_result = None
        self.pending_result_player = 0
        self.impact_sound_played = False
        self.status = "Place your fleet"
        self.prev_scores = {0: START_SCORE, 1: START_SCORE}
        self.score_pops = []
        self.prepare_setup_step()

    def prepare_setup_step(self) -> None:
        assert self.game is not None
        while self.pending_setup_player < 2:
            player = self.game.players[self.pending_setup_player]
            if not player.is_human:
                assert player.controller is not None
                player.controller.setup(player)
                self.game.log_event(f"{player.name}: fleet ready")
                self.pending_setup_player += 1
                continue
            if player.setup_complete():
                self.pending_setup_player += 1
                continue
            self.state = "setup"
            return
        needs_handoff = self.game.mode == "hvh" and self.game.players[self.game.current].is_human
        self.state = "handoff" if needs_handoff else "playing"
        self.handoff_target_state = "playing"
        self.handoff_text = f"{self.game.attacker().name}, press Enter to begin your turn"
        self.ai_next_time = time.monotonic() + 0.7

    def handle_key(self, key: int) -> None:
        if key == pygame.K_m:
            self.sounds.toggle_mute()
            return
        if self.state == "menu":
            if key == pygame.K_1:
                self.start_game("hvh")
            elif key == pygame.K_2:
                self.start_game("hvc")
            elif key == pygame.K_3:
                self.start_game("cvc")
        elif self.state == "game_over" and key in (pygame.K_RETURN, pygame.K_KP_ENTER, pygame.K_r):
            self.state = "menu"
            self.game = None
            self.status = "Choose a mode"
        elif key == pygame.K_r:
            self.rotation_horizontal = not self.rotation_horizontal
        elif key in (pygame.K_RETURN, pygame.K_KP_ENTER):
            if self.state == "handoff":
                self.state = self.handoff_target_state
                if self.state == "setup":
                    self.status = "Place your fleet"
                else:
                    self.status = f"{self.game.attacker().name}'s turn"

    def handle_click(self, pos: Coord) -> None:
        if self.state == "menu":
            for button in self.buttons:
                if button.rect.collidepoint(pos):
                    self.start_game(button.action)
                    return
        elif self.state == "setup":
            self.handle_setup_click(pos)
        elif self.state == "playing":
            self.handle_play_click(pos)
        elif self.state == "relocate":
            self.handle_relocate_click(pos)
        elif self.state == "spread":
            self.handle_spread_click(pos)
        elif self.state == "game_over":
            self.state = "menu"
            self.game = None

    def handle_setup_click(self, pos: Coord) -> None:
        assert self.game is not None
        player = self.game.players[self.pending_setup_player]
        cell = cell_from_pos(self.setup_rect, pos)
        if cell is None:
            return
        if player.setup_ship_index < len(FLEET_SPEC):
            ship_name, _length = FLEET_SPEC[player.setup_ship_index]
            if player.board.place_ship(ship_name, cell, self.rotation_horizontal):
                player.setup_ship_index += 1
                self.status = f"{ship_name} placed"
            else:
                self.status = "Invalid ship placement"
        else:
            if player.board.place_mine(cell):
                player.setup_mines_placed += 1
                self.status = f"Mine {player.setup_mines_placed}/{MINE_COUNT} placed"
            else:
                self.status = "Mines need water and no orthogonal mine neighbor"

        if player.setup_complete():
            self.game.log_event(f"{player.name}: fleet ready")
            self.pending_setup_player += 1
            if self.pending_setup_player < 2 and self.game.players[self.pending_setup_player].is_human:
                self.state = "handoff"
                self.handoff_target_state = "setup"
                self.handoff_text = f"Pass to {self.game.players[self.pending_setup_player].name}, press Enter"
            else:
                self.prepare_setup_step()

    def handle_play_click(self, pos: Coord) -> None:
        assert self.game is not None
        player = self.game.attacker()
        if not player.is_human:
            return
        for button in self.buttons:
            if button.rect.collidepoint(pos):
                if button.action == "relocate":
                    self.state = "relocate"
                    self.status = "Place the untouched submarine in a new legal position"
                elif button.action == "spread":
                    self.state = "spread"
                    self.status = "Click on the attack board to fire a 2x2 spread (top-left of the box)"
                elif button.action == "cancel_spread":
                    self.state = "playing"
                    self.status = "Spread cancelled"
                return
        cell = cell_from_pos(self.attack_rect, pos)
        if cell is None:
            return
        if player.attack_knowledge[cell[0]][cell[1]] not in (UNKNOWN, DISCLOSED, SUB_REVEAL):
            self.status = "That cell was already attacked"
            return
        result = self.game.apply_fire(cell, advance_turn=False)
        self.status = result.log_text()
        self.start_fire_resolution(result)

    def handle_relocate_click(self, pos: Coord) -> None:
        assert self.game is not None
        player = self.game.attacker()
        cell = cell_from_pos(self.own_rect, pos)
        if cell is None:
            return
        if self.game.apply_relocate(cell, self.rotation_horizontal):
            self.sounds.play("relocate")
            self.status = "Submarine relocated"
            self.after_turn()
        else:
            self.status = "Invalid submarine relocation"

    def handle_spread_click(self, pos: Coord) -> None:
        assert self.game is not None
        # Allow clicking the cancel button to back out
        for button in self.buttons:
            if button.rect.collidepoint(pos):
                if button.action == "cancel_spread":
                    self.state = "playing"
                    self.status = "Spread cancelled"
                return
        cell = cell_from_pos(self.attack_rect, pos)
        if cell is None:
            return
        if not spread_in_bounds(cell):
            self.status = "Spread top-left must leave room for a 2x2 box on the board"
            return
        result = self.game.apply_spread(cell, advance_turn=False)
        if result.invalid:
            self.status = f"Spread invalid: {result.reason}"
            return
        self.start_spread_resolution(result)

    def after_turn(self) -> None:
        assert self.game is not None
        self.relocating = False
        if self.game.winner is not None:
            self.state = "game_over"
            if not self.game_over_sound_played:
                self.game_over_sound_played = True
                pygame.mixer.stop()  # silence the looping suspense bed
                self.sounds.play("defeat")
            return
        next_player = self.game.attacker()
        if next_player.is_human and self.game.mode == "hvh":
            self.state = "handoff"
            self.handoff_target_state = "playing"
            self.handoff_text = f"{next_player.name}, press Enter for your turn"
        else:
            self.state = "playing"
            self.ai_next_time = time.monotonic() + 0.75

    def start_fire_resolution(self, result: FireResult) -> None:
        assert self.game is not None
        self.pending_result = result
        self.pending_result_player = self.game.current
        self.pending_spread = None
        self.state = "resolving"
        if result.sunk_ship:
            self.status = f"{coord_to_label(result.coord)} hit - {result.sunk_ship} sunk"
        now = time.monotonic()
        self.impact_sound_time = now + 0.22
        self.resolving_until = now + (1.45 if result.sunk_ship else 1.05)
        self.impact_sound_played = False
        self.sounds.play("fire")

    def start_spread_resolution(self, sr: SpreadResult) -> None:
        assert self.game is not None
        self.pending_spread = sr
        self.pending_spread_player = self.game.current
        self.pending_result = None
        self.state = "resolving"
        self.status = sr.log_text()
        now = time.monotonic()
        # Stagger the four cells by 160 ms so the spread reads as a wave.
        self.spread_reveal_times = [now + 0.22 + i * 0.16 for i in range(4)]
        self.spread_impact_played = [False, False, False, False]
        # Hold the final frame ~0.55s so SUNK markers register before turn flip.
        hold = 0.55 if sr.sunk_ships else 0.35
        self.resolving_until = self.spread_reveal_times[-1] + hold
        self.sounds.play("fire")

    def play_impact_sound(self) -> None:
        if self.pending_result is None:
            return
        if self.pending_result.sunk_ship:
            self.sounds.play("sunk")
        elif self.pending_result.outcome == HIT:
            self.sounds.play("hit")
        elif self.pending_result.outcome == MINE:
            self.sounds.play("mine")
        else:
            self.sounds.play("miss")

    def _tick_ambient(self) -> None:
        """Advance visual-only state: background animation, score popups."""
        self.frame += 1
        self._update_background()
        self._update_score_pops()
        self._track_score_pops()

    def update(self) -> None:
        # Always animate ambient layers so menu/handoff/game_over feel alive
        self._tick_ambient()
        if self.game is None:
            return
        if self.state == "resolving":
            now = time.monotonic()
            if self.pending_spread is not None:
                # Play per-cell impact sounds as each cell reveals.
                for i, cr in enumerate(self.pending_spread.cell_results):
                    if i >= len(self.spread_impact_played) or self.spread_impact_played[i]:
                        continue
                    if now >= self.spread_reveal_times[i]:
                        self.spread_impact_played[i] = True
                        if cr.invalid:
                            continue
                        if cr.sunk_ship:
                            self.sounds.play("sunk")
                        elif cr.outcome == HIT:
                            self.sounds.play("hit")
                        elif cr.outcome == MINE:
                            self.sounds.play("mine")
                        else:
                            self.sounds.play("miss")
            elif not self.impact_sound_played and now >= self.impact_sound_time:
                self.play_impact_sound()
                self.impact_sound_played = True
            if now >= self.resolving_until:
                self.pending_result = None
                self.pending_spread = None
                self.game.finish_turn()
                self.after_turn()
            return
        if self.state != "playing" or self.game.winner is not None:
            return
        player = self.game.attacker()
        if player.is_human or time.monotonic() < self.ai_next_time:
            return
        assert player.controller is not None
        action, coord, horizontal = player.controller.choose_action(self.game)
        if action == "relocate" and coord is not None:
            ok = self.game.apply_relocate(coord, horizontal)
            if ok:
                self.sounds.play("relocate")
            self.status = "submarine relocated" if ok else "relocation failed"
            self.after_turn()
        elif action == "spread" and coord is not None:
            sr = self.game.apply_spread(coord, advance_turn=False)
            if sr.invalid:
                # Fall back to a legal single fire so the turn still resolves.
                legal = self.game.defender().board.legal_fire_cells()
                if legal:
                    result = self.game.apply_fire(legal[0], advance_turn=False)
                    self.status = result.log_text()
                    self.start_fire_resolution(result)
                else:
                    self.game.finish_turn()
                    self.after_turn()
                return
            self.start_spread_resolution(sr)
        elif coord is not None:
            result = self.game.apply_fire(coord, advance_turn=False)
            self.status = result.log_text()
            self.start_fire_resolution(result)

    def draw(self, mouse: Coord) -> None:
        self._draw_background()
        self.buttons = []
        if self.state == "menu":
            self.draw_menu(mouse)
        elif self.state == "setup":
            self.draw_setup(mouse)
        elif self.state == "handoff":
            self.draw_handoff()
        elif self.state in ("playing", "relocate", "spread", "resolving"):
            self.draw_play(mouse)
        elif self.state == "game_over":
            self.draw_play(mouse)
            self.draw_gameover()
        self._draw_score_pops()
        self._draw_crt_overlay()

    def draw_menu(self, mouse: Coord) -> None:
        pulse = 0.6 + 0.4 * (0.5 + 0.5 * math.sin(self.frame * 0.04))
        title_color = (
            int(min(255, CYAN[0] * pulse)),
            int(min(255, CYAN[1] * pulse)),
            int(min(255, CYAN[2] * pulse)),
        )
        title_glow = render_glow_text(self.big, "BATTLESHIP", title_color, glow_alpha=110)
        self.screen.blit(title_glow, title_glow.get_rect(center=(WIDTH // 2, 130)))
        sub_glow = render_glow_text(self.mid, "MINES  &  SUBMARINES", MAGENTA, glow_alpha=80)
        self.screen.blit(sub_glow, sub_glow.get_rect(center=(WIDTH // 2, 184)))
        # Neon underline
        line_w = 360
        line_x = WIDTH // 2 - line_w // 2
        pygame.draw.line(self.screen, COL_ACCENT, (line_x, 218), (line_x + line_w, 218), 1)
        prompt = self.font.render("// CHOOSE A MODE", True, COL_DIM)
        self.screen.blit(prompt, prompt.get_rect(center=(WIDTH // 2, 244)))
        specs = [
            ("Human vs Human", "hvh", "1"),
            ("Human vs Computer", "hvc", "2"),
            ("Computer vs Computer", "cvc", "3"),
        ]
        for i, (label, action, key) in enumerate(specs):
            rect = pygame.Rect(WIDTH // 2 - 180, 290 + i * 76, 360, 52)
            button = Button(rect, f"{key}  {label}", action)
            button.draw(self.screen, self.mid, mouse)
            self.buttons.append(button)
        note = self.small.render(
            "Mines disclose a 2x2 sector. An untouched submarine can relocate once.",
            True, COL_DIM,
        )
        self.screen.blit(note, note.get_rect(center=(WIDTH // 2, 560)))
        hint = self.small.render("M  mute     Esc  quit", True, COL_DIM)
        self.screen.blit(hint, hint.get_rect(center=(WIDTH // 2, 596)))

    def draw_setup(self, mouse: Coord) -> None:
        assert self.game is not None
        player = self.game.players[self.pending_setup_player]
        self.draw_header(f"{player.name} setup", "R rotates. Place ships first, then two mines.")
        draw_board(
            self.screen,
            self.setup_rect,
            board=player.board,
            knowledge=None,
            font=self.small,
            reveal=True,
            show_mines=True,
        )
        cell = cell_from_pos(self.setup_rect, mouse)
        if cell is not None:
            if player.setup_ship_index < len(FLEET_SPEC):
                ship_name, length = FLEET_SPEC[player.setup_ship_index]
                valid = player.board.can_place_ship(ship_name, cell, self.rotation_horizontal)
                draw_placement_preview(self.screen, self.setup_rect, cell, length, self.rotation_horizontal, valid)
            else:
                valid = player.board.can_place_mine(cell)
                draw_cell_overlay(self.screen, self.setup_rect, cell, COL_VALID if valid else COL_INVALID, 110)

        if player.setup_ship_index < len(FLEET_SPEC):
            ship_name, length = FLEET_SPEC[player.setup_ship_index]
            task = f"Place {ship_name} length {length}"
        else:
            task = f"Place mine {player.setup_mines_placed + 1}/{MINE_COUNT}"
        side_x = 540
        self.draw_panel(side_x, 170, 560, 400)
        self.draw_text(task, side_x + 24, 196, self.mid, COL_TEXT)
        orient = "Horizontal" if self.rotation_horizontal else "Vertical"
        self.draw_text(f"Orientation: {orient}", side_x + 24, 236, self.font, COL_ACCENT)
        self.draw_text(self.status, side_x + 24, 286, self.font, COL_TEXT)
        y = 340
        for name, length in FLEET_SPEC:
            ship = player.board.ships[name]
            mark = "ready" if ship.cells else "pending"
            self.draw_text(f"{name:<11} {length}  {mark}", side_x + 24, y, self.font, COL_DIM)
            y += 28

    def draw_handoff(self) -> None:
        assert self.game is not None
        self.draw_header("Hidden handoff", "The next player gets a private board view.")
        rect = pygame.Rect(WIDTH // 2 - 330, HEIGHT // 2 - 90, 660, 180)
        pygame.draw.rect(self.screen, COL_PANEL, rect, border_radius=8)
        pygame.draw.rect(self.screen, COL_GRID, rect, 1, border_radius=8)
        text = self.mid.render(self.handoff_text, True, COL_TEXT)
        self.screen.blit(text, text.get_rect(center=(WIDTH // 2, HEIGHT // 2 - 18)))
        hint = self.font.render("Press Enter when ready", True, COL_ACCENT)
        self.screen.blit(hint, hint.get_rect(center=(WIDTH // 2, HEIGHT // 2 + 32)))

    def draw_play(self, mouse: Coord) -> None:
        assert self.game is not None
        active_player = self.game.attacker()
        view_idx = 0 if self.game.mode == "hvc" else self.game.current
        view_player = self.game.players[view_idx]
        view_enemy = self.game.players[1 - view_idx]
        subtitle = "Fire on the left board. Your fleet is on the right."
        if self.state == "resolving":
            subtitle = "Missile resolving..."
        elif self.game.mode == "hvc" and not active_player.is_human:
            subtitle = "Computer is firing on your fleet."
        self.draw_header(
            f"{active_player.name}'s turn",
            subtitle,
        )
        if self.game.mode == "cvc":
            self.draw_ai_vs_ai(mouse)
            return
        self.draw_score_strip()

        reveal_enemy = self.state == "game_over"
        draw_board(
            self.screen,
            self.attack_rect,
            board=view_enemy.board,
            knowledge=view_player.attack_knowledge,
            font=self.small,
            reveal=reveal_enemy,
            show_mines=reveal_enemy,
        )
        draw_board(
            self.screen,
            self.own_rect,
            board=view_player.board,
            knowledge=None,
            font=self.small,
            reveal=True,
            show_mines=True,
        )
        self.draw_text("Attack board", self.attack_rect.x, self.attack_rect.y - 34, self.mid, COL_TEXT)
        self.draw_text("Own board", self.own_rect.x, self.own_rect.y - 34, self.mid, COL_TEXT)

        if self.state == "playing" and active_player.is_human:
            cell = cell_from_pos(self.attack_rect, mouse)
            if cell is not None and active_player.attack_knowledge[cell[0]][cell[1]] in (UNKNOWN, DISCLOSED, SUB_REVEAL):
                draw_cell_overlay(self.screen, self.attack_rect, cell, COL_ACCENT, 80)
        elif self.state == "relocate":
            cell = cell_from_pos(self.own_rect, mouse)
            if cell is not None:
                valid = active_player.board.can_relocate_submarine_to(cell, self.rotation_horizontal)
                draw_placement_preview(self.screen, self.own_rect, cell, 3, self.rotation_horizontal, valid)
        elif self.state == "spread":
            cell = cell_from_pos(self.attack_rect, mouse)
            if cell is not None:
                valid = spread_in_bounds(cell)
                color = COL_VALID if valid else COL_INVALID
                if valid:
                    for sc in spread_cells(cell):
                        draw_cell_overlay(self.screen, self.attack_rect, sc, color, 110)
                else:
                    draw_cell_overlay(self.screen, self.attack_rect, cell, color, 110)
        if self.state == "resolving":
            if self.pending_spread is not None:
                target_rect = self.attack_rect if self.pending_spread_player == view_idx else self.own_rect
                self.draw_spread_marker(target_rect, self.pending_spread)
            elif self.pending_result is not None:
                target_rect = self.attack_rect if self.pending_result_player == view_idx else self.own_rect
                self.draw_result_marker(target_rect, self.pending_result)

        side_x = 858
        self.draw_panel(side_x, 150, 282, 545)
        self.draw_text("Combat log", side_x + 18, 174, self.mid, COL_TEXT)
        y = 216
        for line in self.game.log[-6:]:
            self.draw_text(line, side_x + 18, y, self.small, COL_DIM)
            y += 30
        self.draw_stats_pair(side_x + 18, 405)
        self.draw_text(self.status, side_x + 18, 640, self.small, COL_TEXT)

        if active_player.is_human:
            sub_alive = active_player.board.ships["Submarine"].cells and not active_player.board.ships["Submarine"].is_sunk()
            if self.state == "playing":
                if active_player.board.can_relocate_submarine():
                    button = Button(pygame.Rect(side_x + 18, 700, 246, 42), "Relocate Submarine", "relocate")
                    button.draw(self.screen, self.font, mouse)
                    self.buttons.append(button)
                if sub_alive and active_player.spread_charges > 0:
                    label = f"Spread Missile ({active_player.spread_charges} left)"
                    button = Button(pygame.Rect(side_x + 18, 654, 246, 38), label, "spread")
                    button.draw(self.screen, self.small, mouse)
                    self.buttons.append(button)
            elif self.state == "relocate":
                orient = "Horizontal" if self.rotation_horizontal else "Vertical"
                self.draw_text(f"Relocating: {orient}", side_x + 18, 710, self.font, COL_ACCENT)
            elif self.state == "spread":
                button = Button(pygame.Rect(side_x + 18, 700, 246, 42), "Cancel Spread", "cancel_spread")
                button.draw(self.screen, self.font, mouse)
                self.buttons.append(button)
                self.draw_text(
                    f"Spread charges: {active_player.spread_charges}  "
                    f"streak: {active_player.consecutive_spreads}",
                    side_x + 18, 660, self.small, COL_ACCENT,
                )

    def draw_ai_vs_ai(self, mouse: Coord) -> None:
        assert self.game is not None
        p1, p2 = self.game.players
        self.draw_score_strip()
        draw_board(self.screen, self.ai_left_rect, p1.board, None, self.small, reveal=True, show_mines=True)
        draw_board(self.screen, self.ai_right_rect, p2.board, None, self.small, reveal=True, show_mines=True)
        if self.state == "resolving" and self.pending_result is not None:
            target_rect = self.ai_right_rect if self.pending_result_player == 0 else self.ai_left_rect
            self.draw_result_marker(target_rect, self.pending_result)
        self.draw_text(p1.name, self.ai_left_rect.x, self.ai_left_rect.y - 32, self.mid, COL_TEXT)
        self.draw_text(p2.name, self.ai_right_rect.x, self.ai_right_rect.y - 32, self.mid, COL_TEXT)
        self.draw_panel(758, 150, 370, 520)
        self.draw_text("Combat log", 780, 174, self.mid, COL_TEXT)
        y = 216
        for line in self.game.log[-7:]:
            self.draw_text(line, 780, y, self.small, COL_DIM)
            y += 30
        self.draw_stats_pair(780, 455)
        self.draw_text(self.status, 780, 610, self.small, COL_TEXT)

    def draw_score_strip(self) -> None:
        assert self.game is not None
        x = WIDTH - 410
        y = 18
        for i, player in enumerate(self.game.players):
            rect = pygame.Rect(x + i * 195, y, 180, 54)
            active = i == self.game.current and self.game.winner is None
            body = pygame.Surface(rect.size, pygame.SRCALPHA)
            body.fill((20, 36, 70, 220) if active else (10, 14, 28, 200))
            self.screen.blit(body, rect.topleft)
            edge = COL_ACCENT if active else (60, 90, 130)
            draw_glow_rect(self.screen, edge, rect, width=1, layers=2 if active else 1, radius=6)
            name = self.small.render(player.name, True, COL_TEXT)
            score_color = COL_ACCENT if active else COL_TEXT
            score = self.font.render(f"{player.stats.score} pts", True, score_color)
            detail = self.small.render(
                f"{player.stats.missiles_used} msl  {player.stats.hit_rate():.0f}% hit",
                True, COL_DIM,
            )
            self.screen.blit(name, (rect.x + 10, rect.y + 7))
            self.screen.blit(score, (rect.x + 98, rect.y + 5))
            self.screen.blit(detail, (rect.x + 10, rect.y + 31))

    def draw_stats_pair(self, x: int, y: int) -> None:
        assert self.game is not None
        self.draw_text("Scoreboard", x, y, self.mid, COL_TEXT)
        yy = y + 34
        for player in self.game.players:
            stats = player.stats
            color = COL_ACCENT if player is self.game.attacker() else COL_DIM
            self.draw_text(f"{player.name}: {stats.score} pts", x, yy, self.small, color)
            yy += 22
            self.draw_text(
                f"  {stats.missiles_used} msl  {stats.hits}H/{stats.misses}M  {stats.hit_rate():.0f}%",
                x,
                yy,
                self.small,
                COL_DIM,
            )
            yy += 22
            self.draw_text(
                f"  mines {stats.mines_hit}  sunk {stats.ships_sunk}  ace {stats.ace_hits}",
                x,
                yy,
                self.small,
                COL_DIM,
            )
            yy += 22
            if player.ammo_pools:
                yy = self._draw_ammo_line(player, x, yy) + 6
            else:
                yy += 6

    def _ammo_color(self, value: int, max_val: int) -> tuple[int, int, int]:
        """Color code for an ammo pool: green (healthy), yellow (warning),
        red (critical), dim (empty/sunk)."""
        if max_val <= 0:
            return COL_DIM
        if value <= 0:
            return COL_DIM
        ratio = value / max_val
        if ratio >= 0.5:
            return COL_VALID  # green
        if ratio >= 0.25:
            return COL_MINE   # yellow (warning)
        return COL_INVALID    # red (critical)

    def _draw_ammo_line(self, player: PlayerState, x: int, yy: int) -> int:
        """Draw a 'ammo: 77/77 (3 spd)' style line plus a per-ship colored bar.
        Returns the y position of the line's bottom."""
        pools = player.ammo_pools
        max_pools = RULE_ALLOCATIONS.get("v2") or {}
        total = sum(pools.values())
        max_total = sum(max_pools.values()) or 1
        spreads = player.spread_charges if not player.board.ships["Submarine"].is_sunk() else 0
        line = f"  ammo {total}/{max_total}  ({spreads} spd)"
        self.draw_text(line, x, yy, self.small, self._ammo_color(total, max_total))
        # per-ship colored bars: filled width = current / max
        bar_y = yy + 18
        bx = x + 12
        full_w = 28
        full_h = 8
        for ship_name in ("Carrier", "Battleship", "Cruiser", "Submarine", "Destroyer"):
            current = pools.get(ship_name, 0)
            max_v = max_pools.get(ship_name, 0)
            if max_v <= 0:
                continue
            color = self._ammo_color(current, max_v)
            pygame.draw.rect(self.screen, COL_PANEL_HI, (bx, bar_y, full_w, full_h), border_radius=2)
            fill_w = max(0, min(full_w, int(full_w * current / max(1, max_v))))
            if fill_w > 0:
                pygame.draw.rect(self.screen, color, (bx, bar_y, fill_w, full_h), border_radius=2)
            label_surf = self.small.render(ship_name[0], True, COL_DIM)
            self.screen.blit(label_surf, label_surf.get_rect(center=(bx + full_w // 2, bar_y + full_h + 8)))
            bx += full_w + 8
        return bar_y + full_h + 18

    def draw_stats(self, player: PlayerState, x: int, y: int) -> None:
        stats = player.stats
        self.draw_text("Stats", x, y, self.mid, COL_TEXT)
        rows = [
            f"Score       {stats.score}",
            f"Missiles    {stats.missiles_used}",
            f"Hits        {stats.hits}",
            f"Misses      {stats.misses}",
            f"Hit rate    {stats.hit_rate():.0f}%",
            f"Mines hit   {stats.mines_hit}",
            f"Ships sunk  {stats.ships_sunk}",
            f"Ace sinks   {stats.ace_hits}",
        ]
        yy = y + 34
        for row in rows:
            color = COL_TEXT if row.startswith("Score") else COL_DIM
            self.draw_text(row, x, yy, self.small, color)
            yy += 22

    def draw_result_marker(self, rect: pygame.Rect, result: FireResult) -> None:
        size = board_cell_size(rect)
        r, c = result.coord
        x = rect.x + c * size
        y = rect.y + r * size
        t = time.monotonic()
        pulse = 0.5 + 0.5 * math.sin(t * 18)
        if result.outcome == HIT:
            color = COL_HIT
            label = "SUNK" if result.sunk_ship else "HIT"
        elif result.outcome == MINE:
            color = COL_MINE
            label = "MINE"
        else:
            color = COL_MISS
            label = "MISS"
        radius = int(size * ((0.75 if result.sunk_ship else 0.55) + pulse * 0.18))
        pygame.draw.circle(self.screen, color, (x + size // 2, y + size // 2), radius, 3)
        if result.sunk_ship:
            for i in range(12):
                angle = i * math.tau / 12 + pulse * 0.3
                inner = radius + 4
                outer = radius + 18
                start = (x + size // 2 + int(math.cos(angle) * inner), y + size // 2 + int(math.sin(angle) * inner))
                end = (x + size // 2 + int(math.cos(angle) * outer), y + size // 2 + int(math.sin(angle) * outer))
                pygame.draw.line(self.screen, color, start, end, 2)
        text = self.mid.render(label, True, color)
        self.screen.blit(text, text.get_rect(center=(x + size // 2, y - 18)))
        if result.sunk_ship:
            ship_text = self.small.render(result.sunk_ship.upper(), True, COL_TEXT)
            self.screen.blit(ship_text, ship_text.get_rect(center=(x + size // 2, y + size + 18)))
        start_x = rect.x - 24
        start_y = rect.y + size * BOARD_SIZE + 24
        progress = min(1.0, max(0.0, (t - (self.impact_sound_time - 0.22)) / 0.22))
        mx = int(start_x + (x + size // 2 - start_x) * progress)
        my = int(start_y + (y + size // 2 - start_y) * progress)
        pygame.draw.line(self.screen, COL_ACCENT, (start_x, start_y), (mx, my), 2)
        pygame.draw.circle(self.screen, COL_ACCENT, (mx, my), 5)

    def draw_spread_marker(self, rect: pygame.Rect, sr: SpreadResult) -> None:
        size = board_cell_size(rect)
        now = time.monotonic()
        tr, tc = sr.top_left
        box_x = rect.x + tc * size
        box_y = rect.y + tr * size
        # 2x2 box outline pulse
        pulse = 0.5 + 0.5 * math.sin(now * 14)
        outline_w = 2 if pulse < 0.5 else 3
        pygame.draw.rect(self.screen, COL_ACCENT, (box_x, box_y, size * 2, size * 2), outline_w)
        # Missile trail toward the center of the 2x2
        start_x = rect.x - 24
        start_y = rect.y + size * BOARD_SIZE + 24
        end_x = box_x + size
        end_y = box_y + size
        first_reveal = self.spread_reveal_times[0] if self.spread_reveal_times else now
        trail_start = first_reveal - 0.22
        progress = min(1.0, max(0.0, (now - trail_start) / 0.22))
        mx = int(start_x + (end_x - start_x) * progress)
        my = int(start_y + (end_y - start_y) * progress)
        pygame.draw.line(self.screen, COL_ACCENT, (start_x, start_y), (mx, my), 2)
        pygame.draw.circle(self.screen, COL_ACCENT, (mx, my), 5)
        # Per-cell impact rings, revealed in sequence
        for i, cr in enumerate(sr.cell_results):
            if i >= len(self.spread_reveal_times):
                continue
            if now < self.spread_reveal_times[i]:
                continue
            if cr.invalid:
                continue
            r, c = cr.coord
            cx = rect.x + c * size + size // 2
            cy = rect.y + r * size + size // 2
            if cr.sunk_ship:
                color = COL_HIT
                label = "SUNK"
            elif cr.outcome == HIT:
                color = COL_HIT
                label = "HIT"
            elif cr.outcome == MINE:
                color = COL_MINE
                label = "MINE"
            else:
                color = COL_MISS
                label = "MISS"
            age = now - self.spread_reveal_times[i]
            radius = int(size * 0.42) + int(min(1.0, age / 0.4) * size * 0.10)
            pygame.draw.circle(self.screen, color, (cx, cy), radius, 3)
            if cr.sunk_ship:
                text = self.small.render(label, True, color)
                self.screen.blit(text, text.get_rect(center=(cx, cy - size // 2 - 10)))

    def draw_gameover(self) -> None:
        assert self.game is not None
        assert self.game.winner is not None
        # Light tint so revealed fleet positions stay readable behind the panel.
        overlay = pygame.Surface((WIDTH, HEIGHT), pygame.SRCALPHA)
        overlay.fill((0, 0, 0, 70))
        self.screen.blit(overlay, (0, 0))
        # Panel sits below the boards (boards end ~y=530) so ships remain visible.
        rect = pygame.Rect(WIDTH // 2 - 320, HEIGHT - 175, 640, 150)
        pygame.draw.rect(self.screen, COL_PANEL, rect, border_radius=8)
        pygame.draw.rect(self.screen, COL_ACCENT, rect, 2, border_radius=8)
        winner = self.game.players[self.game.winner]
        loser = self.game.players[1 - self.game.winner]
        text = self.big.render(f"{winner.name} wins", True, COL_TEXT)
        self.screen.blit(text, text.get_rect(center=(WIDTH // 2, rect.y + 36)))
        # Surface the reason so "out of ammo" / "out of score" / "fleet sunk" reads.
        reason = "fleet sunk"
        if loser.stats.score <= 0:
            reason = "out of command score"
        elif loser.ammo_pools and not loser.has_ammo():
            reason = "out of ammo"
        sub = self.font.render(f"{loser.name}: {reason}", True, COL_DIM)
        self.screen.blit(sub, sub.get_rect(center=(WIDTH // 2, rect.y + 78)))
        hint = self.font.render("Press R to play again — Esc to quit", True, COL_ACCENT)
        self.screen.blit(hint, hint.get_rect(center=(WIDTH // 2, rect.y + 118)))

    def draw_header(self, title: str, subtitle: str) -> None:
        bar = pygame.Surface((WIDTH, 92), pygame.SRCALPHA)
        bar.fill((6, 10, 24, 200))
        self.screen.blit(bar, (0, 0))
        pygame.draw.line(self.screen, COL_ACCENT, (0, 91), (WIDTH, 91), 1)
        glow = render_glow_text(self.big, title, COL_ACCENT, glow_alpha=80)
        self.screen.blit(glow, (36, 18))
        self.draw_text(subtitle, 44, 64, self.font, COL_DIM)

    def draw_panel(self, x: int, y: int, w: int, h: int) -> None:
        body = pygame.Surface((w, h), pygame.SRCALPHA)
        body.fill((10, 16, 32, 210))
        self.screen.blit(body, (x, y))
        draw_glow_rect(self.screen, COL_ACCENT, pygame.Rect(x, y, w, h), width=1, layers=2, radius=8)

    def draw_text(self, text: str, x: int, y: int, font: pygame.font.Font, color: tuple[int, int, int]) -> None:
        surf = font.render(text, True, color)
        self.screen.blit(surf, (x, y))


def board_cell_size(rect: pygame.Rect) -> int:
    return min(rect.w, rect.h) // BOARD_SIZE


def cell_from_pos(rect: pygame.Rect, pos: Coord) -> Optional[Coord]:
    size = board_cell_size(rect)
    board_w = size * BOARD_SIZE
    board_h = size * BOARD_SIZE
    inner = pygame.Rect(rect.x, rect.y, board_w, board_h)
    if not inner.collidepoint(pos):
        return None
    x, y = pos
    return ((y - rect.y) // size, (x - rect.x) // size)


_OVERLAY_CACHE: dict[tuple[str, int, int], pygame.Surface] = {}


def scanline_overlay(width: int, height: int) -> pygame.Surface:
    key = ("scan", width, height)
    cached = _OVERLAY_CACHE.get(key)
    if cached is not None:
        return cached
    surf = pygame.Surface((width, height), pygame.SRCALPHA)
    for y in range(0, height, 2):
        surf.fill(COL_SCAN, pygame.Rect(0, y, width, 1))
    _OVERLAY_CACHE[key] = surf
    return surf


def vignette_overlay(width: int, height: int) -> pygame.Surface:
    key = ("vignette", width, height)
    cached = _OVERLAY_CACHE.get(key)
    if cached is not None:
        return cached
    surf = pygame.Surface((width, height), pygame.SRCALPHA)
    edge = 110
    for i in range(edge):
        a = int(95 * (1 - i / edge) ** 2)
        pygame.draw.rect(surf, (0, 0, 0, a), pygame.Rect(i, i, width - 2 * i, height - 2 * i), 1)
    _OVERLAY_CACHE[key] = surf
    return surf


def draw_glow_circle(
    surface: pygame.Surface,
    color: tuple[int, int, int],
    center: Coord,
    radius: int,
    layers: int = 3,
    fill: bool = True,
) -> None:
    cx, cy = center
    pad = radius + layers * 5 + 2
    glow = pygame.Surface((pad * 2, pad * 2), pygame.SRCALPHA)
    for i in range(layers, 0, -1):
        a = int(60 * (i / layers) ** 1.4)
        pygame.draw.circle(glow, (*color, a), (pad, pad), radius + i * 4)
    surface.blit(glow, (cx - pad, cy - pad))
    if fill:
        pygame.draw.circle(surface, color, (cx, cy), radius)
    else:
        pygame.draw.circle(surface, color, (cx, cy), radius, 2)


def draw_glow_rect(
    surface: pygame.Surface,
    color: tuple[int, int, int],
    rect: pygame.Rect,
    width: int = 2,
    layers: int = 2,
    radius: int = 6,
) -> None:
    pad = layers * 4 + 2
    glow = pygame.Surface((rect.w + pad * 2, rect.h + pad * 2), pygame.SRCALPHA)
    for i in range(layers, 0, -1):
        a = int(50 * (i / layers) ** 1.4)
        pygame.draw.rect(
            glow,
            (*color, a),
            pygame.Rect(pad - i * 2, pad - i * 2, rect.w + i * 4, rect.h + i * 4),
            width=width + i,
            border_radius=radius + i,
        )
    surface.blit(glow, (rect.x - pad, rect.y - pad))
    pygame.draw.rect(surface, color, rect, width=width, border_radius=radius)


def render_glow_text(
    font: pygame.font.Font,
    text: str,
    color: tuple[int, int, int],
    glow_alpha: int = 70,
) -> pygame.Surface:
    base = font.render(text, True, color)
    w, h = base.get_size()
    pad = 6
    out = pygame.Surface((w + pad * 2, h + pad * 2), pygame.SRCALPHA)
    halo = font.render(text, True, color)
    halo.set_alpha(glow_alpha)
    for dx, dy in ((-2, 0), (2, 0), (0, -2), (0, 2), (-1, -1), (1, 1), (-1, 1), (1, -1)):
        out.blit(halo, (pad + dx, pad + dy))
    out.blit(base, (pad, pad))
    return out


def draw_glow_hit(screen: pygame.Surface, x: int, y: int, size: int, color: tuple[int, int, int]) -> None:
    pad = max(7, size // 4)
    glow = pygame.Surface((size, size), pygame.SRCALPHA)
    pygame.draw.line(glow, (*color, 70), (pad, pad), (size - pad, size - pad), 7)
    pygame.draw.line(glow, (*color, 70), (size - pad, pad), (pad, size - pad), 7)
    screen.blit(glow, (x, y))
    pygame.draw.line(screen, color, (x + pad, y + pad), (x + size - pad, y + size - pad), 3)
    pygame.draw.line(screen, color, (x + size - pad, y + pad), (x + pad, y + size - pad), 3)


# alias kept for any internal callers
draw_hit = draw_glow_hit


def draw_board(
    screen: pygame.Surface,
    rect: pygame.Rect,
    board: Board,
    knowledge: Optional[list[list[str]]],
    font: pygame.font.Font,
    reveal: bool,
    show_mines: bool,
) -> None:
    size = board_cell_size(rect)
    frame = pygame.Rect(rect.x - 32, rect.y - 26, size * BOARD_SIZE + 58, size * BOARD_SIZE + 52)
    pygame.draw.rect(screen, COL_PANEL, frame, border_radius=8)
    pygame.draw.rect(screen, COL_ACCENT, frame, 1, border_radius=8)

    for c in range(BOARD_SIZE):
        label = font.render(chr(ord("A") + c), True, COL_ACCENT)
        screen.blit(label, (rect.x + c * size + size // 2 - label.get_width() // 2, rect.y - 20))
    for r in range(BOARD_SIZE):
        label = font.render(str(r + 1), True, COL_ACCENT)
        screen.blit(label, (rect.x - 24, rect.y + r * size + size // 2 - label.get_height() // 2))

    # Water tiles (very dark alternating)
    for r in range(BOARD_SIZE):
        for c in range(BOARD_SIZE):
            x = rect.x + c * size
            y = rect.y + r * size
            water_color = COL_WATER if (r + c) % 2 == 0 else COL_WATER_DARK
            pygame.draw.rect(screen, water_color, pygame.Rect(x, y, size - 1, size - 1))

    # Faint grid lines
    for i in range(BOARD_SIZE + 1):
        y = rect.y + i * size
        pygame.draw.line(screen, COL_GRID, (rect.x, y), (rect.x + size * BOARD_SIZE, y), 1)
        x = rect.x + i * size
        pygame.draw.line(screen, COL_GRID, (x, rect.y), (x, rect.y + size * BOARD_SIZE), 1)

    # Ships: dark fill + neon glow outline
    if reveal:
        for ship in board.ships.values():
            if not ship.cells:
                continue
            edge = COL_SUBMARINE if ship.is_submarine else COL_SHIP
            sunk = ship.is_sunk()
            outline = COL_SUNK if sunk else edge
            for cr, cc in ship.cells:
                x = rect.x + cc * size
                y = rect.y + cr * size
                fill = (60, 16, 24) if sunk else ((34, 12, 50) if ship.is_submarine else (10, 30, 50))
                pygame.draw.rect(screen, fill, pygame.Rect(x + 2, y + 2, size - 5, size - 5), border_radius=3)
            rows = [r for r, _ in ship.cells]
            cols = [c for _, c in ship.cells]
            x0 = rect.x + min(cols) * size + 2
            y0 = rect.y + min(rows) * size + 2
            w = (max(cols) - min(cols) + 1) * size - 5
            h = (max(rows) - min(rows) + 1) * size - 5
            draw_glow_rect(screen, outline, pygame.Rect(x0, y0, w, h), width=2, layers=2, radius=5)
            if ship.is_submarine and not sunk:
                cx = x0 + w // 2
                cy = y0 + h // 2
                pygame.draw.circle(screen, edge, (cx, cy), max(3, size // 8), 1)

    # Mines (revealed): glowing yellow orbs
    if show_mines and reveal:
        for r in range(BOARD_SIZE):
            for c in range(BOARD_SIZE):
                if board.grid[r][c].has_mine:
                    x = rect.x + c * size
                    y = rect.y + r * size
                    draw_glow_circle(screen, COL_MINE, (x + size // 2, y + size // 2), max(5, size // 5), layers=2)

    # Markers from knowledge / cell.result
    for r in range(BOARD_SIZE):
        for c in range(BOARD_SIZE):
            cell = board.grid[r][c]
            x = rect.x + c * size
            y = rect.y + r * size
            cx, cy = x + size // 2, y + size // 2
            mark = knowledge[r][c] if knowledge is not None else cell.result
            if mark == MISS:
                pygame.draw.circle(screen, COL_MISS, (cx, cy), max(3, size // 9))
                pygame.draw.circle(screen, COL_DIM, (cx, cy), max(3, size // 9), 1)
            elif mark == HIT:
                draw_glow_hit(screen, x, y, size, COL_HIT)
            elif mark == SUNK:
                pygame.draw.rect(screen, COL_SUNK, pygame.Rect(x + 4, y + 4, size - 9, size - 9), border_radius=3)
                draw_glow_hit(screen, x, y, size, COL_HIT)
            elif mark == MINE:
                draw_glow_circle(screen, COL_MINE, (cx, cy), max(5, size // 6), layers=3)
                draw_glow_hit(screen, x, y, size, COL_MINE)
            elif mark == DISCLOSED:
                pulse = (pygame.time.get_ticks() % 900) / 900.0
                a = int(70 + 50 * abs(0.5 - pulse) * 2)
                glow = pygame.Surface((size, size), pygame.SRCALPHA)
                pygame.draw.rect(glow, (*COL_ACCENT, a), pygame.Rect(7, 7, size - 15, size - 15), border_radius=4)
                screen.blit(glow, (x, y))
                pygame.draw.rect(screen, COL_ACCENT, pygame.Rect(x + 7, y + 7, size - 15, size - 15), 2, border_radius=4)
            elif mark == SUB_REVEAL:
                pulse = (pygame.time.get_ticks() % 700) / 700.0
                a = int(80 + 60 * abs(0.5 - pulse) * 2)
                glow = pygame.Surface((size, size), pygame.SRCALPHA)
                pygame.draw.rect(glow, (*COL_SUBMARINE, a), pygame.Rect(5, 5, size - 11, size - 11), border_radius=4)
                screen.blit(glow, (x, y))
                pygame.draw.rect(screen, COL_SUBMARINE, pygame.Rect(x + 5, y + 5, size - 11, size - 11), 2, border_radius=4)
                # crosshair to suggest a sonar contact
                pygame.draw.line(screen, COL_SUBMARINE, (x + size // 2, y + 8), (x + size // 2, y + size - 8), 1)
                pygame.draw.line(screen, COL_SUBMARINE, (x + 8, y + size // 2), (x + size - 8, y + size // 2), 1)


def draw_cell_overlay(
    screen: pygame.Surface,
    rect: pygame.Rect,
    cell: Coord,
    color: tuple[int, int, int],
    alpha: int,
) -> None:
    size = board_cell_size(rect)
    r, c = cell
    surf = pygame.Surface((size - 1, size - 1), pygame.SRCALPHA)
    surf.fill((*color, alpha))
    screen.blit(surf, (rect.x + c * size, rect.y + r * size))


def draw_placement_preview(
    screen: pygame.Surface,
    rect: pygame.Rect,
    start: Coord,
    length: int,
    horizontal: bool,
    valid: bool,
) -> None:
    color = COL_VALID if valid else COL_INVALID
    r, c = start
    for i in range(length):
        rr = r if horizontal else r + i
        cc = c + i if horizontal else c
        if in_bounds(rr, cc):
            draw_cell_overlay(screen, rect, (rr, cc), color, 120)


def run_text_smoke(seed: int = 7) -> None:
    game = GameState("cvc", seed=seed)
    for player in game.players:
        assert player.controller is not None
        player.controller.setup(player)
        assert player.setup_complete()
    turns = 0
    while game.winner is None and turns < 400:
        player = game.attacker()
        assert player.controller is not None
        action, coord, horizontal = player.controller.choose_action(game)
        if action == "relocate" and coord is not None:
            game.apply_relocate(coord, horizontal)
        elif action == "spread" and coord is not None:
            game.apply_spread(coord)
        elif coord is not None:
            game.apply_fire(coord)
        turns += 1
    print(f"smoke turns={turns} winner={game.players[game.winner].name if game.winner is not None else 'none'}")


def run_scenario_tests() -> int:
    """Targeted unit-style tests for the spread + sonar reveal mechanic.

    Returns the number of failures (0 = all passed). Exercises every branch
    of `_resolve_pending_reveal` since no benchmark bot currently does."""

    failures: list[str] = []

    def expect(condition: bool, msg: str) -> None:
        if condition:
            print(f"  ok   {msg}")
        else:
            failures.append(msg)
            print(f"  FAIL {msg}")

    def deterministic_setup(player: PlayerState) -> None:
        """Fixed layout: ships hugging col 0-4 of even rows, submarine at
        (8, 5..7), mines at the corners. Leaves rows 0-3 cols 6-9 as open
        water so spreads can land legitimately, and keeps the submarine
        far from the spread targets so its hit_cells stay empty."""
        player.board.place_ship("Carrier", (0, 0), True)
        player.board.place_ship("Battleship", (2, 0), True)
        player.board.place_ship("Cruiser", (4, 0), True)
        player.board.place_ship("Destroyer", (6, 0), True)
        player.board.place_ship("Submarine", (8, 5), True)
        player.board.place_mine((9, 9))
        player.board.place_mine((9, 0))
        player.setup_ship_index = len(FLEET_SPEC)
        player.setup_mines_placed = MINE_COUNT

    def fresh_game(seed: int = 1) -> GameState:
        game = GameState("cvc", seed=seed)
        for player in game.players:
            deterministic_setup(player)
        return game

    def reveal_count(game: GameState, viewer_idx: int) -> int:
        kn = game.players[viewer_idx].attack_knowledge
        return sum(
            1 for r in range(BOARD_SIZE) for c in range(BOARD_SIZE)
            if kn[r][c] == SUB_REVEAL
        )

    print("=== reveal scenario tests ===")

    # --- 1: 2 consecutive spreads trigger sonar reveal ---
    print("\nscenario 1: overuse triggers sonar reveal")
    g = fresh_game(seed=1)
    g.current = 0
    g.apply_spread((0, 6))
    expect(g.players[0].consecutive_spreads == 1, "consecutive_spreads=1 after 1st spread")
    expect(not g.players[0].sub_disclosed_pending, "no pending reveal yet")
    g.current = 0
    g.apply_spread((2, 6))
    expect(g.players[0].consecutive_spreads == 2, "consecutive_spreads=2 after 2nd spread")
    expect(g.players[0].sub_disclosed_pending, "sub_disclosed_pending=True")
    expect(reveal_count(g, 1) > 0, f"opponent sees SUB_REVEAL marks ({reveal_count(g, 1)} cells)")

    # --- 2: interrupted sequence (spread, fire, spread) does NOT trigger reveal ---
    print("\nscenario 2: interrupted sequence does not trigger reveal")
    g = fresh_game(seed=2)
    g.current = 0
    g.apply_spread((0, 6))
    expect(g.players[0].consecutive_spreads == 1, "consecutive_spreads=1 after spread")
    g.current = 0
    g.apply_fire((4, 6))  # single shot at empty water
    expect(g.players[0].consecutive_spreads == 0, "consecutive_spreads reset to 0 after fire")
    g.current = 0
    g.apply_spread((2, 6))
    expect(g.players[0].consecutive_spreads == 1, "consecutive_spreads=1 (counter advanced from 0)")
    expect(not g.players[0].sub_disclosed_pending, "no reveal triggered (interrupted)")

    # --- 3: opponent HITS sub during reveal — relocation NOT restored ---
    print("\nscenario 3: opponent hits sub during reveal => no relocation restore")
    g = fresh_game(seed=3)
    g.players[0].board.ships["Submarine"].relocated = True  # already used
    g.current = 0; g.apply_spread((0, 6))
    g.current = 0; g.apply_spread((2, 6))
    expect(g.players[0].sub_disclosed_pending, "reveal triggered")
    sub_cells = list(g.players[0].board.ships["Submarine"].cells)
    g.current = 1
    fr = g.apply_fire(sub_cells[0])  # opponent hits the sub
    expect(fr.outcome == HIT, "opponent's shot was a hit")
    expect(g.players[0].board.ships["Submarine"].relocated is True,
           "sub.relocated stays True (no restore on hit)")
    expect(not g.players[0].sub_disclosed_pending, "sub_disclosed_pending cleared")
    expect(reveal_count(g, 1) == 0, "SUB_REVEAL marks cleared")

    # --- 4: opponent MISSES sub during reveal — relocation restored ---
    print("\nscenario 4: opponent misses sub during reveal => relocation restored")
    g = fresh_game(seed=4)
    g.players[0].board.ships["Submarine"].relocated = True
    g.current = 0; g.apply_spread((0, 6))
    g.current = 0; g.apply_spread((2, 6))
    expect(g.players[0].sub_disclosed_pending, "reveal triggered")
    g.current = 1
    fr = g.apply_fire((0, 9))  # far from sub at (8, 5..7)
    expect(fr.outcome == MISS, "opponent's shot was a miss")
    expect(g.players[0].board.ships["Submarine"].relocated is False,
           "sub.relocated restored to False (near-miss)")
    expect(not g.players[0].sub_disclosed_pending, "sub_disclosed_pending cleared")
    expect(reveal_count(g, 1) == 0, "SUB_REVEAL marks cleared")

    # --- 5: opponent RELOCATES own sub instead of firing — also clears + restores ---
    print("\nscenario 5: opponent relocates own sub => A's reveal clears + relocation restored")
    g = fresh_game(seed=5)
    g.players[0].board.ships["Submarine"].relocated = True
    g.current = 0; g.apply_spread((0, 6))
    g.current = 0; g.apply_spread((2, 6))
    expect(g.players[0].sub_disclosed_pending, "reveal triggered")
    g.current = 1
    ok = g.apply_relocate((5, 5), True)  # opponent moves own sub to (5, 5..7)
    expect(ok, "opponent's relocation succeeded")
    expect(g.players[0].board.ships["Submarine"].relocated is False,
           "A's sub.relocated restored (no attack on A's sub)")
    expect(not g.players[0].sub_disclosed_pending, "sub_disclosed_pending cleared")
    expect(reveal_count(g, 1) == 0, "SUB_REVEAL marks cleared")

    print()
    if failures:
        print(f"=== {len(failures)} failure(s) ===")
        for f in failures:
            print(f" - {f}")
    else:
        print("=== all scenarios passed ===")
    return len(failures)


def _import_bot(path: str):
    import importlib.util
    spec = importlib.util.spec_from_file_location("bot_module", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"could not load bot at {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if not hasattr(module, "new_game") or not hasattr(module, "move"):
        raise AttributeError(
            f"bot at {path} must define new_game(config) and move(state, observation)"
        )
    return module


def _format_kv(key: str, value) -> str:
    return f"{key + ':':<18}{value}"


def _play_one(
    bot_module,
    model: str,
    game_seed: int,
    depth: int,
    max_turns: int = 600,
    on_event=None,
    opponent_module=None,
    opponent_name: str = "",
    rule: str = "v1",
) -> dict:
    """Play one bot-vs-(ComputerController or bot) game.

    If `opponent_module` is provided, player 1 is a BotController loaded from
    that module (LLM-vs-LLM mode). Otherwise player 1 stays as the depth-N
    ComputerController set up by GameState.

    `rule` selects the rule set ("v1" classic, "v2" with per-ship ammo).

    on_event(game, phase) is called with phase in {"start", "turn", "end"}.
    """
    game = GameState("cvc", seed=game_seed, opp_depth=depth)
    bot_seed = game.rng.randrange(1 << 30)
    game.players[0].name = model
    game.players[0].controller = BotController(bot_module, seed=bot_seed, name=model)
    if opponent_module is not None:
        opp_seed = game.rng.randrange(1 << 30)
        opp_label = opponent_name or "opponent"
        game.players[1].name = opp_label
        game.players[1].controller = BotController(
            opponent_module, seed=opp_seed, name=opp_label
        )
    else:
        game.players[1].name = f"Computer(d{depth})"
    # Rule v2: initialize ammo pools after controllers are set up but before play
    alloc = RULE_ALLOCATIONS.get(rule)
    if alloc:
        for player in game.players:
            player.ammo_pools = dict(alloc)
    for player in game.players:
        assert player.controller is not None
        player.controller.setup(player)
    if on_event is not None:
        on_event(game, "start")
    turns = 0
    while game.winner is None and turns < max_turns:
        attacker = game.attacker()
        assert attacker.controller is not None
        action, coord, horizontal = attacker.controller.choose_action(game)
        if action == "relocate" and coord is not None:
            ok = game.apply_relocate(coord, horizontal)
            if not ok:
                # Treat invalid relocation as a forfeited turn (still a no-op fire on a legal cell)
                legal = game.defender().board.legal_fire_cells()
                if legal:
                    game.apply_fire(legal[0])
        elif action == "spread" and coord is not None:
            sr = game.apply_spread(coord)
            if sr.invalid:
                legal = game.defender().board.legal_fire_cells()
                if legal:
                    game.apply_fire(legal[0])
        elif coord is not None:
            game.apply_fire(coord)
        else:
            legal = game.defender().board.legal_fire_cells()
            if legal:
                game.apply_fire(legal[0])
        turns += 1
        if on_event is not None:
            on_event(game, "turn")
    if on_event is not None:
        on_event(game, "end")
    bot_player = game.players[0]
    bot_out_of_ammo = bool(bot_player.ammo_pools) and not bot_player.has_ammo()
    return {
        "won": game.winner == 0,
        "lost_by_score": game.winner == 1 and bot_player.stats.score <= 0,
        "lost_by_ammo": game.winner == 1 and bot_out_of_ammo,
        "score": bot_player.stats.score,
        "missiles": bot_player.stats.missiles_used,
        "hit_rate": bot_player.stats.hit_rate(),
        "mines_hit": bot_player.stats.mines_hit,
        "ships_sunk": bot_player.stats.ships_sunk,
        "spreads_fired": bot_player.stats.spreads_fired,
        "ammo_lost": bot_player.ammo_lost,
        "turns": turns,
        "timed_out": game.winner is None,
    }


# Recording cadence
RECORD_FPS = 30
FRAMES_GAME_INTRO = 12     # hold initial board state per game
FRAMES_PER_TURN = 4        # short hold per action
FRAMES_GAME_END_HOLD = 60  # hold the final state at game over


def _setup_recording_renderer(model: str, run: str, out_dir: str, timestamp: str):
    """Create a headless renderer + imageio writer. Returns (renderer, writer, mp4_path)."""
    os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
    os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
    mp4_path = os.path.join(out_dir, f"{timestamp}_{model}_{run}.mp4")
    writer = imageio.get_writer(
        mp4_path,
        fps=RECORD_FPS,
        codec="libx264",
        quality=7,
        macro_block_size=1,
    )
    renderer = BattleshipApp()
    return renderer, writer, mp4_path


def run_benchmark(args) -> None:
    bot_module = _import_bot(args.bot)
    opponent_module = None
    opponent_name = ""
    if getattr(args, "opponent", None):
        opponent_module = _import_bot(args.opponent)
        opponent_name = getattr(args, "opponent_name", "") or os.path.splitext(
            os.path.basename(args.opponent)
        )[0]
        print(
            f"benchmark: {args.bot} ({args.model}) vs {args.opponent} ({opponent_name})"
            f"  games={args.games} seed={args.seed}"
        )
    else:
        print(f"benchmark: {args.bot} model={args.model} run={args.run} games={args.games} seed={args.seed} depth={args.depth}")

    out_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "battleship_benchmark")
    os.makedirs(out_dir, exist_ok=True)
    timestamp = time.strftime("%Y%m%d%H%M%S")

    record = HAS_IMAGEIO and not args.no_record
    if not args.no_record and not HAS_IMAGEIO:
        print("note: imageio not installed — continuing without mp4 recording (pip install imageio imageio-ffmpeg)")
    renderer = None
    writer = None
    mp4_path = None
    on_event = None
    if record:
        try:
            renderer, writer, mp4_path = _setup_recording_renderer(
                args.model, args.run, out_dir, timestamp
            )
            print(f"recording to: {mp4_path}")
        except Exception as exc:
            print(f"warning: could not initialize mp4 writer ({exc}); continuing without recording")
            record = False
            renderer = None
            writer = None

        if record and renderer is not None and writer is not None:
            def on_event(game, phase):
                renderer.game = game
                if phase == "start":
                    renderer.state = "playing"
                    renderer.prev_scores = {0: START_SCORE, 1: START_SCORE}
                    renderer.score_pops = []
                    renderer.capture_frames(writer, frames=FRAMES_GAME_INTRO)
                elif phase == "turn":
                    renderer.state = "playing" if game.winner is None else "game_over"
                    renderer.capture_frames(writer, frames=FRAMES_PER_TURN)
                elif phase == "end":
                    renderer.state = "game_over"
                    renderer.capture_frames(writer, frames=FRAMES_GAME_END_HOLD)

    games_results: list[dict] = []
    for i in range(args.games):
        game_seed = args.seed * 1_000_003 + i
        result = _play_one(
            bot_module, args.model, game_seed, args.depth, on_event=on_event,
            opponent_module=opponent_module, opponent_name=opponent_name,
            rule=getattr(args, "rule", "v1"),
        )
        outcome = "WIN" if result["won"] else ("TIMEOUT" if result["timed_out"] else "LOSS")
        print(
            f"  game {i + 1:>3}/{args.games}  {outcome:<7} "
            f"score={result['score']:>4}  missiles={result['missiles']:>3}  "
            f"hit%={result['hit_rate']:>5.1f}  mines={result['mines_hit']}"
        )
        games_results.append(result)

    if writer is not None:
        try:
            writer.close()
            print(f"recorded: {mp4_path}")
        except Exception as exc:
            print(f"warning: writer.close() failed: {exc}")

    n = len(games_results) or 1
    won = sum(1 for r in games_results if r["won"])
    lost_by_score = sum(1 for r in games_results if r["lost_by_score"])
    lost_by_ammo = sum(1 for r in games_results if r.get("lost_by_ammo"))
    total_score = sum(r["score"] for r in games_results)

    rule = getattr(args, "rule", "v1")
    block_lines = [
        "=== BATTLESHIP BENCHMARK RESULT ===",
        _format_kv("model", args.model),
        _format_kv("run", args.run),
        _format_kv("seed", args.seed),
        _format_kv("depth", args.depth),
    ]
    # Surface the depth-4 algorithm version — useful when the depth-4 algo
    # is iterated across rounds (see the skill in .claude/skills/).
    if not getattr(args, "opponent", None):
        if args.depth >= 5:
            block_lines.append(_format_kv("depth_5_version", DEPTH5_VERSION))
        elif args.depth == 4:
            block_lines.append(_format_kv("depth_4_version", DEPTH4_VERSION))
    block_lines.extend([
        _format_kv("rule", rule),
        _format_kv("games", n),
        _format_kv("won", f"{won} / {n}"),
        _format_kv("lost_by_score", f"{lost_by_score} / {n}"),
    ])
    if rule != "v1":
        block_lines.append(_format_kv("lost_by_ammo", f"{lost_by_ammo} / {n}"))
    block_lines.extend([
        _format_kv("mean_score", f"{total_score / n:.2f}"),
        _format_kv("mean_missiles", f"{sum(r['missiles'] for r in games_results) / n:.2f}"),
        _format_kv("mean_hit_rate", f"{sum(r['hit_rate'] for r in games_results) / n:.2f}"),
        _format_kv("mean_mines_hit", f"{sum(r['mines_hit'] for r in games_results) / n:.2f}"),
        _format_kv("mean_ships_sunk", f"{sum(r['ships_sunk'] for r in games_results) / n:.2f}"),
        _format_kv("mean_spreads", f"{sum(r['spreads_fired'] for r in games_results) / n:.2f}"),
    ])
    if rule != "v1":
        block_lines.append(_format_kv(
            "mean_ammo_lost",
            f"{sum(r.get('ammo_lost', 0) for r in games_results) / n:.2f}",
        ))
    block_lines.extend([
        _format_kv("mean_turns", f"{sum(r['turns'] for r in games_results) / n:.2f}"),
        _format_kv("score", total_score),
        "===",
    ])
    block = "\n".join(block_lines)
    print()
    print(block)

    txt_path = os.path.join(out_dir, f"{timestamp}_{args.model}_{args.run}.txt")
    with open(txt_path, "w", encoding="utf-8") as f:
        f.write(block + "\n")
    print(f"saved: {txt_path}")


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Battleship: Mines & Submarines")
    parser.add_argument("--smoke", action="store_true", help="run a fast headless rules smoke test")
    parser.add_argument("--scenarios", action="store_true", help="run targeted scenario tests for the spread + sonar reveal mechanic")
    parser.add_argument("--bot", help="path to bot .py (Protocol A: new_game/move)")
    parser.add_argument("--model", default="bot", help="model label for output files")
    parser.add_argument("--run", default="v1", help="run tag (e.g. v1, v2, best)")
    parser.add_argument("--games", type=int, default=10, help="number of games to play")
    parser.add_argument("--seed", type=int, default=42, help="base RNG seed (game i uses seed*1_000_003 + i)")
    parser.add_argument("--no-record", action="store_true", help="skip mp4 recording (currently a no-op; reserved)")
    parser.add_argument("--depth", type=int, default=3, choices=(1, 2, 3, 4, 5), help="opponent strength: 1 random, 2 parity, 3 parity+chase+relocate, 4 probability-map+spread, 5 depth-4 engine + randomized unpredictable placement (live ratchet tier)")
    parser.add_argument("--opponent", help="path to opponent bot .py for LLM-vs-LLM CvC mode (overrides --depth)")
    parser.add_argument("--opponent-name", default="", help="display name for the opponent bot (defaults to its filename)")
    parser.add_argument("--rule", default="v1", choices=tuple(RULE_ALLOCATIONS.keys()), help="rule set: v1 classic, v2 per-ship ammo (77 normal + 3 special)")
    args = parser.parse_args()
    if args.smoke:
        run_text_smoke()
    elif args.scenarios:
        import sys
        sys.exit(run_scenario_tests())
    elif args.bot:
        run_benchmark(args)
    else:
        BattleshipApp().run()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pygame.quit()
