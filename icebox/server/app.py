"""FastAPI 后端服务：REST 控制接口、1Hz WebSocket 实时推送、Token 鉴权与手机 PWA 托管."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, Optional, Set

from fastapi import Depends, FastAPI, Header, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ..config import ConfigManager
from ..control.engine import IceboxEngine
from ..control.thermal_theory import enrich_history_with_theory

logger = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).resolve().parent / "static"


class SetpointReq(BaseModel):
    setpoint_c: float = Field(..., ge=-5.0, le=15.0)


class ModeReq(BaseModel):
    mode: str
    manual_tec: float = Field(0.0, ge=0.0, le=1.0)
    manual_fan: float = Field(0.0, ge=0.0, le=1.0)


class ControllerReq(BaseModel):
    controller_type: str


class SensorMapReq(BaseModel):
    mapping: Dict[str, str]


def create_app(config_path: Path | str | None = None) -> FastAPI:
    config_mgr = ConfigManager(config_path)
    engine = IceboxEngine(config_mgr)
    ws_clients: Set[WebSocket] = set()
    loop_holder: Dict[str, Optional[asyncio.AbstractEventLoop]] = {"loop": None}

    async def _broadcast(payload: Dict[str, Any]) -> None:
        dead = []
        for ws in list(ws_clients):
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            ws_clients.discard(ws)

    def _on_tick(status: Dict[str, Any]) -> None:
        lp = loop_holder.get("loop")
        if lp is not None and not lp.is_closed() and ws_clients:
            asyncio.run_coroutine_threadsafe(_broadcast(status), lp)

    engine.add_listener(_on_tick)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        loop_holder["loop"] = asyncio.get_running_loop()
        engine.start()
        try:
            yield
        finally:
            engine.stop()

    app = FastAPI(
        title="TEC-11 智能恒温冷藏箱控制服务",
        version="1.0.0",
        lifespan=lifespan,
    )
    app.state.engine = engine
    app.state.config_mgr = config_mgr

    def verify_token(
        x_access_token: Optional[str] = Header(default=None),
        token: Optional[str] = Query(default=None),
    ) -> None:
        expected = str(
            config_mgr.snapshot().get("server", {}).get("access_token", "")
        ).strip()
        if not expected:
            return
        provided = (x_access_token or token or "").strip()
        if provided != expected:
            raise HTTPException(status_code=401, detail="访问口令错误，请在设置页输入正确口令")

    @app.get("/api/status")
    def get_status() -> Dict[str, Any]:
        return engine.get_status()

    @app.post("/api/setpoint", dependencies=[Depends(verify_token)])
    def post_setpoint(req: SetpointReq) -> Dict[str, Any]:
        try:
            return engine.set_setpoint(req.setpoint_c)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/mode", dependencies=[Depends(verify_token)])
    def post_mode(req: ModeReq) -> Dict[str, Any]:
        try:
            return engine.set_mode(req.mode, req.manual_tec, req.manual_fan)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/controller", dependencies=[Depends(verify_token)])
    def post_controller(req: ControllerReq) -> Dict[str, Any]:
        try:
            return engine.set_controller_type(req.controller_type)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/sensors/map", dependencies=[Depends(verify_token)])
    def post_sensor_map(req: SensorMapReq) -> Dict[str, Any]:
        return engine.set_sensor_mapping(req.mapping)

    @app.post("/api/defrost", dependencies=[Depends(verify_token)])
    def post_defrost() -> Dict[str, Any]:
        return engine.start_defrost()

    @app.get("/api/history")
    def get_history(
        hours: float = Query(1.0, ge=0.05, le=168.0),
        step: int = Query(5, ge=1, le=600),
    ) -> Dict[str, Any]:
        import time as _time

        now = _time.time()
        from_ts = now - hours * 3600.0
        points = engine.db.query_history(from_ts=from_ts, to_ts=now, step_sec=step)
        l_cfg = config_mgr.snapshot().get("control", {}).get("learned", {})
        enrich_history_with_theory(points, l_cfg)
        return {
            "from_ts": from_ts,
            "to_ts": now,
            "step": step,
            "points": points,
            "theory_now": engine.get_status().get("theory"),
        }

    @app.get("/api/alarms")
    def get_alarms(limit: int = Query(80, ge=1, le=300)) -> Dict[str, Any]:
        return {"events": engine.db.query_events(limit=limit)}

    @app.get("/api/export.csv")
    def export_csv(hours: float = Query(24.0, ge=0.1, le=720.0)) -> PlainTextResponse:
        csv_text = engine.db.export_csv(hours=hours)
        return PlainTextResponse(
            content=csv_text,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="tec11_{int(hours)}h.csv"'},
        )

    @app.websocket("/ws/live")
    async def ws_live(ws: WebSocket) -> None:
        await ws.accept()
        ws_clients.add(ws)
        try:
            await ws.send_json(engine.get_status())
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            ws_clients.discard(ws)

    @app.get("/")
    def serve_index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    app.mount("/", StaticFiles(directory=str(STATIC_DIR)), name="static")
    return app
