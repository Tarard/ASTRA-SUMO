from __future__ import annotations

import csv
import json
import zipfile
from pathlib import Path

import pytest

from astra_sumo.sources.osm_trip_ends import write_osm_trip_ends
from astra_sumo.sources.population import write_population

BBOX = "9.990,53.550,10.010,53.560"


def _rows(path: Path) -> list[dict[str, str]]:
    return list(csv.DictReader(path.open(encoding="utf-8")))


class _Osm:
    """Square areas and tagged points as an OSM file; a side of 0.0003 degrees of latitude is 33.4 m."""

    def __init__(self) -> None:
        self.nodes: list[str] = []
        self.ways: list[str] = []

    @staticmethod
    def _tags(tags: dict[str, str]) -> str:
        return "".join(f'<tag k="{key}" v="{value}"/>' for key, value in tags.items())

    def point(self, lon: float, lat: float, **tags: str) -> int:
        self.nodes.append(f'<node id="{len(self.nodes) + 1}" version="1" lon="{lon:.7f}" lat="{lat:.7f}">{self._tags(tags)}</node>')
        return len(self.nodes)

    def square(self, lon: float, lat: float, side: float = 0.0003, **tags: str) -> None:
        corners = [self.point(lon + dx, lat + dy) for dx, dy in ((0, 0), (side, 0), (side, side), (0, side))]
        refs = "".join(f'<nd ref="{node}"/>' for node in [*corners, corners[0]])
        named = {key.replace("levels", "building:levels"): value for key, value in tags.items()}
        self.ways.append(f'<way id="{len(self.ways) + 1}" version="1">{refs}{self._tags(named)}</way>')

    def write(self, path: Path) -> Path:
        path.write_text(f'<osm version="0.6">{"".join(self.nodes)}{"".join(self.ways)}</osm>', encoding="utf-8")
        return path


def _weights(tmp_path: Path, osm: _Osm, name: str) -> tuple[float, float, dict]:
    report = write_osm_trip_ends(osm_file=osm.write(tmp_path / f"{name}.osm"), output_dir=tmp_path / name, bbox=BBOX)
    rows = _rows(tmp_path / name / "trip-ends.csv")
    return (sum(float(row["origin_weight"]) for row in rows), sum(float(row["destination_weight"]) for row in rows), report)


def _footprint(tmp_path: Path) -> float:
    osm = _Osm()
    osm.square(9.9950, 53.5550, building="house", levels="1")
    return _weights(tmp_path, osm, "one")[0]


def test_buildings_weigh_the_home_or_the_activity_side_by_floor_area(tmp_path: Path) -> None:
    footprint = _footprint(tmp_path)
    assert footprint == pytest.approx(33.4 * 19.9, rel=0.02)
    osm = _Osm()
    osm.square(9.9950, 53.5550, building="apartments", levels="4")
    osm.square(9.9960, 53.5550, building="office", levels="6")
    osm.square(9.9970, 53.5550, building="garages", levels="1")  # nobody travels to a garage itself
    osm.square(9.9800, 53.5550, building="office", levels="50")  # outside the box
    home, activity, report = _weights(tmp_path, osm, "named")
    assert (home, activity) == (pytest.approx(4 * footprint, rel=0.01), pytest.approx(6 * footprint, rel=0.01))
    assert report["buildings"] == 2 and report["share_of_floor_area"]["building_tag"] == 1


def test_a_building_without_a_use_takes_its_own_place_then_the_land_then_half(tmp_path: Path) -> None:
    footprint = _footprint(tmp_path)
    osm = _Osm()
    osm.square(9.9945, 53.5545, side=0.0015, landuse="residential")
    osm.square(9.9950, 53.5550, building="yes", levels="2")  # on residential land: home
    osm.square(9.9980, 53.5550, building="yes", levels="2", shop="supermarket")  # its own tag: activity
    osm.square(10.0000, 53.5550, building="yes", levels="2")  # nothing says: half and half
    home, activity, report = _weights(tmp_path, osm, "unnamed")
    assert (home, activity) == (pytest.approx(3 * footprint, rel=0.01), pytest.approx(3 * footprint, rel=0.01))
    assert report["share_of_floor_area"]["half_of_each"] == pytest.approx(1 / 3, abs=0.01)


def test_a_shop_in_a_home_takes_one_storey_and_street_furniture_none(tmp_path: Path) -> None:
    footprint = _footprint(tmp_path)
    osm = _Osm()
    osm.square(9.9950, 53.5550, building="apartments", levels="4")
    osm.point(9.9951, 53.5551, shop="bakery")
    osm.square(9.9970, 53.5550, building="apartments")  # storeys not stated: the box's median, 4
    osm.point(9.9971, 53.5551, amenity="bench")
    home, activity, report = _weights(tmp_path, osm, "shops")
    assert (home, activity) == (pytest.approx(7 * footprint, rel=0.01), pytest.approx(footprint, rel=0.01))
    assert report["share_of_floor_area"]["storeys_not_stated"] == pytest.approx(0.5, abs=0.01)


def test_an_extract_without_buildings_is_an_error_not_an_empty_table(tmp_path: Path) -> None:
    osm = _Osm()
    osm.point(9.9951, 53.5551, shop="bakery")
    with pytest.raises(ValueError, match="no building"):
        write_osm_trip_ends(osm_file=osm.write(tmp_path / "none.osm"), output_dir=tmp_path / "none", bbox=BBOX)
    assert not (tmp_path / "none").exists()


def test_census_cells_in_the_box_carry_residents_and_no_activity(tmp_path: Path) -> None:
    grid = tmp_path / "grid.zip"
    # The middle of a cell at 53.55 N, 10.00 E in ETRS89-LAEA, one far away.
    with zipfile.ZipFile(grid, "w") as archive:
        archive.writestr("Zensus2022_Bevoelkerungszahl_100m-Gitter.csv",
                         "GITTER_ID_100m;x_mp_100m;y_mp_100m;Einwohner\nin;4321050;3383050;57\nfar;4337050;2689150;4\n")
    from pyproj import Transformer
    lon, lat = Transformer.from_crs("EPSG:3035", "EPSG:4326", always_xy=True).transform(4321050, 3383050)
    box = f"{lon - 0.01},{lat - 0.01},{lon + 0.01},{lat + 0.01}"
    report = write_population(country="germany", output_dir=tmp_path / "out", bbox=box, grid_file=grid)
    rows = _rows(tmp_path / "out/trip-ends.csv")
    assert [(row["place_id"], row["origin_weight"], row["destination_weight"], row["size_m"]) for row in rows] == [
        ("in", "57", "", "100")]  # where people go is unknown, not zero
    assert (float(rows[0]["lon"]), float(rows[0]["lat"])) == (pytest.approx(lon), pytest.approx(lat))
    assert (report["residents"], report["inhabited_cells"]) == (57, 1)
    assert "Zensus 2022" in json.loads((tmp_path / "out/source.json").read_text(encoding="utf-8"))["source"]
    with pytest.raises(ValueError, match="no inhabited census cell"):
        write_population(country="germany", output_dir=tmp_path / "sea", bbox="2.30,48.85,2.36,48.87", grid_file=grid)


def test_a_french_cell_is_named_by_its_corner_and_says_when_its_value_is_approximate(tmp_path: Path) -> None:
    grid = tmp_path / "grid.zip"
    with zipfile.ZipFile(grid, "w") as archive:
        archive.writestr("carreaux_200m_mart.csv", "idcar_200m,i_est_200,ind\n")
        archive.writestr("carreaux_200m_met.csv",
                         "idcar_200m,i_est_200,ind\nCRS3035RES200mN2890000E3761000,0,812.5\nCRS3035RES200mN2890200E3761000,1,3\n")
    from pyproj import Transformer
    lon, lat = Transformer.from_crs("EPSG:3035", "EPSG:4326", always_xy=True).transform(3761100, 2890100)
    report = write_population(country="france", output_dir=tmp_path / "out", grid_file=grid,
                              bbox=f"{lon - 0.01},{lat - 0.01},{lon + 0.01},{lat + 0.01}")
    rows = _rows(tmp_path / "out/trip-ends.csv")
    assert [(row["origin_weight"], row["size_m"]) for row in rows] == [("812.5", "200"), ("3", "200")]
    assert (float(rows[0]["lon"]), float(rows[0]["lat"])) == (pytest.approx(lon), pytest.approx(lat))
    assert (report["inhabited_cells"], report["imputed_cells"]) == (2, 1)
    with pytest.raises(ValueError, match="country is one of"):
        write_population(country="atlantis", output_dir=tmp_path / "no", bbox=BBOX, grid_file=grid)
