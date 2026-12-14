from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence
from urllib.parse import urlencode, urljoin, urlparse
from urllib.request import Request, urlopen

from ..digital_twin import (
    CountStream,
)


Transport = Callable[[Request, float], bytes]


class SensorThingsClient:
    """Small, auditable OGC SensorThings JSON client.

    It follows only server-provided ``@iot.nextLink`` URLs on the same origin.  It
    intentionally does not scrape Hamburg web pages; the metadata pages above are
    provenance references, while all records come from the official REST service.
    """

    def __init__(
        self,
        base_url: str,
        *,
        timeout_seconds: float = 60.0,
        max_pages: int = 200,
        max_records: int = 200_000,
        transport: Transport | None = None,
    ) -> None:
        parsed = urlparse(base_url)
        if parsed.scheme != "https" or not parsed.netloc:
            raise ValueError("SensorThings base_url must be an absolute HTTPS URL")
        self.base_url = base_url.rstrip("/") + "/"
        self.timeout_seconds = timeout_seconds
        self.max_pages = max_pages
        self.max_records = max_records
        self.transport = transport or _urlopen_bytes
        self._origin = (parsed.scheme, parsed.netloc)

    def collection(
        self,
        entity_path: str,
        *,
        params: Mapping[str, str | int] | None = None,
        record_limit: int | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
        url = self._url(entity_path, params=params)
        values: list[dict[str, Any]] = []
        pages: list[dict[str, Any]] = []
        request_urls: list[str] = []
        for _page_index in range(self.max_pages):
            self._assert_same_origin(url)
            request = Request(url, headers={"Accept": "application/json", "User-Agent": "ASTRA-SUMO/1.0"})
            payload = json.loads(self.transport(request, self.timeout_seconds).decode("utf-8"))
            if not isinstance(payload, dict) or not isinstance(payload.get("value", []), list):
                raise ValueError(f"SensorThings response is not a collection: {url}")
            pages.append(payload)
            request_urls.append(url)
            values.extend(item for item in payload.get("value", []) if isinstance(item, dict))
            if record_limit is not None and len(values) >= record_limit:
                return values[:record_limit], pages, request_urls
            if len(values) > self.max_records:
                raise ValueError(f"SensorThings record limit exceeded ({self.max_records})")
            next_link = payload.get("@iot.nextLink")
            if not next_link:
                return values, pages, request_urls
            url = str(next_link)
        raise ValueError(f"SensorThings page limit exceeded ({self.max_pages})")

    def bytes(self, url: str) -> bytes:
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.netloc:
            raise ValueError("download URL must be absolute HTTPS")
        request = Request(url, headers={"Accept": "application/xml,text/xml,*/*", "User-Agent": "ASTRA-SUMO/1.0"})
        return self.transport(request, self.timeout_seconds)

    def _url(self, entity_path: str, *, params: Mapping[str, str | int] | None) -> str:
        url = urljoin(self.base_url, entity_path.lstrip("/"))
        return f"{url}?{urlencode(params)}" if params else url

    def _assert_same_origin(self, url: str) -> None:
        parsed = urlparse(url)
        if (parsed.scheme, parsed.netloc) != self._origin:
            raise ValueError(f"refusing cross-origin SensorThings pagination URL: {url}")


def parse_hamburg_count_streams(values: Iterable[Mapping[str, Any]]) -> list[CountStream]:
    streams: list[CountStream] = []
    for value in values:
        properties = _mapping(value.get("properties"))
        thing = _mapping(value.get("Thing"))
        thing_properties = _mapping(thing.get("properties"))
        locations = thing.get("Locations") if isinstance(thing.get("Locations"), list) else []
        point = _first_point(locations) or _coordinate_pair(value.get("observedArea"))
        if point is None:
            raise ValueError(f"count datastream {value.get('@iot.id')} has no point location")
        stream_id = int(value["@iot.id"])
        composition, composition_node = _parse_count_station_composition(properties, stream_id=stream_id)
        declared_node = str(properties.get("knotenName", "")).strip()
        if declared_node and composition_node and declared_node != composition_node:
            raise ValueError(
                f"count datastream {stream_id} node {declared_node!r} conflicts with composition node "
                f"{composition_node!r}"
            )
        node_id = declared_node or composition_node
        if not node_id:
            raise ValueError(f"count datastream {stream_id} has no node identity")
        station_arm = str(properties.get("knotenarm", "")).strip()
        direction_code = str(properties.get("direction", "")).strip()
        if composition and (not station_arm or direction_code not in {"0", "1", "2"}):
            raise ValueError(f"count station datastream {stream_id} has invalid arm or direction metadata")
        asset_id = str(
            (thing_properties.get("assetID") or "")
            if composition
            else properties.get("assetID") or thing_properties.get("assetID") or ""
        ).strip()
        if not asset_id:
            raise ValueError(f"count datastream {stream_id} has no asset identity")
        streams.append(
            CountStream(
                stream_id=stream_id,
                thing_id=_optional_int(thing.get("@iot.id")),
                node_id=node_id,
                asset_id=asset_id,
                direction=str(thing_properties.get("richtung", "")),
                lane_use=str(properties.get("fahrspur", "")),
                longitude=point[0],
                latitude=point[1],
                operation_start=str(thing_properties.get("operationStart", "")),
                layer_name=str(properties.get("layerName", "")),
                direction_code=direction_code,
                station_arm=station_arm,
                composition=composition,
            )
        )
    return streams


def _parse_count_station_composition(
    properties: Mapping[str, Any],
    *,
    stream_id: int,
) -> tuple[tuple[str, ...], str]:
    raw = str(properties.get("zusammensetzung", "")).strip()
    if not raw:
        return (), ""
    members = tuple(part.strip() for part in raw.split(",") if part.strip())
    if len(members) != len(set(members)):
        raise ValueError(f"count station datastream {stream_id} repeats a composition member")
    matches = [re.fullmatch(r"([0-9]+)-(Z\.[0-9]+(?:_[0-9]+)*)", member) for member in members]
    if not members or any(match is None for match in matches):
        raise ValueError(f"count station datastream {stream_id} has an invalid composition")
    nodes = {match.group(1) for match in matches if match is not None}
    if len(nodes) != 1:
        raise ValueError(f"count station datastream {stream_id} spans multiple official nodes")
    return members, next(iter(nodes))


def write_json(path: Path, value: Any) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False, default=_json_default) + "\n"
    path.write_text(text, encoding="utf-8")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _urlopen_bytes(request: Request, timeout_seconds: float) -> bytes:
    with urlopen(request, timeout=timeout_seconds) as response:
        return response.read()


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _optional_int(value: Any) -> int | None:
    return None if value in (None, "") else int(value)


def _coordinate_pair(value: Any) -> tuple[float, float] | None:
    geometry = _mapping(value)
    if geometry.get("type") == "Feature":
        geometry = _mapping(geometry.get("geometry"))
    coordinates = geometry.get("coordinates")
    if geometry.get("type") == "Point" and isinstance(coordinates, list) and len(coordinates) >= 2:
        return float(coordinates[0]), float(coordinates[1])
    return None


def _first_point(locations: Sequence[Any]) -> tuple[float, float] | None:
    for location in locations:
        point = _coordinate_pair(_mapping(location).get("location"))
        if point is not None:
            return point
    return None


def _json_default(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if hasattr(value, "__dict__"):
        return value.__dict__
    raise TypeError(f"cannot serialize {type(value).__name__}")
