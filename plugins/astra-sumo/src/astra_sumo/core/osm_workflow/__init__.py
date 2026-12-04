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
    _command_path_for_cwd,
    _command_result_report,
    _connection_mode_gate_value,
    _controlled_tls_connection_count_from_net_file,
    _delta_count_score,
    _delta_failed_fields_by_junction,
    _followup_reference_delta_structural_only,
    _gate_value,
    _has_tls_incompatibility_warning,
    _hash_scoped_tls_batch_artifacts,
    _int_field,
    _intish,
    _junction_aggregation_summary,
    _load_review_decisions_file,
    _osm_highway_classes,
    _osm_tag_values,
    _plain_output_prefix,
    _prune_stale_plain_tllogics,
    _queue_path_value,
    _reference_join_audit_can_seed_teacher_guided_queue,
    _restore_false_traffic_light_plain_node_types,
    _road_connectivity_gate_status,
    _road_connectivity_seed_geometry_owner_ids,
    _road_connectivity_split_root_aliases,
    _road_level_scope_fields,
    _run_road_connectivity_seed_probe,
    _safe_path_part,
    _scoped_tls_batch_artifact_paths,
    _supports_keyword,
    _synthesize_missing_plain_edge_types,
    _teacher_owner_ids,
    _teacher_tls_has_multiple_internal_owners,
    _tls_aggregation_preserves_controlled_connections,
    _tls_review_summary,
)
from .stages import (  # noqa: F401 - compatibility re-export
    _blocked_road_level_scope_report,
    _connectivity_quality,
    _controlled_tls_connection_count_from_delta,
    _movement_rebuild_mismatch_score,
    _movement_rebuild_reference_delta_promotion_decision,
    _normalize_sumo_net,
    _reference_delta_promotion_decision,
    _routeability_scale_profile,
    _run_tls_movement_routeability_smoke,
    _should_run_tls_aggregation,
    _structural_delta_key_count,
    _sumo_load_net,
    _teacher_guided_queue_has_replay_candidates,
    _cleanup_outcome,
    _cleanup_review_required_gates,
    _tls_gate_value,
    _tls_semantic_delta_score,
    _total_structural_delta_score,
    export_plain_net_for_teacher_guided_repair,
)
from .cleanup import _routeability_long_signal_cycles  # noqa: F401
from .network_layers_section import _workflow_network_layers_section  # noqa: F401
from .cleanup import run_osm_cleanup_workflow  # noqa: F401
from .stages import PARTIAL_MAIN_COMPONENT_RATIO  # noqa: F401
from .helpers import TLS_SEMANTIC_DELTA_KEYS  # noqa: F401
from ._shared import _NETWORK_LAYER_ERRORS  # noqa: F401
from .teacher_replay import _run_direct_local_teacher_replay  # noqa: F401 - the Hamburg teacher workflow still replays through it
