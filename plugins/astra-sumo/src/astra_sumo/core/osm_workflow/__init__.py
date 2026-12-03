"""The OSM cleanup workflow. Each stage lives in its own module; this package keeps the names callers import."""

from __future__ import annotations

from ..network.network_plan import NETWORK_PLAN_QUESTION, derive_network_plan, resolve_network_layers  # noqa: F401
from ..road.road_scope import (  # noqa: F401 - compatibility re-export
    ROAD_LEVEL_SCOPE_OPTIONS,
    RECOMMENDED_ROAD_LEVEL_SCOPE,
)
from .helpers import (  # noqa: F401 - compatibility re-export
    _boundary_completeness_gate_value,
    _build_gate_value,
    _candidate_fields,
    _class_set,
    _command_path_for_cwd,
    _command_result_report,
    _connection_mode_gate_value,
    _controlled_tls_connection_count_from_net_file,
    _delta_count_score,
    _delta_failed_fields_by_junction,
    _filter_teacher_guided_queue_to_mismatch_fields,
    _followup_reference_delta_structural_only,
    _gate_value,
    _has_tls_incompatibility_warning,
    _hash_scoped_tls_batch_artifacts,
    _int_field,
    _intish,
    _junction_aggregation_summary,
    _list_field_count,
    _load_review_decisions_file,
    _low_vehicle_control_candidate_limits,
    _osm_highway_classes,
    _osm_tag_values,
    _plain_output_prefix,
    _prune_stale_plain_tllogics,
    _queue_path_value,
    _reference_bbox_fields,
    _reference_join_audit_can_seed_teacher_guided_queue,
    _reference_visual_tls_guess_signal_distances,
    _restore_false_traffic_light_plain_node_types,
    _road_connectivity_gate_status,
    _road_connectivity_seed_geometry_owner_ids,
    _road_connectivity_split_root_aliases,
    _road_level_scope_fields,
    _run_road_connectivity_seed_probe,
    _safe_path_part,
    _same_path_value,
    _scoped_tls_batch_artifact_paths,
    _supports_keyword,
    _synthesize_missing_plain_edge_types,
    _teacher_guided_direct_replay_needed,
    _teacher_guided_equivalent_approach_edge_map,
    _teacher_guided_exemplar_ready_stats,
    _teacher_owner_ids,
    _teacher_tls_has_multiple_internal_owners,
    _tls_aggregation_preserves_controlled_connections,
    _tls_control_review_category_counts,
    _tls_guess_signal_distance_label,
    _tls_representative_id_map,
    _tls_review_summary,
)
from .stages import (  # noqa: F401 - compatibility re-export
    _blocked_place_report,
    _blocked_road_level_scope_report,
    _connectivity_quality,
    _controlled_tls_connection_count_from_delta,
    _corridor_geometry_simplification_promotion_decision,
    _effective_tls_controlled_connection_preservation,
    _first_teacher_owner_id,
    _junction_pattern_index_gate,
    _junction_pattern_residual_stats,
    _junction_semantic_gate,
    _movement_rebuild_mismatch_score,
    _movement_rebuild_reference_delta_promotion_decision,
    _normalize_sumo_net,
    _reference_bbox_scope_gate,
    _reference_delta_promotion_decision,
    _reference_hierarchy_gate,
    _reference_hierarchy_type_repair_promotion_decision,
    _reference_join_aggregation_gate,
    _reference_join_gate,
    _reference_scope_gate,
    _reference_scope_pruning_gate,
    _reference_topology_parity_gate,
    _reference_visual_source_osm_path,
    _restore_followup_internal_regressions,
    _road_connectivity_best_variant_file,
    _road_connectivity_gate_counts,
    _road_connectivity_owner_ids,
    _road_connectivity_parity_gate_status,
    _road_connectivity_promoted_variant_file,
    _road_connectivity_replay_batch_report,
    _road_connectivity_seed_delta_score,
    _road_connectivity_seed_probe_improved,
    _routeability_scale_profile,
    _run_owner_road_connectivity_replay,
    _run_road_connection_topology_replay,
    _run_road_connectivity_replay_sequence,
    _run_road_connectivity_split_root_alias_repair,
    _run_teacher_guided_queue_replay,
    _run_tls_movement_routeability_smoke,
    _scope_pruning_promotion_decision,
    _should_run_tls_aggregation,
    _structural_delta_key_count,
    _sumo_load_net,
    _teacher_guided_application_stats,
    _teacher_guided_best_variant_file,
    _teacher_guided_junction_parity_gate,
    _teacher_guided_movement_gap_stats,
    _teacher_guided_parity_gate,
    _teacher_guided_queue_has_replay_candidates,
    _teacher_guided_seed_candidate,
    _tls_connection_repair_promotion_decision,
    _cleanup_outcome,
    _cleanup_review_required_gates,
    _tls_gate_value,
    _tls_semantic_delta_score,
    _topology_metric,
    _total_structural_delta_score,
    export_plain_net_for_teacher_guided_repair,
)
from .cleanup import _routeability_long_signal_cycles  # noqa: F401
from .teacher_replay import _run_direct_local_teacher_replay  # noqa: F401
from .network_layers_section import _workflow_network_layers_section  # noqa: F401
from .reference_sections import _workflow_reference_comparison_section  # noqa: F401
from .reference_sections import _workflow_reference_matched_gate_section  # noqa: F401
from .reference_sections import _workflow_reference_matched_section  # noqa: F401
from .reference_sections import _workflow_reference_visual_detail_section  # noqa: F401
from .reference_sections import _workflow_scope_pruning_section  # noqa: F401
from .teacher_guided_section import _workflow_teacher_guided_repair_section  # noqa: F401
from .tls_section import _workflow_tls_aggregation_section  # noqa: F401
from .teacher_replay import run_final_direct_replay_candidates  # noqa: F401
from .cleanup import run_osm_cleanup_workflow  # noqa: F401
from .teacher_replay import run_scoped_teacher_tls_cell_batch  # noqa: F401
from .stages import PARTIAL_MAIN_COMPONENT_RATIO  # noqa: F401
from .helpers import TLS_SEMANTIC_DELTA_KEYS  # noqa: F401
from ._shared import _NETWORK_LAYER_ERRORS  # noqa: F401
from ._shared import _WORKFLOW_UNSET  # noqa: F401
