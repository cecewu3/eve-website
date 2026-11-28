"""实验与拓扑的数据结构。公开字典里不包含控制台地址和密码。"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Lab:
    id: str
    path: str
    title: str
    description: str
    users: frozenset[str]
    roles: dict[str, str]
    autofill_console_password: bool
    console_password: str

    def __repr__(self) -> str:
        return f"Lab(id={self.id!r}, path={self.path!r}, title={self.title!r})"

    @property
    def folder(self) -> str:
        return self.path.strip("/").rsplit("/", 1)[0]

    @property
    def filename(self) -> str:
        return self.path.rstrip("/").split("/")[-1]

    def allows(self, username: str, *, is_admin: bool) -> bool:
        return is_admin or username in self.users

    def public_meta(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "description": self.description,
            "path": self.path,
            "folder": self.folder,
        }


@dataclass
class Node:
    id: str
    name: str
    left: float
    top: float
    running: bool
    template: str
    url: str
    icon: str = ""
    access: str = ""

    def public(self, role: str) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "role": role,
            "template": self.template,
            "left": self.left,
            "top": self.top,
            "running": self.running,
            "icon": f"/api/icons/{self.icon}" if self.icon else "",
            "access": self.access if self.access in {"telnet", "rdp", "vnc"} else "",
        }


@dataclass
class Link:
    source: str
    target: str
    source_label: str
    target_label: str

    def public(self) -> dict:
        return {
            "source": self.source,
            "target": self.target,
            "source_label": self.source_label,
            "target_label": self.target_label,
        }
