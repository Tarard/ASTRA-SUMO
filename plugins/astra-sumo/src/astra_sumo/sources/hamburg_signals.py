"""What Hamburg's signal groups showed: the switches of every car signal group in a bbox and a time window.

Source: Freie und Hansestadt Hamburg, Urban Data Platform, SensorThings service ``HH_STA_traffic_lights``, layer
``primary_signal``; Datenlizenz Deutschland Namensnennung 2.0 (dl-de/by-2-0). The service has one datastream per
lane connection; connections of one signal group carry the same values, so each group of an intersection
(``trafficLightsID``) is read once. It serves about the last week: a day older than that cannot be fetched.

``signal-states.csv`` has one row per switch (``core.observed_signals``): the intersection, the signal group, the
second from the start of the window and the state. The service's values become ``O`` (0, dark), ``r`` (1, red),
``y`` (2, amber), ``G`` (3, green, and 6, flashing green), ``u`` (4, red-amber) and ``o`` (5, flashing amber); a
value of 9 (unknown) writes no row, so the state before it holds.
"""
from __future__ import annotations

import csv
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from ..core.artifact_io import atomic_writer, write_json_atomic
from ..core.hamburg.hamburg_official import SensorThingsClient

SOURCE = "Freie und Hansestadt Hamburg, HH_STA_traffic_lights primary_signal (dl-de/by-2-0)"
API_BASE = "https://tld.iot.hamburg.de/v1.1/"
CAR = "KFZ"
_STATE = {0: "O", 1: "r", 2: "y", 3: "G", 4: "u", 5: "o", 6: "G"}
FIELDS = ["intersection", "signal_group", "time_s", "state"]


def state_of(value: object) -> str | None:
    """The state letter of a value of the service, ``None`` for unknown."""
    return _STATE.get(value) if isinstance(value, int) and not isinstance(value, bool) else None


def write_hamburg_signal_states(*, output_dir: Path, bbox: str, window_begin: str, window_end: str,
                                client: SensorThingsClient | None = None) -> dict[str, Any]:
    """Write ``signal-states.csv`` for the car signal groups in the bbox; second 0 is ``window_begin`` (local time)."""
    output_dir = Path(output_dir).resolve()
    zone = ZoneInfo("Europe/Berlin")
    begin = datetime.fromisoformat(window_begin).replace(tzinfo=zone)
    end = datetime.fromisoformat(window_end).replace(tzinfo=zone)
    if end <= begin:
        raise ValueError("window_end must lie after window_begin")
    box = [float(part) for part in bbox.split(",")]
    if len(box) != 4 or box[0] >= box[2] or box[1] >= box[3]:
        raise ValueError("bbox is west,south,east,north")
    targets = [output_dir / "signal-states.csv", output_dir / "source.json"]
    if any(path.exists() for path in targets):
        raise ValueError("output_dir already holds a signal state table")
    client = client or SensorThingsClient(API_BASE)
    polygon = (f"POLYGON(({box[0]} {box[1]},{box[2]} {box[1]},{box[2]} {box[3]},{box[0]} {box[3]},"
               f"{box[0]} {box[1]}))")
    streams, _pages, urls = client.collection("Datastreams", params={
        "$top": 1000, "$expand": "Thing($select=properties)",
        "$filter": f"properties/layerName eq 'primary_signal' and st_intersects(observedArea,geography'{polygon}')"})
    of_group: dict[tuple[str, str], Any] = {}
    for stream in sorted(streams, key=lambda item: int(item["@iot.id"])):
        thing = (stream.get("Thing") or {}).get("properties") or {}
        group = str((stream.get("properties") or {}).get("signalGroupID") or "")
        intersection = str(thing.get("trafficLightsID") or "")
        if CAR in str(thing.get("laneType") or "") and group and intersection:
            of_group.setdefault((intersection, group), stream["@iot.id"])
    if not of_group:
        raise ValueError("no car signal group of the service lies in the bbox")
    stamp = "%Y-%m-%dT%H:%M:%SZ"
    rows: list[list[object]] = []
    without_states = 0
    for (intersection, group), stream_id in sorted(of_group.items()):
        observations, _pages, more = client.collection(f"Datastreams({stream_id})/Observations", params={
            "$top": 10000, "$orderby": "phenomenonTime asc", "$select": "phenomenonTime,result",
            "$filter": (f"phenomenonTime ge {begin.astimezone(UTC).strftime(stamp)} and "
                        f"phenomenonTime lt {end.astimezone(UTC).strftime(stamp)}")})
        urls.extend(more)
        last = None
        for observation in observations:
            state = state_of(observation.get("result"))
            if state is None or state == last:
                continue
            when = datetime.fromisoformat(str(observation["phenomenonTime"]).split("/")[0].replace("Z", "+00:00"))
            rows.append([intersection, group, f"{(when - begin).total_seconds():g}", state])
            last = state
        without_states += last is None
    output_dir.mkdir(parents=True, exist_ok=True)
    with atomic_writer(targets[0], mode="w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(FIELDS)
        writer.writerows(rows)
    report = {"status": "measured", "source": SOURCE, "api_base": API_BASE, "bbox": bbox, "window_begin": window_begin,
              "window_end": window_end, "retrieved_utc": datetime.now(UTC).strftime(stamp),
              "signal_groups": len(of_group), "signal_groups_without_a_state_in_the_window": without_states,
              "switches": len(rows), "signal_states_csv": str(targets[0]), "source_json": str(targets[1])}
    write_json_atomic(targets[1], {**report, "request_urls": urls})
    return report
