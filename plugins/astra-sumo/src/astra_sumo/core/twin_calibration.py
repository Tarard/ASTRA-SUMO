"""Time-dependent route flows fitted to detector counts through simulated crossing times.

routeSampler meets interval counts as if a vehicle crossed every counted edge at its departure time. In a run it
crosses them later, by a travel time that differs from detector to detector along its route, so a vehicle that is
right at one detector can be in the wrong interval at the next. This module fits the demand to the counts with
those travel times in the model, as simulation-based dynamic demand estimation does:

1. ``sample_demand`` draws vehicles, each a candidate route and a departure time, until no route can add a vehicle
   without exceeding a count. A departure is only allowed when the vehicle reaches every counted edge of its route
   inside an interval whose count still has room. Crossing times keep a margin from interval boundaries where
   possible, so a few seconds of travel-time noise do not move a vehicle into the next interval.
2. After a run, ``retime_demand`` measures when each vehicle actually crossed each counted edge, moves every
   vehicle to the departure nearest its current one at which all its crossings fall into intervals with room, drops
   the vehicles that fit nowhere and fills the remaining room with new vehicles. The route travel times for new
   vehicles come from the edge travel times of the run.

Repeating run and retiming is a fixed-point iteration between the demand (upper level) and the simulator (lower
level). Counts constrain the number of vehicles on counted edges per interval; which routes carry them is left to
the route prior (``route_weights``) and is not identified by the counts.
"""
from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

import numpy as np

# Departures are chosen on a grid of this many seconds and spread uniformly inside the chosen slot.
SLOT_S = 5.0
# A crossing this close to an interval boundary is avoided when another departure keeps it further away.
MARGIN_S = 30.0
# Before a run has measured them, vehicles are assumed to drive at this share of the speed limit.
FREE_FLOW_SHARE = 0.75


@dataclass(frozen=True)
class Window:
    """Count intervals ``[begin + k * interval, begin + (k + 1) * interval)`` for ``k < bins``.

    Departures may start ``lead_s`` before ``begin``, so vehicles can reach a detector in the first interval.
    Times are in the clock of the count table.
    """
    begin: int
    interval: int
    bins: int
    lead_s: int

    @property
    def end(self) -> int:
        return self.begin + self.interval * self.bins


@dataclass
class Vehicle:
    vehicle_id: str
    route_id: str
    depart: float
    # Seconds from departure to crossing each counted edge of the route; measured ones replace the model.
    offsets: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class RouteModel:
    """Candidate routes, the counted edges each of them crosses and the travel time to each crossing."""
    route_ids: tuple[str, ...]
    edges: tuple[tuple[str, ...], ...]
    crossings: tuple[tuple[tuple[str, float], ...], ...]  # (counted edge, seconds from departure) per route

    def offsets(self, index: int) -> dict[str, float]:
        return dict(self.crossings[index])


def crossing_offsets(route: Iterable[str], positions: Mapping[str, float], travel_time: Mapping[str, float],
                     lengths: Mapping[str, float]) -> tuple[tuple[str, float], ...]:
    """Seconds from departure until the route crosses each counted edge at its detector position.

    A vehicle departs at the start of its first edge; ``travel_time`` gives the seconds to traverse each edge.
    """
    elapsed, result = 0.0, []
    for edge_id in route:
        duration = travel_time[edge_id]
        if edge_id in positions:
            share = min(max(positions[edge_id] / max(lengths.get(edge_id, 0.0), 1e-9), 0.0), 1.0)
            result.append((edge_id, elapsed + share * duration))
        elapsed += duration
    return tuple(result)


def free_flow_travel_times(lengths: Mapping[str, float], speeds: Mapping[str, float]) -> dict[str, float]:
    return {edge_id: lengths[edge_id] / max(speeds.get(edge_id, 13.9) * FREE_FLOW_SHARE, 1.0) for edge_id in lengths}


def build_route_model(routes: Iterable[tuple[str, tuple[str, ...]]], positions: Mapping[str, float],
                      travel_time: Mapping[str, float], lengths: Mapping[str, float]) -> RouteModel:
    """Keep the routes that cross at least one counted edge; the others cannot be fitted to a count."""
    kept = [(route_id, tuple(edges)) for route_id, edges in routes if set(edges) & set(positions)]
    return RouteModel(tuple(route_id for route_id, _ in kept), tuple(edges for _, edges in kept),
                      tuple(crossing_offsets(edges, positions, travel_time, lengths) for _, edges in kept))


class _Room:
    """Counts still open per counted edge and interval, and the departure slots each route can still use."""

    def __init__(self, targets: Mapping[tuple[str, int], int], window: Window, *, margin_s: float) -> None:
        self.window = window
        self.margin = margin_s
        self.edges = sorted({edge_id for edge_id, _ in targets})
        self.edge_index = {edge_id: number for number, edge_id in enumerate(self.edges)}
        self.room = np.zeros((len(self.edges), window.bins), dtype=np.int64)
        for (edge_id, number), count in targets.items():
            if 0 <= number < window.bins:
                self.room[self.edge_index[edge_id], number] = max(int(count), 0)
        start = window.begin - window.lead_s
        self.slots = np.arange(start, window.end, SLOT_S, dtype=float)

    def bins_of(self, offset: float) -> tuple[np.ndarray, np.ndarray]:
        """Interval index at each slot (``-1`` outside the window) and whether the crossing keeps the margin."""
        crossing = self.slots + SLOT_S / 2.0 + offset - self.window.begin
        number = np.floor(crossing / self.window.interval).astype(np.int64)
        inside = (number >= 0) & (number < self.window.bins)
        low = np.floor((crossing - self.margin - SLOT_S / 2.0) / self.window.interval).astype(np.int64)
        high = np.floor((crossing + self.margin + SLOT_S / 2.0) / self.window.interval).astype(np.int64)
        return np.where(inside, number, -1), inside & (low == number) & (high == number)

    def usable(self, crossings: Iterable[tuple[str, float]]) -> tuple[np.ndarray, np.ndarray]:
        """Slots at which every counted crossing falls into an interval with room, and those that keep the margin.

        A route needs at least one crossing of an edge with a count; edges without one constrain nothing.
        """
        ok = np.zeros(len(self.slots), dtype=bool)
        core = np.zeros(len(self.slots), dtype=bool)
        first = True
        for edge_id, offset in crossings:
            row = self.edge_index.get(edge_id)
            if row is None:  # an edge without a count in this window constrains nothing
                continue
            if first:
                ok[:] = True
                core[:] = True
                first = False
            number, keeps = self.bins_of(offset)
            has_room = np.zeros(len(self.slots), dtype=bool)
            valid = number >= 0
            has_room[valid] = self.room[row, number[valid]] > 0
            ok &= has_room
            core &= has_room & keeps
        return ok, core

    def departure_in(self, crossings: Iterable[tuple[str, float]], slot: int, rng: np.random.Generator,
                     prefer: float | None = None) -> float:
        """A departure inside the slot at which every crossing stays in the interval of the slot's centre:
        ``prefer`` when it is one, else a uniform draw."""
        low, high = float(self.slots[slot]), float(self.slots[slot]) + SLOT_S
        centre = low + SLOT_S / 2.0
        for edge_id, offset in crossings:
            if edge_id not in self.edge_index:
                continue
            start = self.window.begin + math.floor((centre + offset - self.window.begin) / self.window.interval) \
                * self.window.interval
            low, high = max(low, start - offset), min(high, start + self.window.interval - offset)
        if prefer is not None and low <= prefer < high:
            return prefer
        return low + rng.random() * max(high - low, 0.0) * (1.0 - 1e-9)

    def take(self, crossings: Iterable[tuple[str, float]], depart: float) -> list[str] | None:
        """Count a vehicle that departs at ``depart``; return the counted edges whose room it used up, or None
        when it used no room at all."""
        closed: list[str] = []
        used = False
        for edge_id, offset in crossings:
            row = self.edge_index.get(edge_id)
            if row is None:
                continue
            number = math.floor((depart + offset - self.window.begin) / self.window.interval)
            if 0 <= number < self.window.bins and self.room[row, number] > 0:
                used = True
                self.room[row, number] -= 1
                if self.room[row, number] == 0:
                    closed.append(edge_id)
        return closed if used else None

    def remaining(self) -> int:
        return int(self.room.sum())


def _choose_slot(ok: np.ndarray, core: np.ndarray, rng: np.random.Generator, near: float | None,
                 slots: np.ndarray) -> int | None:
    pool = np.flatnonzero(core) if core.any() else np.flatnonzero(ok)
    if not len(pool):
        return None
    if near is None:
        return int(pool[rng.integers(len(pool))])
    return int(pool[np.argmin(np.abs(slots[pool] - near))])


def sample_demand(model: RouteModel, targets: Mapping[tuple[str, int], int], window: Window, *,
                  weights: np.ndarray | None = None, seed: int = 42, margin_s: float = MARGIN_S,
                  room: _Room | None = None, id_prefix: str = "v", max_vehicles: int = 2_000_000) -> list[Vehicle]:
    """Draw vehicles until no candidate route can add one without exceeding a count.

    ``targets`` maps (counted edge, interval index) to the observed count. A route is drawn with probability
    proportional to its weight among the routes that still have a usable departure, then a departure slot is
    drawn uniformly among the usable ones (keeping the boundary margin where possible).
    """
    rng = np.random.default_rng(seed)
    room = room or _Room(targets, window, margin_s=margin_s)
    count = len(model.route_ids)
    weight = np.ones(count) if weights is None else np.asarray(weights, dtype=float)
    if weight.shape != (count,) or (weight < 0).any() or not np.isfinite(weight).all():
        raise ValueError("route weights must be one finite non-negative number per route")
    routes_of_edge: dict[str, list[int]] = defaultdict(list)
    for index, crossings in enumerate(model.crossings):
        for edge_id, _offset in crossings:
            routes_of_edge[edge_id].append(index)
    masks: list[tuple[np.ndarray, np.ndarray]] = [room.usable(crossings) for crossings in model.crossings]
    open_ = np.array([mask[0].any() for mask in masks]) & (weight > 0)
    vehicles: list[Vehicle] = []
    while open_.any() and len(vehicles) < max_vehicles:
        probability = weight * open_
        index = int(np.searchsorted(np.cumsum(probability), rng.random() * probability.sum(), side="right"))
        index = min(index, count - 1)
        slot = _choose_slot(*masks[index], rng, None, room.slots)
        if slot is None:
            open_[index] = False
            continue
        depart = room.departure_in(model.crossings[index], slot, rng)
        closed = room.take(model.crossings[index], depart)
        if closed is None:  # cannot happen for a usable slot; never add a vehicle that fills no count
            open_[index] = False
            continue
        for edge_id in closed:
            for other in routes_of_edge[edge_id]:
                if open_[other]:
                    masks[other] = room.usable(model.crossings[other])
                    open_[other] = bool(masks[other][0].any())
        # A departure inside the slot may still land in an interval without room; recheck the route itself.
        masks[index] = room.usable(model.crossings[index])
        open_[index] = bool(masks[index][0].any()) and weight[index] > 0
        vehicles.append(Vehicle(f"{id_prefix}{len(vehicles)}", model.route_ids[index], depart,
                                model.offsets(index)))
    return vehicles


def retime_demand(vehicles: list[Vehicle], model: RouteModel, targets: Mapping[tuple[str, int], int],
                  window: Window, *, weights: np.ndarray | None = None, seed: int = 42, margin_s: float = MARGIN_S,
                  id_prefix: str = "r") -> tuple[list[Vehicle], dict[str, int]]:
    """Move each vehicle to the departure nearest its own at which its crossings fit the counts, then refill.

    Vehicles with more counted crossings are placed first, since they have the fewest usable departures. A vehicle
    that fits nowhere is dropped; new vehicles drawn by ``sample_demand`` fill the room that is left.
    """
    rng = np.random.default_rng(seed)
    room = _Room(targets, window, margin_s=margin_s)
    order = sorted(vehicles, key=lambda vehicle: (-len(vehicle.offsets), rng.random()))
    kept: list[Vehicle] = []
    moved = dropped = 0
    for vehicle in order:
        crossings = tuple(vehicle.offsets.items())
        ok, core = room.usable(crossings)
        slot = _choose_slot(ok, core, rng, vehicle.depart, room.slots)
        if slot is None:
            dropped += 1
            continue
        depart = room.departure_in(crossings, slot, rng, prefer=vehicle.depart)
        if room.take(crossings, depart) is None:
            dropped += 1
            continue
        moved += depart != vehicle.depart
        kept.append(Vehicle(vehicle.vehicle_id, vehicle.route_id, depart, dict(vehicle.offsets)))
    added = sample_demand(model, targets, window, weights=weights, seed=seed + 1, margin_s=margin_s, room=room,
                          id_prefix=id_prefix)
    return kept + added, {"kept": len(kept), "moved": moved, "dropped": dropped, "added": len(added),
                          "room_left": room.remaining()}


def predicted_counts(vehicles: Iterable[Vehicle], model: RouteModel, window: Window,
                     positions: Mapping[str, float], travel_time: Mapping[str, float],
                     lengths: Mapping[str, float]) -> dict[tuple[str, int], int]:
    """Counts per edge and interval that the vehicles produce if they drive at the given travel times.

    Works for any edge with a position, also edges the demand was not fitted to (a static prediction, no run).
    """
    edges_of = dict(zip(model.route_ids, model.edges))
    result: dict[tuple[str, int], int] = defaultdict(int)
    cache: dict[str, tuple[tuple[str, float], ...]] = {}
    for vehicle in vehicles:
        if vehicle.route_id not in cache:
            cache[vehicle.route_id] = crossing_offsets(edges_of[vehicle.route_id], positions, travel_time, lengths)
        for edge_id, offset in cache[vehicle.route_id]:
            number = math.floor((vehicle.depart + offset - window.begin) / window.interval)
            if 0 <= number < window.bins:
                result[(edge_id, number)] += 1
    return dict(result)


def write_vehicles(path: Path, vehicles: Iterable[Vehicle], model: RouteModel, *, shift_s: float) -> None:
    """A SUMO route file with one vehicle per entry, sorted by departure, times shifted into the simulation clock."""
    edges_of = dict(zip(model.route_ids, model.edges))
    root = ET.Element("routes")
    for vehicle in sorted(vehicles, key=lambda item: (item.depart, item.vehicle_id)):
        element = ET.SubElement(root, "vehicle", id=vehicle.vehicle_id, depart=f"{vehicle.depart + shift_s:.2f}",
                                departLane="best", departSpeed="max")
        ET.SubElement(element, "route", edges=" ".join(edges_of[vehicle.route_id]))
    tree = ET.ElementTree(root)
    ET.indent(tree, space="    ")
    tree.write(path, encoding="utf-8", xml_declaration=True)


def measured_crossings(instant_file: Path, edge_of_trace: Mapping[str, str]) -> dict[str, dict[str, float]]:
    """Simulation time at which each vehicle left the loop of each counted edge it crossed."""
    found: dict[str, dict[str, float]] = defaultdict(dict)
    for _event, element in ET.iterparse(instant_file, events=("end",)):
        if element.tag == "instantOut":
            edge_id = edge_of_trace.get(element.get("id", ""))
            if edge_id is not None and element.get("state") == "leave":
                found[element.get("vehID", "")].setdefault(edge_id, float(element.get("time", "0")))
            element.clear()
    return dict(found)


def crossings_from_routes(vehroute_file: Path, positions: Mapping[str, float],
                          lengths: Mapping[str, float]) -> dict[str, dict[str, float]]:
    """Simulation time at which each vehicle passed the detector position of each counted edge, from the edge exit
    times of a run: the entry time plus the detector's share of the time spent on the edge.

    Works in microscopic and mesoscopic runs alike (mesoscopic runs record no instant loop events).
    """
    found: dict[str, dict[str, float]] = {}
    for _event, element in ET.iterparse(vehroute_file, events=("end",)):
        if element.tag == "vehicle":
            route = element.find("route")
            depart = element.get("depart")
            if route is not None and route.get("exitTimes") and depart not in {None, "", "-1"}:
                previous = float(depart)
                crossed: dict[str, float] = {}
                for edge_id, leave in zip(route.get("edges", "").split(),
                                          (float(value) for value in route.get("exitTimes").split())):
                    if edge_id in positions:
                        share = min(max(positions[edge_id] / max(lengths.get(edge_id, 0.0), 1e-9), 0.0), 1.0)
                        crossed[edge_id] = previous + share * max(leave - previous, 0.0)
                    previous = leave
                if crossed:
                    found[element.get("id", "")] = crossed
            element.clear()
    return found


def measured_travel_times(vehroute_file: Path, *, lengths: Mapping[str, float],
                          fallback: Mapping[str, float]) -> dict[str, float]:
    """Mean seconds per edge from the exit times of a run; edges no vehicle drove keep the fallback."""
    total: dict[str, float] = defaultdict(float)
    seen: dict[str, int] = defaultdict(int)
    for _event, element in ET.iterparse(vehroute_file, events=("end",)):
        if element.tag == "vehicle":
            route = element.find("route")
            depart = element.get("depart")
            if route is not None and route.get("exitTimes") and depart not in {None, "", "-1"}:
                edges, exits = route.get("edges", "").split(), [float(value) for value in route.get("exitTimes").split()]
                previous = float(depart)
                for edge_id, leave in zip(edges, exits):
                    total[edge_id] += max(leave - previous, 0.0)
                    seen[edge_id] += 1
                    previous = leave
            element.clear()
    result = dict(fallback)
    for edge_id, number in seen.items():
        if edge_id in lengths:
            result[edge_id] = total[edge_id] / number
    return result


def update_offsets(vehicles: list[Vehicle], crossings: Mapping[str, Mapping[str, float]], model: RouteModel, *,
                   shift_s: float) -> int:
    """Replace each vehicle's crossing offsets by the measured ones; return how many vehicles were measured.

    A counted edge of the route that the vehicle did not cross in the run (it was removed after a collision or
    had not arrived) keeps the offset of the route model.
    """
    index_of = {route_id: number for number, route_id in enumerate(model.route_ids)}
    measured = 0
    for vehicle in vehicles:
        planned = model.offsets(index_of[vehicle.route_id])
        seen = crossings.get(vehicle.vehicle_id, {})
        if seen:
            measured += 1
        vehicle.offsets = {edge_id: (seen[edge_id] - shift_s - vehicle.depart) if edge_id in seen
                           else vehicle.offsets.get(edge_id, offset) for edge_id, offset in planned.items()}
    return measured


def route_weights(model: RouteModel, *, lengths: Mapping[str, float], capacity: Mapping[str, float],
                  length_scale_m: float | None, capacity_power: float, minor_edges: Iterable[str] = (),
                  minor_penalty_per_km: float = 0.0) -> np.ndarray:
    """Prior weight of each route:
    ``(capacity(first) * capacity(last)) ** power * exp(-length / scale) * exp(-penalty * km on minor edges)``.

    ``capacity`` is a size of each edge (lanes times speed limit); ``minor_edges`` are streets through traffic
    avoids. Power 0, no length scale and no penalty give equal weights, which is routeSampler's choice among open
    routes.
    """
    minor = set(minor_edges)
    result = np.ones(len(model.route_ids))
    for index, edges in enumerate(model.edges):
        weight = 1.0
        if minor_penalty_per_km:
            weight *= math.exp(-minor_penalty_per_km * sum(lengths.get(edge_id, 0.0) for edge_id in edges
                                                           if edge_id in minor) / 1000.0)
        if capacity_power:
            weight *= (capacity.get(edges[0], 1.0) * capacity.get(edges[-1], 1.0)) ** capacity_power
        if length_scale_m:
            weight *= math.exp(-sum(lengths.get(edge_id, 0.0) for edge_id in edges) / length_scale_m)
        result[index] = weight
    return result


def describe(vehicles: list[Vehicle], room_left: int | None = None) -> dict[str, Any]:
    return {"vehicles": len(vehicles), "routes_used": len({vehicle.route_id for vehicle in vehicles}),
            "counted_crossings": sum(len(vehicle.offsets) for vehicle in vehicles),
            **({} if room_left is None else {"count_room_left": room_left})}
