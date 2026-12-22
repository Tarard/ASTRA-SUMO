"""Residents per grid cell from a national census, as the home side of trip ends: Germany and France.

- Germany: Statistisches Bundesamt, Zensus 2022, Bevölkerungszahl in Gitterzellen (reference day 15 May 2022), 100 m
  cells; reuse with attribution ("Vervielfältigung und Verbreitung, auch auszugsweise, mit Quellenangabe gestattet",
  data description in the zip). ``x_mp_100m`` and ``y_mp_100m`` are the middle of a cell.
- France: Insee, DGFiP, Cnaf, Cnav, CCMSA, Fichier localisé social et fiscal, Filosofi 2021, 200 m cells
  (insee.fr, statistiques/8735162); Licence Ouverte 2.0, which asks for the source and the date of last update. ``idcar_200m`` names the south-west corner of a cell and ``ind`` its
  residents, not always whole. A cell with too few households carries an approximate value (``i_est_200`` = 1);
  ``imputed_cells`` counts them.

Both grids lie in ETRS89-LAEA (EPSG:3035). A cell without residents is not in the file. The Zensus counts an address in
one cell only, so a large building at a cell edge stands wholly on one side.

A census says where people live, not where they go: ``destination_weight`` stays empty, which means unknown.
"""
from __future__ import annotations

import csv
import io
import re
import tempfile
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple
from urllib.request import Request, urlopen

from pyproj import Transformer

from ..core.artifact_io import atomic_writer, write_json_atomic
from ..core.digests import file_sha256
from .osm_trip_ends import FIELDS


class _Cell(NamedTuple):
    name: str
    x: float  # middle of the cell, EPSG:3035
    y: float
    residents: float
    imputed: bool


def _german(row: dict[str, str]) -> _Cell:
    return _Cell(row["GITTER_ID_100m"], float(row["x_mp_100m"]), float(row["y_mp_100m"]), float(row["Einwohner"]), False)


def _french(row: dict[str, str]) -> _Cell:
    corner = re.fullmatch(r"CRS3035RES200mN(\d+)E(\d+)", row["idcar_200m"])
    if corner is None:
        raise ValueError(f"unknown cell name {row['idcar_200m']!r}")
    return _Cell(row["idcar_200m"], int(corner[2]) + 100.0, int(corner[1]) + 100.0, float(row["ind"]),
                 row["i_est_200"] == "1")


class _Census(NamedTuple):
    source: str
    url: str
    member: str  # end of the name of the CSV in the zip
    delimiter: str
    cell_m: int
    read: Any
    label: str


CENSUSES = {
    "germany": _Census("Statistisches Bundesamt (Destatis), Zensus 2022, Bevölkerungszahl in Gitterzellen",
                       "https://www.destatis.de/static/DE/zensus/gitterdaten/Zensus2022_Bevoelkerungszahl.zip",
                       "100m-Gitter.csv", ";", 100, _german, "zensus 2022 residents"),
    "france": _Census("Insee, DGFiP, Cnaf, Cnav, CCMSA, Filosofi 2021, données au carreau de 200 m",
                      "https://www.insee.fr/fr/statistiques/fichier/8735162/Filosofi2021_carreaux_200m_csv.zip",
                      "carreaux_200m_met.csv", ",", 200, _french, "filosofi 2021 residents"),
}


def write_population(*, country: str, output_dir: Path, bbox: str, grid_file: Path | None = None) -> dict[str, Any]:
    """Write ``trip-ends.csv`` with the residents of every inhabited census cell whose middle lies in the bbox.

    ``country`` is ``germany`` or ``france`` (mainland). ``grid_file`` is a downloaded copy of the census zip; without
    it the file is fetched (18 MB for Germany, 92 MB for France).
    """
    if country not in CENSUSES:
        raise ValueError(f"country is one of {', '.join(sorted(CENSUSES))}")
    census, output_dir = CENSUSES[country], Path(output_dir).resolve()
    box = [float(part) for part in bbox.split(",")]
    if len(box) != 4 or box[0] >= box[2] or box[1] >= box[3]:
        raise ValueError("bbox is west,south,east,north")
    targets = [output_dir / "trip-ends.csv", output_dir / "source.json"]
    if any(path.exists() for path in targets):
        raise ValueError("output_dir already holds a trip-end table")
    with tempfile.TemporaryDirectory(prefix="astra-census-") as scratch:
        path = Path(scratch) / "grid.zip" if grid_file is None else Path(grid_file).resolve(strict=True)
        if grid_file is None:
            with urlopen(Request(census.url, headers={"User-Agent": "ASTRA-SUMO/1.0"}), timeout=600.0) as response:
                path.write_bytes(response.read())
        cells, digest = _cells(path, census, box), file_sha256(path)
    if not cells:
        raise ValueError(f"no inhabited census cell of {country} lies in the bbox")
    output_dir.mkdir(parents=True, exist_ok=True)
    with atomic_writer(targets[0], mode="w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        for (lon, lat), cell in cells:
            writer.writerow({"place_id": cell.name, "lon": f"{lon:.7f}", "lat": f"{lat:.7f}", "size_m": census.cell_m,
                             "origin_weight": f"{cell.residents:g}", "destination_weight": "", "source": census.label})
    report = {"status": "measured", "source": census.source, "url": census.url, "grid_sha256": digest, "bbox": bbox,
              "written_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "inhabited_cells": len(cells),
              "imputed_cells": sum(cell.imputed for _, cell in cells),
              "residents": round(sum(cell.residents for _, cell in cells)),
              "shares_measurements": "none: no traffic count is in it",
              "claim_boundary": "Residents weight the home side of trips; where people go is unknown here.",
              "trip_ends_csv": str(targets[0]), "source_json": str(targets[1])}
    write_json_atomic(targets[1], report)
    return report


def _cells(path: Path, census: _Census, box: list[float]) -> list[tuple[tuple[float, float], _Cell]]:
    to_grid = Transformer.from_crs("EPSG:4326", "EPSG:3035", always_xy=True)
    back = Transformer.from_crs("EPSG:3035", "EPSG:4326", always_xy=True)
    west, south, east, north = to_grid.transform_bounds(*box)
    found = []
    with zipfile.ZipFile(path) as archive:
        member = next((name for name in archive.namelist() if name.endswith(census.member)), None)
        if member is None:
            raise ValueError(f"{path.name} holds no file ending in {census.member}")
        with archive.open(member) as raw:
            for row in csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig"), delimiter=census.delimiter):
                cell = census.read(row)
                if west <= cell.x <= east and south <= cell.y <= north:
                    lon, lat = back.transform(cell.x, cell.y)
                    if box[0] <= lon <= box[2] and box[1] <= lat <= box[3]:
                        found.append(((lon, lat), cell))
    return sorted(found, key=lambda item: item[1].name)
