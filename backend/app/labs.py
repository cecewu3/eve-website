"""已发布实验的授权清单。客户端只能传实验 id，路径只来自配置或共享目录。"""

from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path

import yaml

from app.config import Settings
from app.errors import ConfigError, LabForbidden, LabNotFound
from app.models import Lab

PATH_RE = re.compile(r"^/[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+\.unl$")
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def validate_lab_path(path: str) -> str:
    if not isinstance(path, str):
        raise ConfigError("实验 path 无效")
    if path != path.strip() or "\\" in path or ".." in path or "//" in path or "%" in path:
        raise ConfigError("实验 path 无效")
    if PATH_RE.fullmatch(path) is None:
        raise ConfigError("实验 path 无效")
    return path


def _demo_lab() -> Lab:
    return Lab(
        id="demo-core",
        path="/Example/DemoCore.unl",
        title="核心演示",
        description="仅网页管理员可见，用来核对实验授权。",
        users=frozenset(),
        roles={"R-1": "核心", "R-2": "汇聚", "R-3": "接入"},
        autofill_console_password=False,
        console_password="",
    )


def parse_labs(path: Path, *, allow_empty: bool = False) -> list[Lab]:
    if not path.is_file():
        if allow_empty:
            return []
        raise ConfigError("找不到实验配置文件")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError("labs.yaml 无法解析") from exc
    items = raw.get("labs") if isinstance(raw, dict) else None
    if items is None and allow_empty:
        items = []
    if not isinstance(items, list) or (not items and not allow_empty):
        raise ConfigError("labs.yaml 至少要有一条实验")

    labs: list[Lab] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            raise ConfigError("labs.yaml 格式不正确")
        lab_id = str(item.get("id") or "").strip()
        if ID_RE.fullmatch(lab_id) is None:
            raise ConfigError("实验 id 无效")
        if lab_id in seen:
            raise ConfigError("实验 id 重复")
        seen.add(lab_id)
        users_raw = item.get("users") or []
        if not isinstance(users_raw, list) or not all(isinstance(name, str) and name.strip() for name in users_raw):
            raise ConfigError("实验 users 格式不正确")
        roles_raw = item.get("roles") or {}
        if not isinstance(roles_raw, dict):
            raise ConfigError("实验 roles 格式不正确")
        roles = {str(key): str(value) for key, value in roles_raw.items()}
        password = item.get("console_password") or ""
        if not isinstance(password, str):
            raise ConfigError("实验 console_password 格式不正确")
        try:
            lab_path = validate_lab_path(str(item.get("path") or ""))
        except ConfigError:
            raise ConfigError(f"实验 {lab_id} 的 path 无效") from None
        autofill = bool(item.get("autofill_console_password", False))
        labs.append(
            Lab(
                id=lab_id,
                path=lab_path,
                title=str(item.get("title") or lab_id).strip() or lab_id,
                description=str(item.get("description") or "").strip(),
                users=frozenset(name.strip() for name in users_raw),
                roles=roles,
                autofill_console_password=autofill and bool(password),
                console_password=password,
            )
        )
    return labs


def load_labs(settings: Settings) -> list[Lab]:
    labs = parse_labs(settings.labs_config, allow_empty=bool(settings.share_folder))
    if settings.mock and not any(lab.id == "demo-core" for lab in labs):
        labs.append(_demo_lab())
    return labs


def lab_id_from_path(path: str) -> str:
    stem = path[1:-4] if path.endswith(".unl") else path.strip("/")
    slug = re.sub(r"[^A-Za-z0-9]+", "-", stem).strip("-").lower() or "lab"
    if len(slug) > 60:
        digest = hashlib.sha1(path.encode("utf-8")).hexdigest()[:8]
        slug = slug[:51].rstrip("-") + "-" + digest
    if ID_RE.fullmatch(slug) is None:
        slug = "lab-" + hashlib.sha1(path.encode("utf-8")).hexdigest()[:12]
    return slug


def _share_roots(share_folder: str | tuple[str, ...] | list[str]) -> tuple[str, ...]:
    if isinstance(share_folder, str):
        roots = (share_folder,)
    else:
        roots = tuple(share_folder)
    return tuple(root.strip().strip("/") for root in roots if root.strip().strip("/"))


def is_share_lab_path(path: str, share_folder: str | tuple[str, ...] | list[str]) -> bool:
    if not path.endswith(".unl") or "\\" in path or "%" in path or "//" in path:
        return False
    parts = path.strip("/").split("/")
    if not parts or any(part in {"", ".", ".."} for part in parts):
        return False
    return any(path.startswith(f"/{root}/") for root in _share_roots(share_folder))


def paths_in_folder_payload(payload: object) -> tuple[list[str], list[str]]:
    from app.topology import unwrap

    data = unwrap(payload)
    if not isinstance(data, dict):
        return [], []
    lab_paths: list[str] = []
    for item in data.get("labs") or []:
        if isinstance(item, dict):
            path = str(item.get("path") or "").strip()
            if path:
                lab_paths.append(path)
    subfolders: list[str] = []
    for item in data.get("folders") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if name in {"", ".", ".."}:
            continue
        subfolders.append(name)
    return lab_paths, subfolders


def labs_from_share_paths(
    paths: list[str],
    share_folder: str | tuple[str, ...] | list[str],
    guests: frozenset[str],
    overlays: list[Lab],
) -> list[Lab]:
    overlay_by_path = {lab.path: lab for lab in overlays}
    used_ids = {lab.id for lab in overlays}
    shared: list[Lab] = []
    seen_paths: set[str] = set()
    for path in paths:
        if path in seen_paths or not is_share_lab_path(path, share_folder):
            continue
        seen_paths.add(path)
        overlay = overlay_by_path.get(path)
        if overlay is not None:
            shared.append(overlay)
            continue
        lab_id = lab_id_from_path(path)
        if lab_id in used_ids:
            lab_id = lab_id_from_path(path + "#" + lab_id)
        used_ids.add(lab_id)
        title = path.rstrip("/").split("/")[-1]
        if title.endswith(".unl"):
            title = title[:-4]
        shared.append(
            Lab(
                id=lab_id,
                path=path,
                title=title,
                description="",
                users=guests,
                roles={},
                autofill_console_password=False,
                console_password="",
            )
        )
    return shared


def _guest_names(settings: Settings) -> frozenset[str]:
    return frozenset(user.username for user in settings.users.values() if not user.is_admin)


_catalog_cache: dict[str, tuple[float, float, list[Lab]]] = {}


async def load_catalog(settings: Settings, eve) -> list[Lab]:
    if settings.mock or not settings.share_folder:
        return load_labs(settings)
    stamp = settings.labs_config.stat().st_mtime if settings.labs_config.is_file() else 0
    cache_key = ",".join(settings.share_folder)
    cached = _catalog_cache.get(cache_key)
    now = time.monotonic()
    if cached and cached[0] == stamp and now - cached[1] < 8:
        return cached[2]
    overlays = parse_labs(settings.labs_config, allow_empty=True) if settings.labs_config.is_file() else []
    paths: list[str] = []
    for root in settings.share_folder:
        paths.extend(await _walk_share(eve, root))
    labs = labs_from_share_paths(paths, settings.share_folder, _guest_names(settings), overlays)
    _catalog_cache[cache_key] = (stamp, now, labs)
    return labs


async def _walk_share(eve, root: str) -> list[str]:
    found: list[str] = []
    pending = [root]
    seen: set[str] = set()
    while pending:
        folder = pending.pop()
        if folder in seen or folder.startswith("..") or "/.." in f"/{folder}":
            continue
        seen.add(folder)
        payload = await eve.get_json(f"/api/folders/{folder}")
        lab_paths, subfolders = paths_in_folder_payload(payload)
        found.extend(lab_paths)
        for name in subfolders:
            pending.append(f"{folder}/{name}")
    return found


def visible_labs(settings: Settings, username: str, *, is_admin: bool) -> list[Lab]:
    return [lab for lab in load_labs(settings) if lab.allows(username, is_admin=is_admin)]


async def visible_catalog(settings: Settings, eve, username: str, *, is_admin: bool) -> list[Lab]:
    return [lab for lab in await load_catalog(settings, eve) if lab.allows(username, is_admin=is_admin)]


def authorized_lab(settings: Settings, username: str, *, is_admin: bool, lab_id: str) -> Lab:
    matches = [lab for lab in load_labs(settings) if lab.id == lab_id]
    if not matches:
        raise LabNotFound()
    lab = matches[0]
    if not lab.allows(username, is_admin=is_admin):
        raise LabForbidden()
    return lab


async def authorized_catalog_lab(settings: Settings, eve, username: str, *, is_admin: bool, lab_id: str) -> Lab:
    matches = [lab for lab in await load_catalog(settings, eve) if lab.id == lab_id]
    if not matches:
        raise LabNotFound()
    lab = matches[0]
    if not lab.allows(username, is_admin=is_admin):
        raise LabForbidden()
    return lab
