"""把网页终端桥接到当前节点的 telnet。

访客不能指定主机或端口。地址只来自这次实验平台返回的节点 url，
并且主机必须等于 EVE_BASE_URL 的主机。同一实验的同一节点同时只保留一个会话。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from telnetlib3 import TelnetClient, open_connection
from telnetlib3.telopt import NAWS

from app.errors import ConsoleRejected, LabUnavailable, NodeMissing, NodeStopped
from app.eve_client import EveClient, EveError
from app.mock import MockConsole
from app.mock import nodes_for as mock_nodes_for
from app.models import Lab
from app.topology import console_from_nodes, fetch_nodes, lab_exists

logger = logging.getLogger(__name__)


@dataclass
class _Hold:
    username: str
    token: str


class ConsoleRegistry:
    def __init__(self) -> None:
        self._guard = asyncio.Lock()
        self._held: dict[str, _Hold] = {}

    async def acquire(self, key: str, username: str, token: str) -> tuple[bool, str | None]:
        async with self._guard:
            current = self._held.get(key)
            if current is not None:
                return False, current.username
            self._held[key] = _Hold(username=username, token=token)
            return True, None

    async def release(self, key: str, token: str) -> None:
        async with self._guard:
            current = self._held.get(key)
            if current is not None and current.token == token:
                del self._held[key]


def resize_telnet(writer, cols: int, rows: int) -> None:
    cols = max(1, min(int(cols), 500))
    rows = max(1, min(int(rows), 200))
    transport = writer.transport
    protocol = transport.get_protocol() if transport is not None else None
    extra = getattr(protocol, "_extra", None)
    if isinstance(extra, dict):
        extra["cols"] = cols
        extra["rows"] = rows
    if writer.local_option.enabled(NAWS):
        writer._send_naws()


async def open_telnet(host: str, port: int):
    reader, writer = await open_connection(
        host,
        port,
        client_factory=TelnetClient,
        encoding=False,
        term="xterm",
        cols=80,
        rows=24,
        connect_minwait=0.05,
        connect_maxwait=1.2,
        connect_timeout=8,
        compression=False,
        force_binary=True,
    )
    return reader, writer


class _TelnetStream:
    def __init__(self, reader, writer) -> None:
        self._reader = reader
        self._writer = writer
        self._closed = False

    async def read(self, n: int = 1024) -> bytes:
        data = await self._reader.read(n)
        if not data:
            return b""
        if isinstance(data, str):
            return data.encode("latin-1", errors="replace")
        return bytes(data)

    def write(self, data: bytes) -> None:
        self._writer.write(data)

    async def drain(self) -> None:
        await self._writer.drain()

    def resize(self, cols: int, rows: int) -> None:
        try:
            resize_telnet(self._writer, cols, rows)
        except Exception:
            logger.info("console resize skipped")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._writer.close()


async def _live_nodes(lab: Lab, *, mock: bool, eve: EveClient | None):
    if mock:
        return mock_nodes_for(lab)
    if eve is None:
        raise EveError("eve client missing")
    if not await lab_exists(eve, lab):
        raise LabUnavailable()
    return await fetch_nodes(eve, lab)


async def inspect_node(lab: Lab, node_id: str, *, mock: bool, eve: EveClient | None, allowed_host: str) -> str:
    nodes = await _live_nodes(lab, mock=mock, eve=eve)
    if mock:
        node = next((item for item in nodes if item.id == node_id), None)
        if node is None:
            raise NodeMissing()
        if not node.running:
            raise NodeStopped(node.name)
        return node.name
    try:
        name, _host, _port = console_from_nodes(nodes, node_id, allowed_host)
    except ConsoleRejected:
        logger.info("rejected console target lab=%s node=%s", lab.id, node_id)
        raise
    return name


async def resolve_rdp_target(lab: Lab, node_id: str, *, mock: bool, eve: EveClient | None, allowed_host: str):
    """返回节点名、桌面协议、主机和端口。协议只接受当前节点 url 里的 rdp 或 vnc。"""
    if mock:
        raise ConsoleRejected()
    nodes = await _live_nodes(lab, mock=False, eve=eve)
    node = next((item for item in nodes if item.id == node_id), None)
    scheme = node.access if node is not None else ""
    if scheme not in {"rdp", "vnc"}:
        logger.info("rejected desktop target lab=%s node=%s", lab.id, node_id)
        raise ConsoleRejected()
    try:
        name, host, port = console_from_nodes(nodes, node_id, allowed_host, scheme=scheme)
    except ConsoleRejected:
        logger.info("rejected desktop target lab=%s node=%s", lab.id, node_id)
        raise
    return name, scheme, host, port


async def connect_node(lab: Lab, node_id: str, *, mock: bool, eve: EveClient | None, allowed_host: str):
    """再次读取节点状态后再连接，避免沿用过期端口。"""
    nodes = await _live_nodes(lab, mock=mock, eve=eve)
    if mock:
        node = next((item for item in nodes if item.id == node_id), None)
        if node is None:
            raise NodeMissing()
        if not node.running:
            raise NodeStopped(node.name)
        return MockConsole(node.name)
    try:
        _name, host, port = console_from_nodes(nodes, node_id, allowed_host)
    except ConsoleRejected:
        logger.info("rejected console target lab=%s node=%s", lab.id, node_id)
        raise
    reader, writer = await open_telnet(host, port)
    return _TelnetStream(reader, writer)


async def bridge_console(websocket, stream, *, autofill: str) -> None:
    """双向转发。不记录任何方向的字节，避免把设备密码写进日志。"""
    stream.write(b"\r")
    await stream.drain()
    sent_password = False
    window = b""

    async def pump_device() -> None:
        nonlocal sent_password, window
        while True:
            data = await stream.read(1024)
            if not data:
                return
            if autofill and not sent_password:
                window = (window + data)[-80:]
                if b"Password:" in window:
                    stream.write(autofill.encode("utf-8") + b"\r")
                    await stream.drain()
                    sent_password = True
                    window = b""
            await websocket.send_bytes(data)

    async def pump_browser() -> None:
        while True:
            message = await websocket.receive()
            kind = message["type"]
            if kind == "websocket.disconnect":
                return
            if kind != "websocket.receive":
                continue
            text = message.get("text")
            if text:
                import json

                try:
                    payload = json.loads(text)
                except json.JSONDecodeError:
                    continue
                if isinstance(payload, dict) and payload.get("type") == "resize":
                    try:
                        stream.resize(int(payload.get("cols") or 80), int(payload.get("rows") or 24))
                    except (TypeError, ValueError):
                        pass
                continue
            data = message.get("bytes")
            if data:
                stream.write(data)
                await stream.drain()

    tasks = {asyncio.create_task(pump_device()), asyncio.create_task(pump_browser())}
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        try:
            results = await asyncio.gather(*tasks, return_exceptions=True)
        except asyncio.CancelledError:
            # 连接结束时的取消只负责收尾，不再向外冒泡。
            results = []
        for result in results:
            if isinstance(result, Exception):
                logger.info("console pump ended error=%s", type(result).__name__)
        stream.close()
