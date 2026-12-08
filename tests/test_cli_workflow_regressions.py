from __future__ import annotations

import json

import pytest

from astra_sumo import cli
from astra_sumo import mcp_contract_tools as contract


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("complete", 0),
        ("ready", 0),
        ("review_required", 1),
        ("review_ready", 1),
        ("topology_ready", 1),
        ("classified", 1),
        ("fail", 3),
        ("blocked", 3),
        ("error", 3),
        ("timeout", 3),
        ("cleanup_failed", 3),
        ("fetch_error", 3),
        ("blocked_pending_review", 3),
        ("invalid", 3),
        (None, 3),
    ],
)
def test_cli_maps_domain_statuses_to_exit_codes(status: str | None, expected: int) -> None:
    assert cli._exit_code({"status": status}) == expected


def test_cli_network_routeability_runs_the_long_check(monkeypatch, capsys) -> None:
    calls: list[dict[str, object]] = []

    def fake_routeability(**kwargs: object) -> dict[str, object]:
        calls.append(kwargs)
        return {"status": "pass", "claim_status": "construction-check"}

    monkeypatch.setattr(cli, "sumo_network_routeability_audit", fake_routeability, raising=False)

    exit_code = cli.main(
        [
            "network",
            "routeability",
            "network.net.xml",
            "audit-output",
            "--vehicle-count",
            "12",
            "--timeout-seconds",
            "90",
            "--json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert payload["status"] == "pass"
    assert calls == [
        {
            "net_file": "network.net.xml",
            "output_dir": "audit-output",
            "prefix": "routeability_audit",
            "vehicle_count": 12,
            "seed": 42,
            "initial_end": 300,
            "max_end": 2400,
            "timeout_seconds": 90.0,
        }
    ]


def test_persistent_session_abort_preserves_the_core_default_reason(monkeypatch) -> None:
    calls: list[dict[str, object]] = []

    def fake_session(**kwargs: object) -> dict[str, object]:
        calls.append(kwargs)
        return {"status": "pass", "operation": kwargs["operation"]}

    monkeypatch.setattr(contract, "sumo_netedit_session", fake_session)

    result = contract.astra_netedit_close("session-2", mode="abort")
    assert result.status == "pass"
    assert calls[0]["reason"] == "caller_aborted"
