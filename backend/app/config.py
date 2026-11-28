"""读取环境变量与项目路径。密钥只留在进程内，repr 不包含它们。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def project_root() -> Path:
    here = Path(__file__).resolve()
    candidates = []
    if len(here.parents) > 2:
        candidates.append(here.parents[2])
    if len(here.parents) > 1:
        candidates.append(here.parents[1])
    for ancestor in candidates:
        if (ancestor / "labs.example.yaml").is_file():
            return ancestor
    return candidates[-1]


def load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)


def _as_bool(value: str | None, default: bool = False) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _as_int(value: str | None, default: int) -> int:
    if value is None or value.strip() == "":
        return default
    try:
        return int(value.strip())
    except ValueError:
        return default


@dataclass
class WebUser:
    username: str
    secret: str
    is_admin: bool

    def __repr__(self) -> str:
        return f"WebUser(username={self.username!r}, is_admin={self.is_admin})"


@dataclass(frozen=True)
class Settings:
    eve_base_url: str
    eve_username: str
    eve_password: str
    app_secret: str
    users: dict[str, WebUser]
    labs_config: Path
    share_folder: tuple[str, ...]
    static_dir: Path
    listen_host: str
    listen_port: int
    topology_poll_seconds: int
    mock: bool
    cookie_secure: bool
    guacd_host: str
    guacd_port: int

    def __repr__(self) -> str:
        return (
            "Settings("
            f"mock={self.mock}, labs_config={str(self.labs_config)!r}, "
            f"listen={self.listen_host}:{self.listen_port})"
        )

    @property
    def eve_host(self) -> str:
        from urllib.parse import urlparse

        host = urlparse(self.eve_base_url).hostname
        if not host:
            raise ValueError("EVE_BASE_URL 缺少主机名")
        return host

    def find_user(self, username: str) -> WebUser | None:
        return self.users.get(username)


def parse_users(raw: str, *, is_admin: bool) -> dict[str, WebUser]:
    from app.errors import ConfigError

    users: dict[str, WebUser] = {}
    text = (raw or "").strip()
    if not text:
        return users
    for part in text.split(","):
        item = part.strip()
        if not item:
            continue
        if ":" not in item:
            raise ConfigError("账号格式应为 name:secret，多项用逗号分隔")
        name, secret = item.split(":", 1)
        name = name.strip()
        if not name or secret == "":
            raise ConfigError("账号格式应为 name:secret，多项用逗号分隔")
        users[name] = WebUser(username=name, secret=secret, is_admin=is_admin)
    return users


def load_settings() -> Settings:
    from app.errors import ConfigError

    root = project_root()
    load_dotenv(root / ".env")

    app_secret = os.environ.get("APP_SECRET", "").strip()
    if len(app_secret) < 8:
        raise ConfigError("请设置足够长的 APP_SECRET")

    guests = parse_users(os.environ.get("GUEST_USERS", ""), is_admin=False)
    admins = parse_users(os.environ.get("APP_ADMIN_USERS", ""), is_admin=True)
    guests.update(admins)
    if not guests:
        raise ConfigError("请至少配置一个 GUEST_USERS 或 APP_ADMIN_USERS")

    labs_raw = os.environ.get("LABS_CONFIG", "").strip()
    if labs_raw:
        labs_path = Path(labs_raw)
        if not labs_path.is_absolute():
            labs_path = (Path.cwd() / labs_path).resolve()
    else:
        labs_path = root / "labs.yaml"

    static_raw = os.environ.get("STATIC_DIR", "").strip()
    if static_raw:
        static_dir = Path(static_raw)
        if not static_dir.is_absolute():
            static_dir = (Path.cwd() / static_dir).resolve()
    else:
        static_dir = root / "frontend" / "dist"

    poll = _as_int(os.environ.get("TOPOLOGY_POLL_SECONDS"), 4)
    if poll < 1:
        poll = 1

    eve_base = os.environ.get("EVE_BASE_URL", "https://192.0.2.10").strip().rstrip("/")
    if not eve_base.startswith("https://"):
        raise ConfigError("EVE_BASE_URL 必须是 https:// 地址")

    share_folder: list[str] = []
    for part in os.environ.get("SHARE_FOLDER", "").split(","):
        name = part.strip().strip("/")
        if not name:
            continue
        if name in {".", ".."} or "/" in name or "\\" in name:
            raise ConfigError("SHARE_FOLDER 的每一项只能是一个目录名")
        if name not in share_folder:
            share_folder.append(name)

    return Settings(
        eve_base_url=eve_base,
        eve_username=os.environ.get("EVE_USERNAME", "").strip(),
        eve_password=os.environ.get("EVE_PASSWORD", ""),
        app_secret=app_secret,
        users=guests,
        labs_config=labs_path,
        share_folder=tuple(share_folder),
        static_dir=static_dir,
        listen_host=os.environ.get("LISTEN_HOST", "127.0.0.1").strip() or "127.0.0.1",
        listen_port=_as_int(os.environ.get("LISTEN_PORT"), 8080),
        topology_poll_seconds=poll,
        mock=_as_bool(os.environ.get("MOCK"), False),
        cookie_secure=_as_bool(os.environ.get("COOKIE_SECURE"), False),
        guacd_host=os.environ.get("GUACD_HOST", "127.0.0.1").strip() or "127.0.0.1",
        guacd_port=_as_int(os.environ.get("GUACD_PORT"), 4822),
    )
