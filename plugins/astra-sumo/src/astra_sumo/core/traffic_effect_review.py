"""Order development review by measured model effects and unresolved evidence."""

from __future__ import annotations

from collections import Counter, defaultdict



_CONFLICTS = {
    "protected_green_movement_conflict",
    "permissive_conflict_without_yield_relation",
}
_GEOMETRY = {
    "path_endpoint_gap", "path_width_transition_centerline_offset", "lane_rank_jump",
    "crossed_lane_mapping", "turn_lane_order_inversion",
    "left_turn_not_innermost_lane", "right_turn_not_outermost_lane",
}
_SUPPLY = {"destination_lane_merge", "ambiguous_target_lane_fanout"}


def rank_traffic_effects(connection, *, safety=None, owners=None, changes=(), parent_safety=None):
    """Keep every input finding as a reference in one deterministic review group."""
    members = []
    owners = owners or {}
    tls_sites = defaultdict(set)

    def add(audit, pointer, category, site, severity, *, priority=4,
            effect="unknown", basis="unresolved", witness=None, parent_relation="not_compared"):
        members.append({"audit": audit, "pointer": pointer, "category": category,
                        "site_ids": sorted(site), "original_severity": severity,
                        "priority": priority, "effect": effect, "basis": basis,
                        "witness": witness, "parent_relation": parent_relation})

    def connection_rows(record, base, site):
        for key in ("structural_failures", "review_findings"):
            for index, text in enumerate(record.get(key, [])):
                category = text.split(":")[1]
                priority, effect, basis = 4, "unknown", "unresolved"
                if category == "internal_path_mode_permission_empty":
                    priority, effect, basis = 2, "movement_access", "model_permission_intersection_empty"
                elif category in _GEOMETRY:
                    priority, effect, basis = 5, "geometry", "geometry_only_route_effect_unmeasured"
                elif category in _SUPPLY:
                    effect, basis = "lane_supply", "lane_assignment_requires_reference"
                add("connection", f"{base}/{key}/{index}", category, site, key,
                    priority=priority, effect=effect, basis=basis, witness=text)

    for index, junction in enumerate(connection.get("junctions", [])):
        connection_rows(junction.get("connection_mode_audit", {}),
                        f"/junctions/{index}/connection_mode_audit", [junction["junction_id"]])
        for key in ("structural_failures", "review_findings"):
            for text in junction.get("tls_link_binding_audit", {}).get(key, []):
                tls_sites[text].add(junction["junction_id"])
    # Global TLS lists already contain the per-junction TLS findings.
    connection_rows(connection.get("tls_link_binding_audit", {}), "/tls_link_binding_audit", [])
    for member in members:
        if member["pointer"].startswith("/tls_link_binding_audit/"):
            member["site_ids"] = sorted(tls_sites[member["witness"]])
    for index, text in enumerate(connection.get("configuration_failures", [])):
        add("connection", f"/configuration_failures/{index}", text.split(":")[1], [],
            "structural_failures", witness=text)

    if safety is not None:
        parent_signatures = {row["witness_signature"] for row in parent_safety["findings"]} if parent_safety else set()
        conflicts = {row["conflict_id"]: row for row in safety["conflict_graph"]["conflicts"]}
        for index, row in enumerate(safety["findings"]):
            category, witness = row["category"], row["witness"]
            conflict = conflicts.get(witness.get("conflict_id"))
            sites = set() if conflict else set(owners.get(row["subject_id"], ()))
            if conflict:
                for key in ("movement_a_id", "movement_b_id"):
                    sites.update(owners.get(conflict[key], ()))
            priority, effect, basis = 4, "unknown", "coverage_or_control_unresolved"
            if conflict:
                effect, basis = "conflict", f"{conflict['certainty']}_geometry_control_requires_review"
                if category in _CONFLICTS and conflict["certainty"] == "confirmed":
                    priority, basis = 1, "model_geometry_and_signal_conflict"
            elif category == "movement_path_permission_empty":
                priority, effect, basis = 2, "movement_access", "model_permission_intersection_empty"
            add("safety", f"/findings/{index}", category, sites, row["severity"],
                priority=priority, effect=effect, basis=basis, witness=witness,
                parent_relation=("present_in_parent" if row["witness_signature"] in parent_signatures
                                 else "not_present_in_parent") if parent_safety is not None else "not_compared")

    for index, change in enumerate(changes):
        add("comparison", f"/changes/{index}", change["category"], change["site_ids"], "change",
            priority=change["priority"], effect=change["effect"], basis=change["basis"], witness=change)

    groups = defaultdict(list)
    for member in members:
        location = tuple(member["site_ids"]) or (member["audit"], member["pointer"])
        key = (member["priority"], member["effect"], member["basis"],
               location, member["category"], member["original_severity"], member["parent_relation"])
        groups[key].append(member)
    ranked = []
    for key, rows in sorted(groups.items()):
        ranked.append({"priority": key[0], "effect": key[1], "basis": key[2],
                       "site_ids": rows[0]["site_ids"], "category": key[4], "original_severity": key[5],
                       "parent_relation": key[6],
                       "member_count": len(rows), "representative": rows[0],
                       "members": [{"audit": row["audit"], "pointer": row["pointer"]} for row in rows]})
    expected = (connection.get("structural_failure_count", 0) + connection.get("review_finding_count", 0)
                + len(safety["findings"] if safety is not None else []) + len(changes))
    if len(members) != expected:
        raise ValueError("Traffic review finding counts do not match the original audits")
    blocked = connection.get("status") in {"fail", "blocked"} or (
        safety is not None and safety.get("status") in {"fail", "blocked"})
    return {"schema": "astra.traffic-effect-review/v1",
            "status": "blocked" if blocked else "review_required" if members else "pass",
            "automatic_promotion_gate": "blocked", "ranking_role": "development_review_order_only",
            "input_finding_count": expected, "grouped_finding_count": len(members),
            "review_group_count": len(ranked), "lost_finding_count": 0,
            "priority_counts": dict(sorted(Counter(row["priority"] for row in members).items())),
            "effect_counts": dict(sorted(Counter(row["effect"] for row in members).items())),
            "parent_relation_counts": dict(sorted(Counter(row["parent_relation"] for row in members).items())),
            "false_alarm_rate": None, "route_effect": "not_measured",
            "capacity_veh_per_hour": None, "ranked_groups": ranked,
            "limitations": ["Priority is review order, not a safety rating or field defect label.",
                            "Geometry and envelope overlap do not prove a route loss or collision.",
                            "Lane supply is a capacity proxy. No saturation flow is estimated.",
                            "Unknown effects and original audit blockers remain unresolved.",
                            "No independently adjudicated field findings are supplied to estimate a false-alarm rate."]}
