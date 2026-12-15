from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from astra_sumo.sources.hamburg_lanes import write_hamburg_movements


class _Service:
    """Answers the one request of the adapter from fixed connections of one intersection."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, dict[str, object]]] = []

    def collection(self, path: str, *, params: dict[str, object]):
        self.requests.append((path, params))

        def thing(number: int, name: str, kind: str, ingress: str, egress: str, lines: list, group: str = "K1") -> dict:
            return {"@iot.id": number, "name": name,
                    "properties": {"laneType": kind, "ingressLaneID": ingress, "egressLaneID": egress,
                                   "trafficLightsID": name.split("_")[0]},
                    "Locations": [{"location": {"type": "Feature", "geometry": {"type": "MultiLineString",
                                                                                 "coordinates": lines}}}],
                    "Datastreams": [{"properties": {"layerName": "detector_car", "signalGroupID": "X"}},
                                    {"properties": {"layerName": "primary_signal", "signalGroupID": group}}]}

        # A lane that arrives heading west (listed from the stop line upstream) and leaves west or north.
        ingress = [[9.9900, 53.5500], [9.9902, 53.5500]]
        west = [[[9.9900, 53.5500], [9.9896, 53.5500]], [[9.9896, 53.5500], [9.9890, 53.5500]]]
        north = [[[9.9900, 53.5500], [9.9898, 53.5501], [9.9898, 53.5501], [9.9898, 53.5503]], [[9.9898, 53.5503], [9.9898, 53.5506]]]
        return [thing(2, "77_2", "KFZ", "4", "9", [ingress, *north], "K2"),
                thing(1, "77_1", "KFZ", "4", "8", [ingress, *west]),
                thing(3, "77_3", "Radverkehr", "5", "8", [ingress, *west]),
                thing(4, "77_4", "KFZ", "6", "8", [ingress]),
                thing(5, "78_1", "KFZ/Bus", "1", "2", [[[9.5, 53.5], [9.5002, 53.5]], *west])], [], [
            "https://example.invalid/Things"]


def test_car_connections_with_a_stop_line_in_the_bbox_become_movements(tmp_path: Path) -> None:
    service = _Service()
    report = write_hamburg_movements(output_dir=tmp_path / "out", bbox="9.9,53.5,10.1,53.6", client=service)
    assert [path for path, _ in service.requests] == ["Things"]
    assert "st_intersects(Locations/location,geography'POLYGON((9.9 53.5," in str(service.requests[0][1]["$filter"])
    # The cycle connection, the one without its three lines and the one whose stop line lies outside stay out.
    assert (report["car_movements"], report["car_lanes"], report["intersections"]) == (2, 1, 1)
    assert (report["connections_of_other_traffic_left_out"], report["connections_without_three_lines_left_out"],
            report["connections_with_a_stop_line_outside_the_bbox"]) == (1, 1, 1)
    rows = list(csv.DictReader((tmp_path / "out/movements.csv").open(encoding="utf-8")))
    assert [(row["intersection"], row["lane"], row["exit_lane"], row["signal_group"]) for row in rows] \
        == [("77", "4", "8", "K1"), ("77", "4", "9", "K2")]
    # The lane is listed from the stop line upstream: travel there heads west. The exit heading is that of the
    # path's end, whatever points repeat before it: one movement leaves west, one north.
    assert {float(row["heading_deg"]) for row in rows} == {270.0}
    assert [round(float(row["exit_heading_deg"])) for row in rows] == [270, 0]
    assert (rows[0]["lon"], rows[0]["lat"], rows[0]["exit_lon"]) == ("9.9900000", "53.5500000", "9.9896000")
    source = json.loads((tmp_path / "out/source.json").read_text(encoding="utf-8"))
    assert "dl-de/by-2-0" in source["source"] and source["request_urls"] == ["https://example.invalid/Things"]
    with pytest.raises(ValueError, match="already holds"):
        write_hamburg_movements(output_dir=tmp_path / "out", bbox="9.9,53.5,10.1,53.6", client=service)
    with pytest.raises(ValueError, match="west,south,east,north"):
        write_hamburg_movements(output_dir=tmp_path / "other", bbox="10.1,53.5,9.9,53.6", client=service)
    with pytest.raises(ValueError, match="no car connection"):
        write_hamburg_movements(output_dir=tmp_path / "empty", bbox="8.0,50.0,8.1,50.1", client=service)
