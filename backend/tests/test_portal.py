import asyncio
import json
import threading

import bcrypt
import httpx
import pytest
from starlette.testclient import TestClient, WebSocketDenialResponse

from app.config import load_settings
from app.console import ConsoleRegistry, open_telnet
from app.errors import ConfigError, ConsoleRejected, NodeStopped
from app.eve_client import EveClient
from app.labs import parse_labs
from app.main import create_app
from app.topology import (
    ethernet_endpoints,
    links_from_interfaces,
    load_snapshot,
    normalize_nodes,
    parse_telnet_url,
)

LAB_YAML = """
labs:
  - id: bd-qinq
    path: /Example/BD_QinQ.unl
    title: BD_QinQ
    description: QinQ 与 BD 多路汇聚实验
    users: [ren]
    autofill_console_password: true
    console_password: device-secret-should-not-leak
    roles:
      S-1: 接入
      S-2: 接入
      S-3: 接入
      S-4: QinQ
      S-5: BD
      S-6: 出口
"""

SECRET = "eve-secret-should-not-leak"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    cfg = tmp_path / "labs.yaml"
    cfg.write_text(LAB_YAML, encoding="utf-8")
    monkeypatch.setenv("MOCK", "1")
    monkeypatch.setenv("APP_SECRET", "test-secret-not-for-prod")
    monkeypatch.setenv("GUEST_USERS", "ren:ren-pass")
    monkeypatch.setenv("APP_ADMIN_USERS", "portal-admin:admin-pass")
    monkeypatch.setenv("LABS_CONFIG", str(cfg))
    monkeypatch.setenv("EVE_BASE_URL", "https://192.0.2.10")
    monkeypatch.setenv("EVE_USERNAME", "eve-admin")
    monkeypatch.setenv("EVE_PASSWORD", SECRET)
    monkeypatch.setenv("TOPOLOGY_POLL_SECONDS", "4")
    monkeypatch.setenv("COOKIE_SECURE", "0")
    with TestClient(create_app()) as test_client:
        yield test_client


def _login(client: TestClient, username: str, password: str) -> None:
    response = client.post("/api/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text


def test_guest_cannot_list_or_open_console_without_login(client: TestClient):
    assert client.get("/api/labs").status_code == 401
    assert client.get("/api/labs/bd-qinq/topology").status_code == 401
    with pytest.raises(WebSocketDenialResponse) as denied:
        with client.websocket_connect("/api/console/bd-qinq/1"):
            pass
    assert denied.value.status_code == 401


def test_guest_sees_only_authorized_lab_and_admin_sees_both(client: TestClient):
    _login(client, "ren", "ren-pass")
    guest_ids = [lab["id"] for lab in client.get("/api/labs").json()["labs"]]
    assert guest_ids == ["bd-qinq"]
    client.post("/api/logout")
    assert client.get("/api/me").status_code == 401

    _login(client, "portal-admin", "admin-pass")
    admin_ids = {lab["id"] for lab in client.get("/api/labs").json()["labs"]}
    assert admin_ids == {"bd-qinq", "demo-core"}
    assert client.get("/api/labs/demo-core/topology").status_code == 200


def test_guest_cannot_read_unauthorized_lab(client: TestClient):
    _login(client, "ren", "ren-pass")
    assert client.get("/api/labs/demo-core/topology").status_code == 403
    with pytest.raises(WebSocketDenialResponse) as denied:
        with client.websocket_connect("/api/console/demo-core/1"):
            pass
    assert denied.value.status_code == 403


def test_bd_qinq_snapshot_hides_console_address_and_secrets(client: TestClient):
    _login(client, "ren", "ren-pass")
    response = client.get("/api/labs/bd-qinq/topology")
    assert response.status_code == 200
    body = response.text
    assert SECRET not in body
    assert "device-secret-should-not-leak" not in body
    assert "telnet://" not in body
    assert "50001" not in body
    payload = response.json()
    assert len(payload["nodes"]) == 6
    assert len(payload["links"]) == 5
    names = {node["name"]: node for node in payload["nodes"]}
    assert names["S-1"]["role"] == "接入"
    assert names["S-4"]["role"] == "QinQ"
    assert names["S-6"]["role"] == "出口"
    assert names["S-1"]["running"] is True
    assert names["S-6"]["running"] is False
    pairs = {
        frozenset(
            {
                (names_by_id(payload)[link["source"]], link["source_label"]),
                (names_by_id(payload)[link["target"]], link["target_label"]),
            }
        )
        for link in payload["links"]
    }
    assert pairs == {
        frozenset({("S-1", "GE1/0/1"), ("S-4", "GE1/0/1")}),
        frozenset({("S-2", "GE1/0/1"), ("S-4", "GE1/0/2")}),
        frozenset({("S-3", "GE1/0/1"), ("S-4", "GE1/0/3")}),
        frozenset({("S-4", "GE1/0/4"), ("S-5", "GE1/0/4")}),
        frozenset({("S-5", "GE1/0/1"), ("S-6", "GE1/0/1")}),
    }


def names_by_id(payload: dict) -> dict[str, str]:
    return {node["id"]: node["name"] for node in payload["nodes"]}


def test_stopped_node_and_console_round_trip(client: TestClient):
    _login(client, "ren", "ren-pass")
    with client.websocket_connect("/api/console/bd-qinq/6") as ws:
        message = ws.receive_json()
    assert message["message"] == "设备未启动，请联系管理员"

    chunks = []
    with client.websocket_connect("/api/console/bd-qinq/1") as ws:
        for _ in range(4):
            chunks.append(ws.receive_bytes())
            if b"<S-1>" in b"".join(chunks):
                break
    blob = b"".join(chunks)
    assert b"Password:" in blob
    assert b"<S-1>" in blob
    assert b"device-secret-should-not-leak" not in blob
    assert SECRET.encode() not in blob


def test_console_lock_and_release(client: TestClient):
    _login(client, "ren", "ren-pass")
    started = threading.Event()
    release = threading.Event()
    errors: list[BaseException] = []

    def hold() -> None:
        try:
            with client.websocket_connect("/api/console/bd-qinq/1") as ws:
                ws.receive_bytes()
                started.set()
                release.wait(3)
        except BaseException as exc:  # pragma: no cover - failure path
            errors.append(exc)
            started.set()

    thread = threading.Thread(target=hold)
    thread.start()
    assert started.wait(3)
    assert not errors
    with client.websocket_connect("/api/console/bd-qinq/1") as ws:
        message = ws.receive_json()
    assert message["message"] == "S-1 控制台正被 ren 使用"
    release.set()
    thread.join(3)

    with client.websocket_connect("/api/console/bd-qinq/1") as ws:
        assert ws.receive_bytes()


def test_bcrypt_guest_can_login(tmp_path, monkeypatch):
    hashed = bcrypt.hashpw(b"ren-pass", bcrypt.gensalt()).decode()
    cfg = tmp_path / "labs.yaml"
    cfg.write_text(LAB_YAML, encoding="utf-8")
    monkeypatch.setenv("MOCK", "1")
    monkeypatch.setenv("APP_SECRET", "test-secret-not-for-prod")
    monkeypatch.setenv("GUEST_USERS", f"ren:{hashed}")
    monkeypatch.setenv("APP_ADMIN_USERS", "portal-admin:admin-pass")
    monkeypatch.setenv("LABS_CONFIG", str(cfg))
    monkeypatch.setenv("EVE_BASE_URL", "https://192.0.2.10")
    monkeypatch.setenv("EVE_PASSWORD", SECRET)
    with TestClient(create_app()) as client:
        _login(client, "ren", "ren-pass")
        assert client.get("/api/me").json()["username"] == "ren"


def test_share_folder_lists_nested_labs_and_rejects_escape():
    from app.labs import is_share_lab_path, labs_from_share_paths, paths_in_folder_payload

    payload = {
        "code": 200,
        "status": "success",
        "data": {
            "folders": [{"name": ".."}, {"name": "Topic"}],
            "labs": [{"file": "One.unl", "path": "/Shared/One.unl"}],
        },
    }
    lab_paths, subfolders = paths_in_folder_payload(payload)
    assert lab_paths == ["/Shared/One.unl"]
    assert subfolders == ["Topic"]
    labs = labs_from_share_paths(
        ["/Shared/One.unl", "/Shared/Topic/实验二.unl", "/Example/BD_QinQ.unl", "/Shared/../Example/BD_QinQ.unl"],
        "Shared",
        frozenset({"ren"}),
        [],
    )
    assert [lab.path for lab in labs] == ["/Shared/One.unl", "/Shared/Topic/实验二.unl"]
    assert labs[0].users == frozenset({"ren"})
    assert is_share_lab_path("/Shared/../Example/BD_QinQ.unl", "Shared") is False
    assert is_share_lab_path("/Example/BD_QinQ.unl", "Shared") is False
    assert is_share_lab_path("/Example/BD_QinQ.unl", ("Shared", "Example")) is True


def test_invalid_lab_path_is_rejected(tmp_path):
    cfg = tmp_path / "labs.yaml"
    cfg.write_text(
        """
labs:
  - id: bad
    path: /Example/../../BD_QinQ.unl
    title: bad
    users: [ren]
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError):
        parse_labs(cfg)


def test_normalize_nodes_accepts_object_and_empty_list():
    nodes = normalize_nodes(
        {
            "code": 200,
            "status": "success",
            "data": {
                "1": {
                    "name": "S-1",
                    "status": 2,
                    "left": "15",
                    "top": "25",
                    "url": "telnet://192.0.2.10:52527",
                    "template": "huaweis6700",
                }
            },
        }
    )
    assert nodes[0].name == "S-1"
    assert nodes[0].running is True
    assert nodes[0].url.endswith(":52527")
    assert normalize_nodes({"code": 200, "status": "success", "data": []}) == []
    public = nodes[0].public("接入")
    assert "url" not in public
    pictured = normalize_nodes({"code": 200, "data": {"1": {"name": "S-1", "status": 2, "icon": "huaweisw.svg", "left": 1, "top": 2}}})
    assert pictured[0].public("")["icon"] == "/api/icons/huaweisw.svg"
    escaped = normalize_nodes({"code": 200, "data": {"1": {"name": "S-1", "icon": "../huaweisw.svg"}}})
    assert escaped[0].icon == "huaweisw.svg"
    assert normalize_nodes({"code": 200, "data": {"1": {"name": "S-1", "icon": "../../etc/passwd"}}})[0].icon == ""


def test_rdp_arguments_ignore_client_supplied_target():
    from app.rdp import encode_instruction, parse_instructions, rdp_argument_values

    names = ["hostname", "port", "username", "password", "security", "ignore-cert", "width", "height"]
    values = rdp_argument_values(names, "192.0.2.10", 3389, 1024, 768)
    assert values[:4] == ["192.0.2.10", "3389", "", ""]
    assert "10.1.1.8" not in values
    encoded = encode_instruction("size", "1024", "768", "96")
    assert parse_instructions(encoded) == [["size", "1024", "768", "96"]]


def test_node_access_distinguishes_rdp_without_leaking_url():
    rdp = normalize_nodes(
        {"code": 200, "data": {"1": {"name": "Win", "status": 2, "url": "rdp://192.0.2.10:3389", "left": 1, "top": 2}}}
    )
    public = rdp[0].public("")
    assert public["access"] == "rdp"
    assert "3389" not in str(public)
    assert "rdp://" not in str(public)
    telnet = normalize_nodes(
        {"code": 200, "data": {"1": {"name": "S-1", "status": 0, "console": "telnet", "left": 1, "top": 2}}}
    )
    assert telnet[0].access == "telnet"
    vnc = normalize_nodes(
        {"code": 200, "data": {"1": {"name": "Win", "status": 2, "console": "vnc", "url": "vnc://192.0.2.10:5901", "left": 1, "top": 2}}}
    )
    assert vnc[0].public("")["access"] == "vnc"


def test_telnet_url_must_match_eve_host():
    assert parse_telnet_url("telnet://192.0.2.10:52527", "192.0.2.10") == ("192.0.2.10", 52527)
    with pytest.raises(ConsoleRejected):
        parse_telnet_url("telnet://10.1.1.8:23", "192.0.2.10")
    with pytest.raises(NodeStopped):
        parse_telnet_url("telnet://192.0.2.10:0", "192.0.2.10")


def test_interface_pairs_become_links():
    groups = {
        "1": [(1, "GE1/0/1")],
        "4": [(1, "GE1/0/1"), (2, "GE1/0/2")],
        "2": [(2, "GE1/0/1")],
    }
    links = links_from_interfaces(groups)
    pairs = {frozenset({link.source, link.target}) for link in links}
    assert pairs == {frozenset({"1", "4"}), frozenset({"2", "4"})}
    assert ethernet_endpoints(
        {"code": 200, "data": {"ethernet": {"1": {"name": "GE1/0/1", "network_id": 1}, "2": {"name": "GE1/0/2", "network_id": 0}}}}
    ) == [(1, "GE1/0/1")]


@pytest.mark.anyio
async def test_eve_session_is_reused_and_paths_are_not_encoded():
    calls = {"login": 0, "nodes": 0}
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path == "/api/auth/login":
            calls["login"] += 1
            return httpx.Response(200, json={"status": "success", "message": "User logged in (90013)."})
        if request.url.path == "/api/folders/Example":
            return httpx.Response(
                200,
                json={"code": 200, "status": "success", "data": {"labs": [{"file": "BD_QinQ.unl", "path": "/Example/BD_QinQ.unl"}]}},
            )
        if request.url.path == "/api/labs/Example/BD_QinQ.unl/nodes":
            calls["nodes"] += 1
            port = 52527 if calls["nodes"] == 1 else 60001
            if calls["nodes"] == 1:
                return httpx.Response(401, json={"status": "error"})
            return httpx.Response(
                200,
                json={
                    "code": 200,
                    "status": "success",
                    "data": {
                        "1": {"name": "S-1", "status": 2, "left": 10, "top": 20, "url": f"telnet://192.0.2.10:{port}", "template": "huaweis6700"},
                        "4": {"name": "S-4", "status": 0, "left": 40, "top": 20, "url": "telnet://192.0.2.10:0", "template": "huaweis6700"},
                    },
                },
            )
        if request.url.path == "/api/labs/Example/BD_QinQ.unl/topology":
            return httpx.Response(200, json={"code": 200, "status": "success", "data": {}})
        if request.url.path == "/api/labs/Example/BD_QinQ.unl/networks":
            return httpx.Response(200, json={"code": 200, "status": "success", "data": {}})
        if request.url.path.endswith("/interfaces"):
            node_id = request.url.path.split("/")[-2]
            if node_id == "1":
                payload = {"ethernet": {"1": {"name": "GE1/0/1", "network_id": 1}}}
            else:
                payload = {"ethernet": {"1": {"name": "GE1/0/1", "network_id": 1}}}
            return httpx.Response(200, json={"code": 200, "data": payload})
        return httpx.Response(404, json={"status": "error"})

    from types import SimpleNamespace

    eve = EveClient(
        SimpleNamespace(
            eve_username="eve-admin",
            eve_password=SECRET,
            eve_base_url="https://192.0.2.10",
        ),
        transport=httpx.MockTransport(handler),
    )
    from app.models import Lab

    lab = Lab(
        id="bd-qinq",
        path="/Example/BD_QinQ.unl",
        title="BD_QinQ",
        description="",
        users=frozenset({"ren"}),
        roles={"S-1": "接入"},
        autofill_console_password=False,
        console_password="",
    )
    snapshot = await load_snapshot(eve, lab)
    assert calls["login"] == 2
    assert "%2F" not in "".join(seen)
    assert "/api/folders/Example/" not in seen
    assert snapshot["nodes"][0]["role"] == "接入"
    assert "url" not in snapshot["nodes"][0]
    assert SECRET not in json.dumps(snapshot)
    await eve.aclose()


@pytest.mark.anyio
async def test_telnet_iac_is_not_forwarded():
    received = bytearray()

    async def handle(reader, writer):
        writer.write(bytes([255, 251, 1, 255, 251, 3, 255, 253, 0, 255, 253, 31]))
        await writer.drain()

        async def drain() -> None:
            try:
                while await reader.read(1024):
                    pass
            except Exception:
                return

        task = asyncio.create_task(drain())
        await asyncio.sleep(0.2)
        writer.write(b"Pass" + bytes([255, 241]) + b"word: ")
        await writer.drain()
        await asyncio.sleep(0.5)
        task.cancel()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        reader, writer = await open_telnet("127.0.0.1", port)
        while b"Password:" not in received:
            chunk = await asyncio.wait_for(reader.read(64), timeout=3)
            if not chunk:
                break
            if isinstance(chunk, str):
                chunk = chunk.encode("latin-1")
            received.extend(chunk)
        writer.close()
    finally:
        server.close()
        await server.wait_closed()
    assert b"Password:" in received
    assert b"\xff\xf1" not in received
    assert b"\xff\xfb\x01" not in received


@pytest.mark.anyio
async def test_registry_rejects_second_holder_only_for_same_lab_node():
    registry = ConsoleRegistry()
    ok, _owner = await registry.acquire("/Example/BD_QinQ.unl:4", "ren", "a")
    assert ok
    ok, owner = await registry.acquire("/Example/BD_QinQ.unl:4", "li", "b")
    assert not ok and owner == "ren"
    await registry.release("/Example/BD_QinQ.unl:4", "b")
    ok, owner = await registry.acquire("/Example/BD_QinQ.unl:4", "li", "c")
    assert not ok and owner == "ren"
    ok, _owner = await registry.acquire("/Example/Other.unl:4", "li", "d")
    assert ok
    await registry.release("/Example/BD_QinQ.unl:4", "a")
    ok, _owner = await registry.acquire("/Example/BD_QinQ.unl:4", "li", "e")
    assert ok


def test_settings_repr_hides_secrets(tmp_path, monkeypatch):
    cfg = tmp_path / "labs.yaml"
    cfg.write_text(LAB_YAML, encoding="utf-8")
    monkeypatch.setenv("MOCK", "1")
    monkeypatch.setenv("APP_SECRET", "test-secret-not-for-prod")
    monkeypatch.setenv("GUEST_USERS", "ren:ren-pass")
    monkeypatch.setenv("APP_ADMIN_USERS", "portal-admin:admin-pass")
    monkeypatch.setenv("LABS_CONFIG", str(cfg))
    monkeypatch.setenv("EVE_PASSWORD", SECRET)
    text = repr(load_settings())
    assert SECRET not in text
    assert "ren-pass" not in text
