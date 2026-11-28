"""把浏览器里的远程桌面接到 guacd，再由 guacd 连接当前节点的 RDP。

访客不能指定主机或端口。连接参数只来自这次实验平台返回的 rdp:// 地址。
账号密码不写进配置，也不写入日志，由使用者在 Windows 登录界面输入。
"""

from __future__ import annotations

import asyncio
import logging

logger = logging.getLogger(__name__)

_RDP_VALUES = {
    "security": "any",
    "ignore-cert": "true",
    "resize-method": "display-update",
    "enable-wallpaper": "false",
    "disable-audio": "true",
    "enable-font-smoothing": "true",
}


def encode_instruction(*parts: str) -> str:
    return ",".join(f"{len(part)}.{part}" for part in parts) + ";"


def parse_instructions(payload: str) -> list[list[str]]:
    instructions: list[list[str]] = []
    index = 0
    length = len(payload)
    while index < length:
        elements: list[str] = []
        while index < length:
            dot = payload.find(".", index)
            if dot < 0:
                raise ValueError("bad instruction")
            size = int(payload[index:dot])
            start = dot + 1
            element = payload[start : start + size]
            if len(element) != size:
                raise ValueError("truncated instruction")
            elements.append(element)
            index = start + size
            if index >= length:
                raise ValueError("truncated instruction")
            marker = payload[index]
            index += 1
            if marker == ";":
                break
            if marker != ",":
                raise ValueError("bad instruction")
        if elements:
            instructions.append(elements)
    return instructions


def rdp_argument_values(names: list[str], host: str, port: int, width: int, height: int) -> list[str]:
    values = {
        "hostname": host,
        "port": str(port),
        "width": str(width),
        "height": str(height),
        "dpi": "96",
        "username": "",
        "password": "",
        "domain": "",
        **_RDP_VALUES,
    }
    return [values.get(name, "") for name in names]


def desktop_argument_values(protocol: str, names: list[str], host: str, port: int, width: int, height: int) -> list[str]:
    if protocol == "vnc":
        values = {
            "hostname": host,
            "port": str(port),
            "password": "",
            "autoretry": "3",
            "color-depth": "24",
            "swap-red-blue": "false",
            "cursor": "remote",
            "read-only": "false",
        }
        return [values.get(name, "") for name in names]
    return rdp_argument_values(names, host, port, width, height)


async def _read_instruction(reader: asyncio.StreamReader) -> list[str]:
    elements: list[str] = []
    while True:
        length_digits = bytearray()
        while True:
            char = await reader.readexactly(1)
            if char == b".":
                break
            if not char.isdigit():
                raise ValueError("bad instruction")
            length_digits.extend(char)
        size = int(length_digits)
        data = await reader.readexactly(size)
        elements.append(data.decode("utf-8"))
        marker = await reader.readexactly(1)
        if marker == b";":
            return elements
        if marker != b",":
            raise ValueError("bad instruction")


async def _handshake_guacd(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    host: str,
    port: int,
    protocol: str,
) -> None:
    writer.write(encode_instruction("select", protocol).encode())
    await writer.drain()
    selected = await _read_instruction(reader)
    if not selected or selected[0] != "args":
        raise ConnectionError("guacd handshake failed")
    width, height = 1280, 720
    values = desktop_argument_values(protocol, selected[1:], host, port, width, height)
    for instruction in (
        ("size", str(width), str(height), "96"),
        ("image", "image/png", "image/jpeg"),
        ("timezone", "Asia/Shanghai"),
        ("connect", *values),
    ):
        writer.write(encode_instruction(*instruction).encode())
    await writer.drain()


async def bridge_rdp(websocket, host: str, port: int, guacd_host: str, guacd_port: int, protocol: str = "rdp") -> None:
    """浏览器只看到远程桌面画面。连接目标由服务端写给 guacd。"""
    try:
        reader, writer = await asyncio.open_connection(guacd_host, guacd_port)
    except OSError:
        await websocket.send_text(encode_instruction("error", "远程桌面通道未就绪", "519"))
        await websocket.close()
        return
    try:
        try:
            await _handshake_guacd(reader, writer, host, port, protocol)
        except (ConnectionError, ValueError, asyncio.IncompleteReadError):
            await websocket.send_text(encode_instruction("error", "远程桌面通道未就绪", "519"))
            await websocket.close()
            return

        async def pump_browser() -> None:
            while True:
                message = await websocket.receive()
                if message["type"] == "websocket.disconnect":
                    return
                text = message.get("text") or ""
                if not text:
                    continue
                writer.write(text.encode())
                await writer.drain()

        async def pump_guacd() -> None:
            while True:
                instruction = await _read_instruction(reader)
                await websocket.send_text(encode_instruction(*instruction))

        tasks = {asyncio.create_task(pump_browser()), asyncio.create_task(pump_guacd())}
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            logger.info("rdp tunnel closed")
