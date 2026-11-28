"""实验访客站的 HTTP 与 WebSocket 入口。"""

from __future__ import annotations

import asyncio
import logging
import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.auth import COOKIE_NAME, SESSION_SECONDS, authenticate, issue_token, public_session, read_user
from app.config import Settings, load_settings
from app.console import ConsoleRegistry, bridge_console, connect_node, inspect_node, resolve_rdp_target
from app.errors import (
    ConfigError,
    ConsoleRejected,
    LabForbidden,
    LabNotFound,
    LabUnavailable,
    NodeMissing,
    NodeStopped,
)
from app.eve_client import EveClient, EveError
from app.labs import authorized_catalog_lab, load_labs, visible_catalog
from app.mock import nodes_for as mock_nodes_for
from app.rdp import bridge_rdp, encode_instruction
from app.topology import fetch_nodes, lab_exists, load_snapshot, mock_snapshot, safe_icon_name

logger = logging.getLogger("eve_portal")


class LoginBody(BaseModel):
    username: str = ""
    password: str = ""


def _configure_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("telnetlib3").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def _settings(request: Request | WebSocket) -> Settings:
    return request.app.state.settings


def _eve(request: Request | WebSocket) -> EveClient | None:
    return request.app.state.eve


def _require_user(connection: Request | WebSocket, settings: Settings):
    user = read_user(connection, settings)
    if user is None:
        raise HTTPException(status_code=401, detail="未登录")
    return user


async def _summarize(lab, settings: Settings, eve: EveClient | None) -> dict:
    meta = lab.public_meta()
    try:
        if settings.mock:
            nodes = mock_nodes_for(lab)
        else:
            if eve is None or not await lab_exists(eve, lab):
                raise LabUnavailable()
            nodes = await fetch_nodes(eve, lab)
    except (EveError, LabUnavailable):
        return {**meta, "available": False, "node_count": 0, "running_count": 0, "any_running": False}
    running = sum(1 for node in nodes if node.running)
    return {
        **meta,
        "available": True,
        "node_count": len(nodes),
        "running_count": running,
        "any_running": running > 0,
    }


def _client_message(exc: Exception) -> str:
    if isinstance(exc, NodeStopped):
        return "设备未启动，请联系管理员"
    if isinstance(exc, NodeMissing):
        return "节点不存在"
    if isinstance(exc, LabUnavailable):
        return "实验不可用"
    if isinstance(exc, ConsoleRejected):
        return "控制台连接被拒绝"
    if isinstance(exc, EveError):
        return "实验平台暂时不可用"
    return "控制台连接失败"


async def _serve_console(websocket: WebSocket, lab_id: str, node_id: str) -> None:
    settings = _settings(websocket)
    user = read_user(websocket, settings)
    if user is None:
        await websocket.send_denial_response(JSONResponse({"detail": "未登录"}, status_code=401))
        return
    try:
        lab = await authorized_catalog_lab(
            settings, _eve(websocket), user.username, is_admin=user.is_admin, lab_id=lab_id
        )
    except LabNotFound:
        await websocket.send_denial_response(JSONResponse({"detail": "实验不存在"}, status_code=404))
        return
    except LabForbidden:
        await websocket.send_denial_response(JSONResponse({"detail": "无权访问该实验"}, status_code=403))
        return
    except ConfigError:
        logger.error("config error during console auth")
        await websocket.send_denial_response(JSONResponse({"detail": "实验配置不可用"}, status_code=500))
        return

    await websocket.accept()
    token = secrets.token_hex(16)
    key = f"{lab.path}:{node_id}"
    acquired = False
    stream = None
    try:
        node_name = await inspect_node(
            lab,
            node_id,
            mock=settings.mock,
            eve=_eve(websocket),
            allowed_host=settings.eve_host,
        )
        ok, owner = await websocket.app.state.locks.acquire(key, user.username, token)
        if not ok:
            await websocket.send_json({"type": "error", "message": f"{node_name} 控制台正被 {owner} 使用"})
            await websocket.close()
            return
        acquired = True
        logger.info("console open user=%s lab=%s node=%s", user.username, lab.id, node_id)
        stream = await connect_node(
            lab,
            node_id,
            mock=settings.mock,
            eve=_eve(websocket),
            allowed_host=settings.eve_host,
        )
        autofill = lab.console_password if lab.autofill_console_password else ""
        await bridge_console(websocket, stream, autofill=autofill)
    except Exception as exc:
        logger.info(
            "console ended user=%s lab=%s node=%s error=%s",
            user.username,
            lab_id,
            node_id,
            type(exc).__name__,
        )
        try:
            await websocket.send_json({"type": "error", "message": _client_message(exc)})
            await websocket.close()
        except Exception:
            pass
    finally:
        if stream is not None:
            stream.close()
        if acquired:
            await websocket.app.state.locks.release(key, token)
            logger.info("console close user=%s lab=%s node=%s", user.username, lab_id, node_id)


async def _serve_rdp(websocket: WebSocket, lab_id: str, node_id: str) -> None:
    settings = _settings(websocket)
    user = read_user(websocket, settings)
    if user is None:
        await websocket.send_denial_response(JSONResponse({"detail": "未登录"}, status_code=401))
        return
    try:
        lab = await authorized_catalog_lab(
            settings, _eve(websocket), user.username, is_admin=user.is_admin, lab_id=lab_id
        )
    except LabNotFound:
        await websocket.send_denial_response(JSONResponse({"detail": "实验不存在"}, status_code=404))
        return
    except LabForbidden:
        await websocket.send_denial_response(JSONResponse({"detail": "无权访问该实验"}, status_code=403))
        return
    except ConfigError:
        logger.error("config error during rdp auth")
        await websocket.send_denial_response(JSONResponse({"detail": "实验配置不可用"}, status_code=500))
        return

    offered = websocket.scope.get("subprotocols") or []
    await websocket.accept(subprotocol="guacamole" if "guacamole" in offered else None)
    token = secrets.token_hex(16)
    key = f"{lab.path}:{node_id}"
    acquired = False

    async def fail(message: str) -> None:
        try:
            await websocket.send_text(encode_instruction("error", message, "519"))
            await websocket.close()
        except Exception:
            pass

    try:
        if settings.mock:
            await fail("演示模式不提供远程桌面")
            return
        node_name, protocol, host, port = await resolve_rdp_target(
            lab,
            node_id,
            mock=settings.mock,
            eve=_eve(websocket),
            allowed_host=settings.eve_host,
        )
        ok, owner = await websocket.app.state.locks.acquire(key, user.username, token)
        if not ok:
            await fail(f"{node_name} 远程桌面正被 {owner} 使用")
            return
        acquired = True
        logger.info("rdp open user=%s lab=%s node=%s", user.username, lab.id, node_id)
        await bridge_rdp(websocket, host, port, settings.guacd_host, settings.guacd_port, protocol)
    except NodeStopped:
        await fail("设备未启动，请联系管理员")
    except ConsoleRejected:
        await fail("该设备不是 Windows 远程桌面")
    except Exception as exc:
        logger.info("rdp ended user=%s lab=%s node=%s error=%s", user.username, lab_id, node_id, type(exc).__name__)
        await fail("远程桌面连接失败")
    finally:
        if acquired:
            await websocket.app.state.locks.release(key, token)
            logger.info("rdp close user=%s lab=%s node=%s", user.username, lab_id, node_id)


def create_app(settings: Settings | None = None) -> FastAPI:
    _configure_logging()
    settings = settings or load_settings()
    load_labs(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        eve = None
        if not app.state.settings.mock:
            eve = EveClient(app.state.settings)
        app.state.eve = eve
        try:
            yield
        finally:
            if eve is not None:
                await eve.aclose()

    app = FastAPI(title="EVE-NG 实验访客", lifespan=lifespan)
    app.state.settings = settings
    app.state.locks = ConsoleRegistry()
    app.state.icon_cache = {}

    @app.exception_handler(LabNotFound)
    async def _missing_lab(_request: Request, _exc: LabNotFound) -> JSONResponse:
        return JSONResponse({"detail": "实验不存在"}, status_code=404)

    @app.exception_handler(LabForbidden)
    async def _forbidden(_request: Request, _exc: LabForbidden) -> JSONResponse:
        return JSONResponse({"detail": "无权访问该实验"}, status_code=403)

    @app.exception_handler(LabUnavailable)
    async def _unavailable(_request: Request, _exc: LabUnavailable) -> JSONResponse:
        return JSONResponse({"detail": "实验不可用"}, status_code=409)

    @app.exception_handler(ConfigError)
    async def _bad_config(_request: Request, exc: ConfigError) -> JSONResponse:
        logger.error("config error: %s", exc)
        return JSONResponse({"detail": "实验配置不可用"}, status_code=500)

    @app.exception_handler(EveError)
    async def _eve_down(_request: Request, _exc: EveError) -> JSONResponse:
        return JSONResponse({"detail": "实验平台暂时不可用"}, status_code=502)

    @app.get("/api/health")
    async def health() -> dict:
        return {"ok": True, "mock": settings.mock}

    @app.post("/api/login")
    async def login(body: LoginBody, response: Response) -> dict:
        user = authenticate(settings, body.username, body.password)
        if user is None:
            raise HTTPException(status_code=401, detail="用户名或密码错误")
        response.set_cookie(
            COOKIE_NAME,
            issue_token(settings, user),
            httponly=True,
            samesite="lax",
            secure=settings.cookie_secure,
            path="/",
            max_age=SESSION_SECONDS,
        )
        return public_session(user, settings)

    @app.post("/api/logout", status_code=204)
    async def logout(response: Response) -> None:
        response.delete_cookie(COOKIE_NAME, path="/", samesite="lax", secure=settings.cookie_secure)

    @app.get("/api/me")
    async def me(request: Request) -> dict:
        user = _require_user(request, settings)
        return public_session(user, settings)

    @app.get("/api/icons/{icon_name}")
    async def node_icon(icon_name: str, request: Request) -> Response:
        _require_user(request, settings)
        safe = safe_icon_name(icon_name)
        if not safe or safe != icon_name or settings.mock:
            raise HTTPException(status_code=404, detail="图标不存在")
        cached = request.app.state.icon_cache.get(safe)
        if cached is not None:
            body, media = cached
            return Response(body, media_type=media, headers={"Cache-Control": "private, max-age=3600"})
        eve = _eve(request)
        if eve is None:
            raise HTTPException(status_code=404, detail="图标不存在")
        try:
            body, media = await eve.get_bytes(f"/images/icons/{safe}")
        except EveNotFound as exc:
            raise HTTPException(status_code=404, detail="图标不存在") from exc
        if media not in {"image/svg+xml", "image/png"}:
            raise HTTPException(status_code=404, detail="图标不存在")
        request.app.state.icon_cache[safe] = (body, media)
        return Response(body, media_type=media, headers={"Cache-Control": "private, max-age=3600"})

    @app.get("/api/labs")
    async def list_labs(request: Request) -> dict:
        user = _require_user(request, settings)
        labs = await visible_catalog(settings, _eve(request), user.username, is_admin=user.is_admin)
        rows = [await _summarize(lab, settings, _eve(request)) for lab in labs]
        return {"labs": rows}

    @app.get("/api/labs/{lab_id}/topology")
    async def topology(lab_id: str, request: Request) -> dict:
        user = _require_user(request, settings)
        lab = await authorized_catalog_lab(
            settings, _eve(request), user.username, is_admin=user.is_admin, lab_id=lab_id
        )
        if settings.mock:
            return mock_snapshot(lab)
        eve = _eve(request)
        if eve is None:
            raise EveError("eve client missing")
        return await load_snapshot(eve, lab)

    @app.websocket("/api/console/{lab_id}/{node_id}")
    async def console_socket(websocket: WebSocket, lab_id: str, node_id: str) -> None:
        try:
            await _serve_console(websocket, lab_id, node_id)
        except asyncio.CancelledError:
            return

    @app.websocket("/api/rdp/{lab_id}/{node_id}")
    async def rdp_socket(websocket: WebSocket, lab_id: str, node_id: str) -> None:
        try:
            await _serve_rdp(websocket, lab_id, node_id)
        except asyncio.CancelledError:
            return

    if settings.static_dir.is_dir():
        app.mount("/", StaticFiles(directory=str(settings.static_dir), html=True), name="static")

    return app


app = None
try:
    app = create_app()
except ConfigError as exc:
    logger.error("config error: %s", exc)
    app = FastAPI(title="EVE-NG 实验访客")

    @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
    async def _not_configured(path: str) -> JSONResponse:
        return JSONResponse({"detail": "实验配置不可用"}, status_code=500)


def main() -> None:
    import uvicorn

    settings = load_settings()
    uvicorn.run(
        "app.main:app",
        host=settings.listen_host,
        port=settings.listen_port,
        factory=False,
    )


if __name__ == "__main__":
    main()
