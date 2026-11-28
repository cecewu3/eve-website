"""把 EVE-NG 的节点、拓扑和接口整理成页面用的快照。"""

from __future__ import annotations

import asyncio
import re
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from app.eve_client import EveClient, EveError, EveNotFound
from app.errors import ConsoleRejected, LabUnavailable, NodeMissing, NodeStopped
from app.mock import links_for as mock_links_for
from app.mock import nodes_for as mock_nodes_for
from app.models import Lab, Link, Node

_LINK_SOURCE_KEYS = ("source", "source_node", "src")
_LINK_TARGET_KEYS = ("destination", "destination_node", "dest", "target")


def unwrap(payload: Any) -> Any:
    if isinstance(payload, dict) and "data" in payload and any(key in payload for key in ("code", "status", "message")):
        return payload["data"]
    return payload


def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _running(status: Any) -> bool:
    try:
        return int(status) == 2
    except (TypeError, ValueError):
        return False


def _template_of(raw: dict) -> str:
    template = str(raw.get("template") or "").strip()
    if template:
        return template
    image = str(raw.get("image") or "").strip().replace("\\", "/")
    if not image:
        return ""
    return image.rstrip("/").split("/")[-1]


_ICON_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,80}\.(?:svg|png)$", re.IGNORECASE)


def safe_icon_name(value: str) -> str:
    name = str(value or "").replace("\\", "/").rstrip("/").split("/")[-1].strip()
    if _ICON_RE.fullmatch(name) is None or ".." in name:
        return ""
    return name


def normalize_nodes(payload: Any) -> list[Node]:
    data = unwrap(payload)
    items: list[tuple[str, dict]] = []
    if isinstance(data, list):
        for index, raw in enumerate(data):
            if isinstance(raw, dict):
                items.append((str(raw.get("id", index)), raw))
    elif isinstance(data, dict):
        for key, raw in data.items():
            if isinstance(raw, dict) and any(field in raw for field in ("name", "status", "template", "url", "left")):
                items.append((str(raw.get("id", key)), raw))

    nodes: list[Node] = []
    for index, (node_id, raw) in enumerate(items):
        left = _as_float(raw.get("left"))
        top = _as_float(raw.get("top"))
        if left is None:
            left = 100 + (index % 4) * 200
        if top is None:
            top = 100 + (index // 4) * 160
        url = raw.get("url") or ""
        nodes.append(
            Node(
                id=str(node_id),
                name=str(raw.get("name") or node_id),
                left=left,
                top=top,
                running=_running(raw.get("status")),
                template=_template_of(raw),
                url=str(url),
                icon=safe_icon_name(str(raw.get("icon") or "")),
                access=node_access(raw),
            )
        )
    return nodes


def _first(item: dict, keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in item and item[key] not in (None, ""):
            return item[key]
    return None


def _collect_link_dicts(payload: Any, found: list[dict]) -> None:
    if isinstance(payload, dict):
        source = _first(payload, _LINK_SOURCE_KEYS)
        target = _first(payload, _LINK_TARGET_KEYS)
        if source is not None and target is not None:
            found.append(payload)
            return
        for value in payload.values():
            _collect_link_dicts(value, found)
    elif isinstance(payload, list):
        for value in payload:
            _collect_link_dicts(value, found)


def _resolve_node_ref(value: Any, nodes: list[Node]) -> str | None:
    text = str(value).strip()
    by_id = {node.id: node.id for node in nodes}
    by_name = {node.name: node.id for node in nodes}
    if text in by_id:
        return by_id[text]
    if text in by_name:
        return by_name[text]
    return None


def links_from_topology(payload: Any, nodes: list[Node]) -> list[Link]:
    found: list[dict] = []
    _collect_link_dicts(unwrap(payload), found)
    links: list[Link] = []
    seen: set[tuple[str, str, str, str]] = set()
    for item in found:
        source = _resolve_node_ref(_first(item, _LINK_SOURCE_KEYS), nodes)
        target = _resolve_node_ref(_first(item, _LINK_TARGET_KEYS), nodes)
        if not source or not target or source == target:
            continue
        source_label = str(item.get("source_label") or item.get("source_interface") or "")
        target_label = str(item.get("destination_label") or item.get("target_label") or item.get("dest_label") or "")
        key = (source, target, source_label, target_label)
        if key in seen:
            continue
        seen.add(key)
        links.append(Link(source=source, target=target, source_label=source_label, target_label=target_label))
    return links


def ethernet_endpoints(payload: Any) -> list[tuple[int, str]]:
    data = unwrap(payload)
    ethernet = data.get("ethernet") if isinstance(data, dict) else None
    if ethernet is None:
        ethernet = data
    endpoints: list[tuple[int, str]] = []
    items: list[Any]
    if isinstance(ethernet, dict):
        items = list(ethernet.values())
    elif isinstance(ethernet, list):
        items = list(ethernet)
    else:
        return endpoints
    for raw in items:
        if not isinstance(raw, dict):
            continue
        net = raw.get("network_id", raw.get("network"))
        try:
            net_id = int(net)
        except (TypeError, ValueError):
            continue
        if net_id <= 0:
            continue
        endpoints.append((net_id, str(raw.get("name") or raw.get("label") or "")))
    return endpoints


def links_from_interfaces(groups: dict[str, list[tuple[int, str]]]) -> list[Link]:
    by_net: dict[int, list[tuple[str, str]]] = defaultdict(list)
    for node_id, endpoints in groups.items():
        for net_id, label in endpoints:
            by_net[net_id].append((node_id, label))
    links: list[Link] = []
    for members in by_net.values():
        ordered = sorted(members, key=lambda item: item[0])
        if len(ordered) < 2:
            continue
        hub_id, hub_label = ordered[0]
        for node_id, label in ordered[1:]:
            links.append(Link(source=hub_id, target=node_id, source_label=hub_label, target_label=label))
    return links


def filename_in_tree(payload: Any, filename: str) -> bool:
    if isinstance(payload, str):
        base = payload.rstrip("/").split("/")[-1]
        return payload == filename or base == filename
    if isinstance(payload, dict):
        return any(filename_in_tree(value, filename) for value in payload.values())
    if isinstance(payload, list):
        return any(filename_in_tree(value, filename) for value in payload)
    return False


def snapshot_dict(lab: Lab, nodes: list[Node], links: list[Link]) -> dict:
    return {
        "id": lab.id,
        "title": lab.title,
        "description": lab.description,
        "path": lab.path,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "nodes": [node.public(lab.roles.get(node.name, "")) for node in nodes],
        "links": [link.public() for link in links],
    }


def mock_snapshot(lab: Lab) -> dict:
    nodes = mock_nodes_for(lab)
    return snapshot_dict(lab, nodes, mock_links_for(lab, nodes))


async def lab_exists(eve: EveClient, lab: Lab) -> bool:
    try:
        payload = await eve.get_json(f"/api/folders/{lab.folder}")
    except EveNotFound:
        return False
    return filename_in_tree(payload, lab.filename)


async def fetch_nodes(eve: EveClient, lab: Lab) -> list[Node]:
    try:
        payload = await eve.get_json(f"/api/labs{lab.path}/nodes")
    except EveNotFound as exc:
        raise LabUnavailable() from exc
    return normalize_nodes(payload)


async def load_snapshot(eve: EveClient, lab: Lab) -> dict:
    if not await lab_exists(eve, lab):
        raise LabUnavailable()
    nodes_payload, topology_payload, networks_payload = await asyncio.gather(
        eve.get_json(f"/api/labs{lab.path}/nodes"),
        eve.get_json(f"/api/labs{lab.path}/topology"),
        eve.get_json(f"/api/labs{lab.path}/networks"),
        return_exceptions=True,
    )
    if isinstance(nodes_payload, EveNotFound):
        raise LabUnavailable() from nodes_payload
    if isinstance(nodes_payload, Exception):
        raise nodes_payload
    nodes = normalize_nodes(nodes_payload)
    links: list[Link] = []
    if not isinstance(topology_payload, Exception):
        links = links_from_topology(topology_payload, nodes)
    if not links and not isinstance(networks_payload, Exception):
        links = links_from_topology(networks_payload, nodes)
    if not links:
        interface_groups = await _fetch_interfaces(eve, lab, nodes)
        links = links_from_interfaces(interface_groups)
    return snapshot_dict(lab, nodes, links)


async def _fetch_interfaces(eve: EveClient, lab: Lab, nodes: list[Node]) -> dict[str, list[tuple[int, str]]]:
    async def one(node: Node) -> tuple[str, list[tuple[int, str]]]:
        try:
            payload = await eve.get_json(f"/api/labs{lab.path}/nodes/{node.id}/interfaces")
        except EveError:
            return node.id, []
        return node.id, ethernet_endpoints(payload)

    pairs = await asyncio.gather(*(one(node) for node in nodes))
    return {node_id: endpoints for node_id, endpoints in pairs}


def node_access(raw: dict) -> str:
    from urllib.parse import urlparse

    parsed = urlparse(str(raw.get("url") or "").strip())
    if parsed.scheme in {"telnet", "rdp", "vnc"} and (parsed.port or 0) > 0:
        return parsed.scheme
    console = str(raw.get("console") or "").strip().lower()
    if console in {"telnet", "rdp", "vnc"}:
        return console
    return ""


def console_from_nodes(nodes: list[Node], node_id: str, allowed_host: str, scheme: str = "telnet") -> tuple[str, str, int]:
    node = next((item for item in nodes if item.id == node_id), None)
    if node is None:
        raise NodeMissing()
    if not node.running:
        raise NodeStopped(node.name)
    try:
        host, port = parse_console_url(node.url, allowed_host, scheme)
    except NodeStopped:
        raise NodeStopped(node.name) from None
    return node.name, host, port


def parse_telnet_url(url: str, allowed_host: str) -> tuple[str, int]:
    return parse_console_url(url, allowed_host, "telnet")


def parse_console_url(url: str, allowed_host: str, scheme: str) -> tuple[str, int]:
    from urllib.parse import urlparse

    parsed = urlparse((url or "").strip())
    if parsed.scheme != scheme or not parsed.hostname or parsed.username or parsed.password:
        raise ConsoleRejected()
    if parsed.hostname.lower() != allowed_host.lower():
        raise ConsoleRejected()
    port = parsed.port
    if port is None or port <= 0 or port > 65535:
        raise NodeStopped("")
    return parsed.hostname, port
