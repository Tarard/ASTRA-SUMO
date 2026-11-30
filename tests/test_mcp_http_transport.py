from __future__ import annotations

import pytest

from astra_sumo import server


def test_default_transport_is_stdio(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("ASTRA_MCP_TRANSPORT", "ASTRA_MCP_HOST", "ASTRA_MCP_PORT"):
        monkeypatch.delenv(name, raising=False)
    options = server.parse_transport_args([])
    assert options.transport == "stdio"
    assert options.host == "127.0.0.1"
    assert options.port == 8000


def test_http_options_from_arguments() -> None:
    options = server.parse_transport_args(
        ["--transport", "streamable-http", "--host", "0.0.0.0", "--port", "9100"]
    )
    assert (options.transport, options.host, options.port) == ("streamable-http", "0.0.0.0", 9100)


def test_http_options_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ASTRA_MCP_TRANSPORT", "streamable-http")
    monkeypatch.setenv("ASTRA_MCP_HOST", "0.0.0.0")
    monkeypatch.setenv("ASTRA_MCP_PORT", "9200")
    options = server.parse_transport_args([])
    assert (options.transport, options.host, options.port) == ("streamable-http", "0.0.0.0", 9200)


def test_unknown_transport_is_rejected() -> None:
    with pytest.raises(SystemExit):
        server.parse_transport_args(["--transport", "sse"])


def test_create_server_applies_host_and_port() -> None:
    mcp_server = server.create_server(host="0.0.0.0", port=9300)
    assert mcp_server.settings.host == "0.0.0.0"
    assert mcp_server.settings.port == 9300


def test_create_server_defaults_unchanged() -> None:
    mcp_server = server.create_server()
    assert mcp_server.settings.host == "127.0.0.1"
