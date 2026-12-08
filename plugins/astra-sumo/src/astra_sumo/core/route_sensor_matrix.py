from __future__ import annotations

import csv
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

import numpy as np


def audit_route_sensor_incidence(
    candidate_manifest_csv: Path,
    edge_data_file: Path,
) -> dict[str, object]:
    """Describe what edge counts can identify about candidate-route flows.

    For one measurement interval, ``A[s, r]`` is the number of times route
    ``r`` traverses measured edge ``s``.  A count vector therefore constrains
    route multiplicities through ``A @ x = y``.  This audit intentionally does
    not solve that system.  It records rank, nullity and indistinguishable
    route classes before a sampler or optimizer chooses one feasible member.

    The matrix is static: it does not model travel-time shifts between bins,
    lane changes or congestion.  SUMO detector output remains the authoritative
    outer-loop validation for those effects.
    """

    candidate_path = Path(candidate_manifest_csv).resolve(strict=True)
    edge_data_path = Path(edge_data_file).resolve(strict=True)

    with candidate_path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    route_ids: list[str] = []
    route_edges: list[tuple[str, ...]] = []
    for row in rows:
        route_id = str(row.get("route_id", "")).strip()
        edges = tuple(str(row.get("edges", "")).split())
        if not route_id or not edges:
            continue
        if route_id in route_ids:
            raise ValueError(f"duplicate candidate route id: {route_id}")
        route_ids.append(route_id)
        route_edges.append(edges)
    if not route_ids:
        raise ValueError("candidate route manifest contains no usable routes")

    root = ET.parse(edge_data_path).getroot()
    intervals = root.findall("interval")
    constrained_edges = sorted(
        {
            str(edge.attrib.get("id", "")).strip()
            for interval in intervals
            for edge in interval.findall("edge")
            if str(edge.attrib.get("id", "")).strip()
        }
    )
    if not constrained_edges:
        raise ValueError("edge count file contains no constrained edges")

    matrix = np.asarray(
        [
            [edges.count(edge_id) for edges in route_edges]
            for edge_id in constrained_edges
        ],
        dtype=np.int64,
    )
    rank = int(np.linalg.matrix_rank(matrix))
    sensor_overlap = matrix @ matrix.T
    singular_values = [float(value) for value in np.linalg.svd(matrix, compute_uv=False)]
    nonzero_singular_values = [value for value in singular_values if value > 1e-12]
    route_count = len(route_ids)
    interval_count = len(intervals)

    classes: dict[tuple[int, ...], list[str]] = defaultdict(list)
    for column, route_id in enumerate(route_ids):
        signature = tuple(int(value) for value in matrix[:, column])
        classes[signature].append(route_id)
    class_rows = [
        {
            "signature": list(signature),
            "route_count": len(members),
            "route_ids": sorted(members),
        }
        for signature, members in sorted(classes.items())
    ]
    zero_signature = tuple(0 for _ in constrained_edges)
    zero_routes = sorted(classes.get(zero_signature, []))
    equivalent_classes = [row for row in class_rows if int(row["route_count"]) > 1]

    identifiability_status = (
        "underdetermined-unbounded-without-prior"
        if zero_routes
        else "underdetermined"
        if rank < route_count
        else "full-column-rank"
    )
    return {
        "status": "pass",
        "claim_status": identifiability_status,
        "identifiability_status": identifiability_status,
        "matrix_definition": "A[s,r] = traversals of measured edge s by candidate route r",
        "shape": {"sensor_rows": len(constrained_edges), "route_columns": route_count},
        "constrained_edges": constrained_edges,
        "route_ids": route_ids,
        "rank": rank,
        "nullity": route_count - rank,
        "singular_values": singular_values,
        "observed_subspace_condition_number": (
            max(nonzero_singular_values) / min(nonzero_singular_values)
            if nonzero_singular_values
            else None
        ),
        "sensor_route_overlap": {
            "edge_order": constrained_edges,
            "matrix": sensor_overlap.tolist(),
            "definition": "(A @ A.T)[i,j] counts candidate-route traversals shared by measured edges i and j",
        },
        "interval_count": interval_count,
        "independent_bin_expansion": {
            "variable_count": route_count * interval_count,
            "rank_upper_bound": rank * interval_count,
            "nullity_lower_bound": (route_count - rank) * interval_count,
        },
        "distinct_route_signature_count": len(classes),
        "equivalent_route_class_count": len(equivalent_classes),
        "equivalent_route_classes": equivalent_classes,
        "unobserved_route_count": len(zero_routes),
        "unobserved_route_ids": zero_routes,
        "all_route_signature_classes": class_rows,
        "claim_boundary": (
            "Static edge-incidence identifiability only. Equal columns cannot be distinguished by these counts. "
            "A zero-incidence route is unconstrained and may make the feasible set unbounded unless a boundary or "
            "prior constraint is supplied. Travel-time shifts, lane selection, queues and signal control must be "
            "evaluated from SUMO E1 output."
        ),
    }
