"""Battleship FFA — 2-4 player free-for-all multiplayer variant.

Each player places their own classic fleet (Carrier 5, Battleship 4, Cruiser 3,
Submarine 3, Destroyer 2 — no mines, no spread missiles, no scoring in this
variant). On your turn you pick any cell on any opponent's grid. One shot per
turn — hit or miss, the turn passes immediately to the next surviving seat
(bonus shots on hit would snowball badly in a 3-4 player free-for-all). Last
fleet alive wins.

Phases:
  LOBBY      — 2-4 players gather in a room. The first joiner ("host") clicks
               Begin to lock the roster and start placement.
  PLACEMENT  — every player places their five ships privately. R rotates the
               ghost ship; click to drop it. Click Ready when finished.
  BATTLE     — turn-based shooting. Click on any cell of any opponent grid.
               Hit = bonus shot; miss = next alive seat. Defeated players
               keep watching with full grids revealed.
  GAME_OVER  — host presses R to restart (same roster, fresh placement).

Multiplayer-only. For hot-seat or LLM-benchmark play use battleship.py.

The relay server is dumb (see ../multiplayer/server.py): clients agree on
turn order locally from the broadcast roster, and the *target* of each shot
is the truth source for hit/miss/sunk via a shot_result broadcast.

Usage:

  python battleship_mp.py --server ws://nas.local:7777 --name kike --room ffa
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from dataclasses import dataclass, field
from typing import Optional

import pygame

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "multiplayer"))
sys.path.insert(0, HERE)

from net_client import NetClient  # noqa: E402


# ---------- constants ----------

BOARD_SIZE = 10
FLEET = [
    ("Carrier", 5),
    ("Battleship", 4),
    ("Cruiser", 3),
    ("Submarine", 3),
    ("Destroyer", 2),
]
MAX_PLAYERS = 4

SEAT_COLORS = [
    (60, 200, 255),    # seat 0 cyan
    (255, 110, 200),   # seat 1 magenta
    (255, 220, 80),    # seat 2 yellow
    (130, 255, 110),   # seat 3 lime
]

BG = (8, 10, 18)
PANEL_BG = (14, 18, 28)
GRID_LINE = (32, 60, 84)
GRID_LINE_BRIGHT = (60, 110, 150)
SHIP_FILL = (40, 130, 200)
SHIP_BORDER = (90, 200, 255)
HIT_COLOR = (255, 90, 90)
MISS_COLOR = (110, 130, 160)
SUNK_COLOR = (160, 40, 40)
HOVER_GOOD = (60, 220, 130)
HOVER_BAD = (220, 70, 70)
TEXT_DIM = (150, 170, 200)
TEXT_BRIGHT = (230, 240, 255)
DEFEATED_OVERLAY = (12, 12, 16, 180)

# Window / layout
CELL_BIG = 30       # placement single-grid cell
CELL_BATTLE = 24    # battle 2x2 grid cell
HUD_H = 64
MARGIN = 22
GRID_GAP = 28
LABEL_H = 26
PANEL_W = 240

GRIDS_W = 2 * (BOARD_SIZE * CELL_BATTLE) + GRID_GAP
GRIDS_H = 2 * (BOARD_SIZE * CELL_BATTLE) + GRID_GAP + 2 * LABEL_H
WINDOW_W = MARGIN * 2 + GRIDS_W + GRID_GAP + PANEL_W
WINDOW_H = HUD_H + MARGIN + GRIDS_H + MARGIN + 60  # +60 for action button row


# ---------- pure-rule helpers ----------

@dataclass
class Ship:
    name: str
    length: int
    cells: list[tuple[int, int]] = field(default_factory=list)
    hit_cells: set[tuple[int, int]] = field(default_factory=set)

    def is_sunk(self) -> bool:
        return len(self.hit_cells) >= self.length


def in_bounds(r: int, c: int) -> bool:
    return 0 <= r < BOARD_SIZE and 0 <= c < BOARD_SIZE


def ship_cells(start: tuple[int, int], length: int, horizontal: bool) -> list[tuple[int, int]]:
    r0, c0 = start
    if horizontal:
        return [(r0, c0 + i) for i in range(length)]
    return [(r0 + i, c0) for i in range(length)]


def placement_ok(cells: list[tuple[int, int]], existing: list[Ship]) -> bool:
    occ: set[tuple[int, int]] = set()
    for s in existing:
        occ.update(s.cells)
    for r, c in cells:
        if not in_bounds(r, c) or (r, c) in occ:
            return False
    return True


# ---------- player view ----------

@dataclass
class PlayerView:
    name: str
    seat: int
    # Only populated for the local player: their full fleet truth.
    ships: list[Ship] = field(default_factory=list)
    # Visible to all clients: cell -> 'miss' | 'hit' | 'sunk'
    revealed: dict[tuple[int, int], str] = field(default_factory=dict)
    # Hidden ship positions revealed after defeat or game-over (cell -> ship name).
    revealed_ships: dict[tuple[int, int], str] = field(default_factory=dict)
    defeated: bool = False
    remaining: int = len(FLEET)


# ---------- main game runner ----------

def run(net: NetClient, my_name: str, room: str) -> None:
    pygame.init()
    pygame.font.init()
    screen = pygame.display.set_mode((WINDOW_W, WINDOW_H))
    pygame.display.set_caption(f"Battleship FFA · {my_name}@{room}")
    font_big = pygame.font.SysFont(None, 30, bold=True)
    font_mid = pygame.font.SysFont(None, 22, bold=True)
    font_small = pygame.font.SysFont(None, 18)
    font_tiny = pygame.font.SysFont(None, 16)
    clock = pygame.time.Clock()

    # ---- state ----
    state = {
        "phase": "LOBBY",          # LOBBY | PLACEMENT | BATTLE | GAME_OVER
        "members": [my_name],      # lobby members in join order (server-truth)
        "roster": [],              # locked seat order after Begin
        "my_seat": None,           # int or None
        "players": {},             # seat -> PlayerView
        "place_idx": 0,
        "place_horizontal": True,
        "placement_hover": None,
        "placed_ships": [],
        "ready_seats": set(),
        "current_seat": 0,
        "awaiting_result": False,
        "battle_hover_target": None,
        "battle_hover_cell": None,
        "last_event": "",
        "log": [],                  # last ~10 events
        "winner_seat": None,
        "status": "connecting…",
    }

    # ---- helpers (local closures over state) ----

    def add_log(msg: str) -> None:
        state["log"].append(msg)
        if len(state["log"]) > 10:
            state["log"] = state["log"][-10:]
        state["last_event"] = msg

    def am_host() -> bool:
        return bool(state["members"]) and state["members"][0] == my_name

    def begin_clicked() -> None:
        if not am_host() or len(state["members"]) < 2:
            return
        roster = list(state["members"])
        net.send({"type": "begin", "roster": roster})
        start_placement(roster)

    def start_placement(roster: list[str]) -> None:
        if my_name not in roster:
            return
        state["phase"] = "PLACEMENT"
        state["roster"] = list(roster)
        state["my_seat"] = roster.index(my_name)
        state["players"] = {i: PlayerView(name=n, seat=i) for i, n in enumerate(roster)}
        state["place_idx"] = 0
        state["place_horizontal"] = True
        state["placed_ships"] = []
        state["ready_seats"] = set()
        state["current_seat"] = 0
        state["awaiting_result"] = False
        state["winner_seat"] = None
        state["last_event"] = ""
        state["log"] = []
        state["status"] = "placement"

    def trigger_restart() -> None:
        # Build the new roster from currently-connected members so a
        # disconnected player doesn't block ready quorum next round.
        new_roster = list(state["members"])
        if len(new_roster) < 2:
            return
        net.send({"type": "restart", "roster": new_roster})
        start_placement(new_roster)

    def confirm_ready() -> None:
        if state["place_idx"] < len(FLEET):
            return
        seat = state["my_seat"]
        if seat is None or seat in state["ready_seats"]:
            return
        state["ready_seats"].add(seat)
        state["players"][seat].ships = list(state["placed_ships"])
        net.send({"type": "ready"})
        check_battle_start()

    def check_battle_start() -> None:
        if state["phase"] != "PLACEMENT":
            return
        # Only require ready from alive players — a player who LEFT during
        # placement is already marked defeated and won't send ready.
        alive_seats = [i for i, p in state["players"].items() if not p.defeated]
        if len(alive_seats) < 2:
            return
        if not all(s in state["ready_seats"] for s in alive_seats):
            return
        state["phase"] = "BATTLE"
        state["current_seat"] = first_alive_seat()
        add_log(f"battle on — {state['roster'][state['current_seat']]} fires first")

    def first_alive_seat() -> int:
        for i in range(len(state["roster"])):
            if not state["players"][i].defeated:
                return i
        return 0

    def next_alive_after(seat: int) -> int:
        n = len(state["roster"])
        for k in range(1, n + 1):
            s = (seat + k) % n
            if not state["players"][s].defeated:
                return s
        return seat

    def alive_count() -> int:
        return sum(1 for p in state["players"].values() if not p.defeated)

    def fire_shot(target_seat: int, r: int, c: int) -> None:
        if state["awaiting_result"]:
            return
        if target_seat == state["my_seat"]:
            return
        pv = state["players"][target_seat]
        if pv.defeated:
            return
        if (r, c) in pv.revealed:
            return
        net.send({"type": "shot", "target": pv.name, "r": int(r), "c": int(c)})
        state["awaiting_result"] = True

    def handle_incoming_shot(shooter: str, target: str, r: int, c: int) -> None:
        # Only the target answers.
        if target != my_name or state["my_seat"] is None:
            return
        my_seat = state["my_seat"]
        pv = state["players"][my_seat]
        hit_ship: Optional[Ship] = None
        for s in pv.ships:
            if (r, c) in s.cells:
                hit_ship = s
                break
        outcome = "miss"
        ship_name = None
        sunk = False
        sunk_cells = None
        if hit_ship is not None:
            hit_ship.hit_cells.add((r, c))
            outcome = "hit"
            ship_name = hit_ship.name
            if hit_ship.is_sunk():
                sunk = True
                sunk_cells = list(hit_ship.cells)
        defeated = all(s.is_sunk() for s in pv.ships) if pv.ships else False
        remaining = sum(1 for s in pv.ships if not s.is_sunk())
        # If defeated, reveal full fleet so others can see it after game-over.
        revealed_full = None
        if defeated:
            revealed_full = [
                {"name": s.name, "cells": list(s.cells)} for s in pv.ships
            ]
        net.send({
            "type": "shot_result",
            "shooter": shooter,
            "target": my_name,
            "r": int(r), "c": int(c),
            "outcome": outcome,
            "ship": ship_name,
            "sunk": sunk,
            "sunk_cells": sunk_cells,
            "defeated": defeated,
            "remaining": remaining,
            "revealed_full": revealed_full,
        })
        apply_result(shooter, my_name, r, c, outcome, ship_name,
                     sunk, sunk_cells, defeated, remaining, revealed_full)

    def apply_result(shooter: Optional[str], target: Optional[str],
                     r: int, c: int, outcome: str,
                     ship_name: Optional[str], sunk: bool,
                     sunk_cells, defeated: bool, remaining: int,
                     revealed_full) -> None:
        if not target or target not in state["roster"]:
            return
        tseat = state["roster"].index(target)
        sseat = state["roster"].index(shooter) if shooter in state["roster"] else None
        pv = state["players"][tseat]
        # Update revealed cells.
        if outcome == "miss":
            pv.revealed[(r, c)] = "miss"
        else:
            pv.revealed[(r, c)] = "hit"
            if sunk and sunk_cells:
                for cell in sunk_cells:
                    pv.revealed[(int(cell[0]), int(cell[1]))] = "sunk"
        pv.remaining = remaining
        # Build log entry.
        tag = ""
        if outcome == "hit":
            tag = f"{shooter} → {target}: HIT"
            if sunk and ship_name:
                tag += f" — {ship_name} SUNK"
        else:
            tag = f"{shooter} → {target}: miss"
        # Defeat → reveal ships.
        if defeated and not pv.defeated:
            pv.defeated = True
            if revealed_full:
                for entry in revealed_full:
                    sname = entry.get("name", "?")
                    for cell in entry.get("cells", []):
                        pv.revealed_ships[(int(cell[0]), int(cell[1]))] = sname
            tag += f"  · {target} ELIMINATED"
        add_log(tag)
        # Clear my fire-lock if I was the shooter.
        if shooter == my_name:
            state["awaiting_result"] = False
        # Game over?
        if alive_count() <= 1:
            state["phase"] = "GAME_OVER"
            survivors = [i for i, p in state["players"].items() if not p.defeated]
            state["winner_seat"] = survivors[0] if survivors else None
            if state["winner_seat"] is not None:
                add_log(f"WINNER: {state['roster'][state['winner_seat']]}")
            return
        # Turn advance. FFA rule: exactly one shot per turn, hit or miss.
        # Bonus shots on hit (classic battleship) snowball badly with 3-4
        # players — everyone targets the leader and the leader keeps firing.
        if sseat is None:
            return
        state["current_seat"] = next_alive_after(sseat)

    def handle_player_left(name: str) -> None:
        # Always remove from connected members so the next restart can
        # rebuild a clean roster (otherwise a ghost player blocks ready
        # quorum forever).
        if name in state["members"]:
            state["members"].remove(name)
        if state["phase"] == "LOBBY":
            state["status"] = f"lobby · {len(state['members'])}/{MAX_PLAYERS} connected"
            return
        # In play: eliminate them.
        if name not in state["roster"]:
            return
        seat = state["roster"].index(name)
        pv = state["players"].get(seat)
        if pv and not pv.defeated:
            pv.defeated = True
            add_log(f"{name} LEFT — eliminated")
            # If it was their turn, advance to next alive.
            if state["phase"] == "BATTLE" and state["current_seat"] == seat:
                state["current_seat"] = next_alive_after(seat)
            if alive_count() <= 1:
                state["phase"] = "GAME_OVER"
                survivors = [i for i, p in state["players"].items() if not p.defeated]
                state["winner_seat"] = survivors[0] if survivors else None

    # ---- network handler ----

    def on_msg(msg: dict) -> None:
        t = msg.get("type")
        who = msg.get("from")
        if t == "joined":
            state["members"] = list(msg.get("members", []))
            if state["phase"] == "LOBBY":
                state["status"] = f"lobby · {len(state['members'])}/{MAX_PLAYERS} connected"
        elif t == "left":
            name = msg.get("name")
            if isinstance(name, str):
                handle_player_left(name)
        elif t == "begin":
            roster = msg.get("roster", [])
            if isinstance(roster, list) and all(isinstance(x, str) for x in roster):
                start_placement(roster)
        elif t == "ready":
            if who in state["roster"]:
                seat = state["roster"].index(who)
                state["ready_seats"].add(seat)
                check_battle_start()
        elif t == "shot":
            target = msg.get("target")
            r = msg.get("r"); c = msg.get("c")
            if isinstance(target, str) and isinstance(r, int) and isinstance(c, int):
                handle_incoming_shot(who or "?", target, r, c)
        elif t == "shot_result":
            try:
                apply_result(
                    msg.get("shooter"), msg.get("target"),
                    int(msg.get("r")), int(msg.get("c")),
                    str(msg.get("outcome", "miss")),
                    msg.get("ship"),
                    bool(msg.get("sunk")),
                    msg.get("sunk_cells"),
                    bool(msg.get("defeated")),
                    int(msg.get("remaining", 0)),
                    msg.get("revealed_full"),
                )
            except (TypeError, ValueError):
                pass
        elif t == "restart":
            # New protocol: restart carries the new roster (sender's view
            # of currently-connected members). Fall back to old roster
            # for backwards compatibility.
            broadcast = msg.get("roster")
            if (isinstance(broadcast, list)
                    and all(isinstance(x, str) for x in broadcast)
                    and len(broadcast) >= 2):
                start_placement(broadcast)
            elif state["roster"]:
                start_placement(state["roster"])

    # ---- geometry ----

    def grid_rect(seat: int) -> pygame.Rect:
        col = seat % 2
        row = seat // 2
        cell_x = MARGIN + col * (BOARD_SIZE * CELL_BATTLE + GRID_GAP)
        cell_y = HUD_H + MARGIN + LABEL_H + row * (BOARD_SIZE * CELL_BATTLE + GRID_GAP + LABEL_H)
        return pygame.Rect(cell_x, cell_y, BOARD_SIZE * CELL_BATTLE, BOARD_SIZE * CELL_BATTLE)

    def placement_grid_rect() -> pygame.Rect:
        size = BOARD_SIZE * CELL_BIG
        x = (WINDOW_W - PANEL_W - size) // 2
        y = HUD_H + MARGIN + LABEL_H
        return pygame.Rect(x, y, size, size)

    def action_button_rect() -> pygame.Rect:
        return pygame.Rect(WINDOW_W // 2 - 110 - PANEL_W // 2, WINDOW_H - 56, 220, 44)

    # ---- input handling ----

    def handle_mousemotion(pos: tuple[int, int]) -> None:
        mx, my = pos
        phase = state["phase"]
        if phase == "PLACEMENT":
            r = placement_grid_rect()
            if r.collidepoint(mx, my):
                c = (mx - r.left) // CELL_BIG
                rr = (my - r.top) // CELL_BIG
                state["placement_hover"] = (int(rr), int(c))
            else:
                state["placement_hover"] = None
        elif phase in ("BATTLE", "GAME_OVER"):
            state["battle_hover_target"] = None
            state["battle_hover_cell"] = None
            for seat in range(len(state["roster"])):
                if seat == state["my_seat"]:
                    continue
                if state["players"][seat].defeated:
                    continue
                gr = grid_rect(seat)
                if gr.collidepoint(mx, my):
                    c = (mx - gr.left) // CELL_BATTLE
                    rr = (my - gr.top) // CELL_BATTLE
                    if 0 <= rr < BOARD_SIZE and 0 <= c < BOARD_SIZE:
                        state["battle_hover_target"] = seat
                        state["battle_hover_cell"] = (int(rr), int(c))
                    break

    def handle_click(pos: tuple[int, int]) -> None:
        mx, my = pos
        phase = state["phase"]
        if phase == "LOBBY":
            if am_host() and begin_button_active() and action_button_rect().collidepoint(mx, my):
                begin_clicked()
        elif phase == "PLACEMENT":
            if state["place_idx"] < len(FLEET):
                r = placement_grid_rect()
                if r.collidepoint(mx, my):
                    c = (mx - r.left) // CELL_BIG
                    rr = (my - r.top) // CELL_BIG
                    name, length = FLEET[state["place_idx"]]
                    cells = ship_cells((int(rr), int(c)), length, state["place_horizontal"])
                    if placement_ok(cells, state["placed_ships"]):
                        state["placed_ships"].append(Ship(name=name, length=length, cells=cells))
                        state["place_idx"] += 1
            else:
                if (state["my_seat"] not in state["ready_seats"]
                        and action_button_rect().collidepoint(mx, my)):
                    confirm_ready()
        elif phase == "BATTLE":
            if (state["current_seat"] == state["my_seat"]
                    and not state["awaiting_result"]
                    and state["battle_hover_target"] is not None
                    and state["battle_hover_cell"] is not None):
                fire_shot(state["battle_hover_target"], *state["battle_hover_cell"])
        elif phase == "GAME_OVER":
            if state["my_seat"] == 0 and action_button_rect().collidepoint(mx, my):
                trigger_restart()

    def begin_button_active() -> bool:
        return am_host() and len(state["members"]) >= 2 and state["phase"] == "LOBBY"

    # ---- drawing ----

    def draw_hud() -> None:
        pygame.draw.rect(screen, PANEL_BG, (0, 0, WINDOW_W, HUD_H))
        pygame.draw.line(screen, GRID_LINE_BRIGHT, (0, HUD_H), (WINDOW_W, HUD_H), 1)
        phase = state["phase"]
        if phase == "LOBBY":
            line1 = f"Battleship FFA · room \"{room}\""
            line2 = (f"{state['status']}  ·  "
                     f"members: {', '.join(state['members']) or '—'}  ·  "
                     f"{'host (you) — click BEGIN' if am_host() else 'waiting for host'}")
        elif phase == "PLACEMENT":
            placed = state["place_idx"]
            total = len(FLEET)
            if placed < total:
                ship_name, length = FLEET[placed]
                line1 = f"Place {placed+1}/{total}: {ship_name} (length {length})"
                line2 = f"R rotate ({'horiz' if state['place_horizontal'] else 'vert'})  ·  click cell to drop"
            else:
                ready = len(state["ready_seats"])
                line1 = "Placement complete"
                line2 = f"click READY · waiting {ready}/{len(state['roster'])}"
        elif phase == "BATTLE":
            current = state["roster"][state["current_seat"]]
            mark = "your turn — fire" if state["current_seat"] == state["my_seat"] else f"{current}'s turn"
            line1 = f"Battle · {mark}  ·  alive {alive_count()}/{len(state['roster'])}"
            line2 = state["last_event"] or "click a cell on any enemy grid · Esc quit"
        else:  # GAME_OVER
            winner = state["roster"][state["winner_seat"]] if state["winner_seat"] is not None else "—"
            you = " (YOU)" if state["winner_seat"] == state["my_seat"] else ""
            line1 = f"GAME OVER · winner: {winner}{you}"
            line2 = ("host (you) press R or click RESTART"
                     if state["my_seat"] == 0
                     else "waiting for host to restart  ·  Esc quit")
        s1 = font_big.render(line1, True, TEXT_BRIGHT)
        s2 = font_small.render(line2, True, TEXT_DIM)
        screen.blit(s1, (MARGIN, 10))
        screen.blit(s2, (MARGIN, 40))

    def draw_grid_frame(rect: pygame.Rect, cell: int, accent: tuple[int, int, int]) -> None:
        pygame.draw.rect(screen, (4, 8, 14), rect)
        for i in range(BOARD_SIZE + 1):
            x = rect.left + i * cell
            y = rect.top + i * cell
            pygame.draw.line(screen, GRID_LINE, (x, rect.top), (x, rect.bottom), 1)
            pygame.draw.line(screen, GRID_LINE, (rect.left, y), (rect.right, y), 1)
        pygame.draw.rect(screen, accent, rect, 2)

    def cell_rect(grid: pygame.Rect, cell: int, r: int, c: int) -> pygame.Rect:
        return pygame.Rect(grid.left + c * cell + 1, grid.top + r * cell + 1, cell - 1, cell - 1)

    def draw_ship_blob(rect: pygame.Rect, color=SHIP_FILL, border=SHIP_BORDER) -> None:
        pygame.draw.rect(screen, color, rect)
        pygame.draw.rect(screen, border, rect, 1)

    def draw_hit_mark(rect: pygame.Rect, color=HIT_COLOR) -> None:
        cx, cy = rect.center
        radius = min(rect.width, rect.height) // 3
        pygame.draw.circle(screen, color, (cx, cy), radius)
        pygame.draw.circle(screen, (255, 230, 230), (cx, cy), radius, 1)

    def draw_miss_mark(rect: pygame.Rect) -> None:
        cx, cy = rect.center
        pygame.draw.circle(screen, MISS_COLOR, (cx, cy), 3)

    def draw_placement() -> None:
        # Side: list of ships placed.
        draw_side_panel()
        # Main: big grid + ghost.
        g = placement_grid_rect()
        my_seat = state["my_seat"]
        accent = SEAT_COLORS[my_seat % len(SEAT_COLORS)] if my_seat is not None else GRID_LINE_BRIGHT
        # Label
        lbl = font_mid.render(f"YOUR FLEET — {my_name}", True, accent)
        screen.blit(lbl, (g.left, g.top - LABEL_H + 2))
        draw_grid_frame(g, CELL_BIG, accent)
        # Already placed ships.
        for s in state["placed_ships"]:
            for (r, c) in s.cells:
                draw_ship_blob(cell_rect(g, CELL_BIG, r, c))
        # Ghost ship preview.
        if state["place_idx"] < len(FLEET) and state["placement_hover"] is not None:
            name, length = FLEET[state["place_idx"]]
            cells = ship_cells(state["placement_hover"], length, state["place_horizontal"])
            ok = placement_ok(cells, state["placed_ships"])
            ghost_color = HOVER_GOOD if ok else HOVER_BAD
            for (r, c) in cells:
                if in_bounds(r, c):
                    rect = cell_rect(g, CELL_BIG, r, c)
                    surf = pygame.Surface(rect.size, pygame.SRCALPHA)
                    surf.fill((*ghost_color, 110))
                    screen.blit(surf, rect.topleft)
                    pygame.draw.rect(screen, ghost_color, rect, 1)
        # Action button.
        if state["place_idx"] >= len(FLEET):
            if state["my_seat"] in state["ready_seats"]:
                draw_action_button("WAITING…", (60, 80, 100), inactive=True)
            else:
                draw_action_button("READY", (40, 160, 90))

    def draw_battle() -> None:
        draw_side_panel()
        for seat in range(len(state["roster"])):
            pv = state["players"][seat]
            gr = grid_rect(seat)
            accent = SEAT_COLORS[seat % len(SEAT_COLORS)]
            is_me = seat == state["my_seat"]
            is_turn = (state["phase"] == "BATTLE" and seat == state["current_seat"]
                       and not pv.defeated)
            # Label.
            tag = f"seat {seat} · {pv.name}"
            if is_me:
                tag += " (YOU)"
            if pv.defeated:
                tag += " · DEFEATED"
            elif is_turn:
                tag += " · firing"
            else:
                tag += f" · ships {pv.remaining}"
            color = accent if not pv.defeated else (90, 90, 100)
            lbl = font_small.render(tag, True, color)
            screen.blit(lbl, (gr.left, gr.top - LABEL_H + 4))
            draw_grid_frame(gr, CELL_BATTLE, color)
            # Own ships visible only on own grid.
            if is_me:
                for s in pv.ships:
                    for (r, c) in s.cells:
                        rect = cell_rect(gr, CELL_BATTLE, r, c)
                        # If this cell is hit/sunk, color it differently.
                        rev = pv.revealed.get((r, c))
                        if rev == "sunk":
                            draw_ship_blob(rect, color=SUNK_COLOR, border=(255, 100, 100))
                        elif rev == "hit":
                            draw_ship_blob(rect, color=(180, 80, 60), border=(255, 130, 130))
                        else:
                            draw_ship_blob(rect)
            # Reveal cells (visible to all).
            for (r, c), kind in pv.revealed.items():
                rect = cell_rect(gr, CELL_BATTLE, r, c)
                if kind == "miss":
                    draw_miss_mark(rect)
                elif kind == "hit":
                    if not is_me:
                        # opponent hit cell: orange dot, no ship body
                        draw_hit_mark(rect, color=(255, 140, 60))
                elif kind == "sunk":
                    if not is_me:
                        draw_ship_blob(rect, color=SUNK_COLOR, border=(255, 100, 100))
            # On game-over, reveal hidden ship positions for non-me grids.
            if state["phase"] == "GAME_OVER" and not is_me:
                for (r, c), _name in pv.revealed_ships.items():
                    if (r, c) not in pv.revealed:
                        rect = cell_rect(gr, CELL_BATTLE, r, c)
                        # tint hidden-ship cells
                        surf = pygame.Surface(rect.size, pygame.SRCALPHA)
                        surf.fill((90, 90, 110, 140))
                        screen.blit(surf, rect.topleft)
            # Hover highlight (current shooter only, opponent grids).
            if (state["phase"] == "BATTLE"
                    and state["current_seat"] == state["my_seat"]
                    and not state["awaiting_result"]
                    and state["battle_hover_target"] == seat
                    and state["battle_hover_cell"] is not None
                    and not pv.defeated):
                hr, hc = state["battle_hover_cell"]
                if (hr, hc) not in pv.revealed:
                    rect = cell_rect(gr, CELL_BATTLE, hr, hc)
                    surf = pygame.Surface(rect.size, pygame.SRCALPHA)
                    surf.fill((255, 230, 80, 120))
                    screen.blit(surf, rect.topleft)
                    pygame.draw.rect(screen, (255, 230, 80), rect, 1)
            # Defeated overlay.
            if pv.defeated:
                surf = pygame.Surface(gr.size, pygame.SRCALPHA)
                surf.fill(DEFEATED_OVERLAY)
                screen.blit(surf, gr.topleft)
                tag2 = font_mid.render("SUNK", True, (255, 90, 90))
                screen.blit(tag2, tag2.get_rect(center=gr.center))
            # Empty-seat handling: if seat > len(roster)-1 it just isn't drawn.
        # Game-over action button (host only).
        if state["phase"] == "GAME_OVER" and state["my_seat"] == 0:
            draw_action_button("RESTART", (200, 140, 40))

    def draw_lobby() -> None:
        draw_side_panel()
        # Big centered title.
        x = MARGIN
        y = HUD_H + MARGIN + LABEL_H
        title = font_big.render("Waiting room", True, TEXT_BRIGHT)
        screen.blit(title, (x, y))
        # Roster of currently-connected members.
        for i, m in enumerate(state["members"]):
            color = SEAT_COLORS[i % len(SEAT_COLORS)]
            mark = "★ host" if i == 0 else f"seat {i}"
            tag = f"{i}: {m}  {mark}{'  (you)' if m == my_name else ''}"
            s = font_mid.render(tag, True, color)
            screen.blit(s, (x, y + 40 + i * 28))
        # Empty seats.
        for i in range(len(state["members"]), MAX_PLAYERS):
            s = font_small.render(f"{i}: (empty)", True, (80, 90, 110))
            screen.blit(s, (x, y + 40 + i * 28))
        # Begin button.
        if begin_button_active():
            draw_action_button("BEGIN", (40, 160, 90))
        elif am_host():
            draw_action_button("BEGIN (need 2+)", (50, 60, 80), inactive=True)
        else:
            draw_action_button("waiting for host", (40, 50, 70), inactive=True)

    def draw_action_button(label: str, color, inactive: bool = False) -> None:
        rect = action_button_rect()
        pygame.draw.rect(screen, color, rect, border_radius=6)
        outline = (230, 240, 255) if not inactive else (90, 100, 120)
        pygame.draw.rect(screen, outline, rect, 2, border_radius=6)
        s = font_mid.render(label, True, outline)
        screen.blit(s, s.get_rect(center=rect.center))

    def draw_side_panel() -> None:
        x = WINDOW_W - MARGIN - PANEL_W
        y = HUD_H + MARGIN
        rect = pygame.Rect(x, y, PANEL_W, WINDOW_H - HUD_H - MARGIN - 60)
        pygame.draw.rect(screen, PANEL_BG, rect)
        pygame.draw.rect(screen, GRID_LINE_BRIGHT, rect, 1)
        cx = x + 12
        cy = y + 10
        title = font_mid.render("Players", True, TEXT_BRIGHT)
        screen.blit(title, (cx, cy))
        cy += 26
        roster = state["roster"] or state["members"]
        for i, name in enumerate(roster):
            color = SEAT_COLORS[i % len(SEAT_COLORS)]
            pv = state["players"].get(i)
            tag = f"{i}: {name}"
            if state["phase"] == "BATTLE" and pv:
                if pv.defeated:
                    tag += " · OUT"
                else:
                    tag += f" · {pv.remaining}/{len(FLEET)}"
            elif state["phase"] == "PLACEMENT":
                if i in state["ready_seats"]:
                    tag += " · ready"
                else:
                    tag += " · placing…"
            text_color = color if not (pv and pv.defeated) else (110, 110, 120)
            if state["phase"] == "BATTLE" and state["current_seat"] == i and pv and not pv.defeated:
                # turn indicator
                pygame.draw.rect(screen, color,
                                 pygame.Rect(cx - 6, cy + 3, 3, 16))
            s = font_small.render(tag, True, text_color)
            screen.blit(s, (cx, cy))
            cy += 22
        cy += 12
        log_title = font_mid.render("Log", True, TEXT_BRIGHT)
        screen.blit(log_title, (cx, cy))
        cy += 22
        for line in state["log"][-10:]:
            s = font_tiny.render(line, True, TEXT_DIM)
            screen.blit(s, (cx, cy))
            cy += 18

    # ---- main loop ----

    while True:
        # Network drain.
        if net.error:
            state["status"] = f"err: {net.error[:60]}"
        for msg in net.drain():
            on_msg(msg)

        # Events.
        for e in pygame.event.get():
            if e.type == pygame.QUIT:
                return
            if e.type == pygame.KEYDOWN:
                if e.key == pygame.K_ESCAPE:
                    return
                if state["phase"] == "PLACEMENT" and e.key == pygame.K_r:
                    state["place_horizontal"] = not state["place_horizontal"]
                if state["phase"] == "GAME_OVER" and e.key == pygame.K_r:
                    if state["my_seat"] == 0:
                        trigger_restart()
            if e.type == pygame.MOUSEMOTION:
                handle_mousemotion(e.pos)
            if e.type == pygame.MOUSEBUTTONDOWN and e.button == 1:
                handle_click(e.pos)

        # Render.
        screen.fill(BG)
        draw_hud()
        if state["phase"] == "LOBBY":
            draw_lobby()
        elif state["phase"] == "PLACEMENT":
            draw_placement()
        else:
            draw_battle()
        pygame.display.flip()
        clock.tick(60)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--server", required=True,
                    help="ws://host:port of the multiplayer relay")
    ap.add_argument("--name",
                    default=os.environ.get("USER")
                    or os.environ.get("USERNAME") or "anon",
                    help="your display name")
    ap.add_argument("--room", default="ffa",
                    help="room key; pick the same string with your group")
    args = ap.parse_args()

    net = NetClient(args.server)
    net.connect(game="battleship_ffa", room=args.room, name=args.name)
    try:
        run(net, args.name, args.room)
    finally:
        net.close()
        pygame.quit()


if __name__ == "__main__":
    main()
