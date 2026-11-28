"""不连接真实 EVE-NG 的演示数据与假终端。"""

from __future__ import annotations

import asyncio

from app.models import Lab, Link, Node

_BD_LINKS = [
    ("S-1", "GE1/0/1", "S-4", "GE1/0/1"),
    ("S-2", "GE1/0/1", "S-4", "GE1/0/2"),
    ("S-3", "GE1/0/1", "S-4", "GE1/0/3"),
    ("S-4", "GE1/0/4", "S-5", "GE1/0/4"),
    ("S-5", "GE1/0/1", "S-6", "GE1/0/1"),
]


def _node(node_id: str, name: str, left: float, top: float, running: bool, template: str = "") -> Node:
    url = f"telnet://192.0.2.10:{50000 + int(node_id)}" if running else ""
    return Node(
        id=node_id,
        name=name,
        left=left,
        top=top,
        running=running,
        template=template,
        url=url,
    )


def _bd_nodes() -> list[Node]:
    template = "huaweis6700"
    specs = [
        ("1", "S-1", 90, 70, True),
        ("2", "S-2", 90, 210, True),
        ("3", "S-3", 90, 350, True),
        ("4", "S-4", 360, 210, True),
        ("5", "S-5", 620, 210, True),
        ("6", "S-6", 860, 210, False),
    ]
    return [_node(node_id, name, left, top, running, template) for node_id, name, left, top, running in specs]


def _demo_nodes() -> list[Node]:
    specs = [
        ("1", "R-1", 120, 160, True, "iosv"),
        ("2", "R-2", 420, 160, True, "iosv"),
        ("3", "R-3", 720, 160, False, "iosv"),
    ]
    return [_node(*spec) for spec in specs]


def _links_for(nodes: list[Node], pairs: list[tuple[str, str, str, str]]) -> list[Link]:
    by_name = {node.name: node.id for node in nodes}
    return [
        Link(
            source=by_name[left_name],
            target=by_name[right_name],
            source_label=left_label,
            target_label=right_label,
        )
        for left_name, left_label, right_name, right_label in pairs
    ]


def nodes_for(lab: Lab) -> list[Node]:
    if lab.path == "/Example/BD_QinQ.unl" or lab.id == "bd-qinq":
        return _bd_nodes()
    if lab.path == "/Example/DemoCore.unl" or lab.id == "demo-core":
        return _demo_nodes()
    return [_node("1", lab.title or "节点", 160, 140, False)]


def links_for(lab: Lab, nodes: list[Node]) -> list[Link]:
    if lab.path == "/Example/BD_QinQ.unl" or lab.id == "bd-qinq":
        return _links_for(nodes, _BD_LINKS)
    if lab.path == "/Example/DemoCore.unl" or lab.id == "demo-core":
        return _links_for(
            nodes,
            [
                ("R-1", "Gi0/0", "R-2", "Gi0/0"),
                ("R-2", "Gi0/1", "R-3", "Gi0/0"),
            ],
        )
    return []


class MockConsole:
    """华为设备的简化行为：先给窗口标题，回车后出现 Password:，不回显密码。"""

    def __init__(self, name: str) -> None:
        self.name = name
        self._queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._mode = "banner"
        self._line = bytearray()
        self._closed = False
        self._saw_cr = False
        self._queue.put_nowait(f"\x1b]0;{name}\x07".encode("ascii"))

    async def read(self, _n: int = 1024) -> bytes:
        item = await self._queue.get()
        if item is None:
            return b""
        return item

    def write(self, data: bytes) -> None:
        if self._closed:
            return
        for byte in data:
            char = bytes([byte])
            if char == b"\r":
                self._submit(bytes(self._line))
                self._line.clear()
                self._saw_cr = True
            elif char == b"\n":
                if not self._saw_cr:
                    self._submit(bytes(self._line))
                    self._line.clear()
                self._saw_cr = False
            else:
                self._saw_cr = False
                if char in {b"\x7f", b"\b"}:
                    if self._line:
                        self._line.pop()
                        if self._mode == "shell":
                            self._queue.put_nowait(b"\b \b")
                elif byte >= 32 or char == b"\t":
                    self._line.append(byte)
                    if self._mode == "shell":
                        self._queue.put_nowait(char)

    def _submit(self, line: bytes) -> None:
        if self._mode == "banner":
            self._mode = "password"
            self._queue.put_nowait(b"\r\nPassword: ")
            return
        if self._mode == "password":
            self._mode = "shell"
            self._queue.put_nowait(f"\r\n<{self.name}>\r\n".encode("ascii"))
            return
        self._queue.put_nowait(b"\r\n<" + self.name.encode("ascii") + b"> ")

    async def drain(self) -> None:
        return None

    def resize(self, cols: int, rows: int) -> None:
        return None

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._queue.put_nowait(None)
