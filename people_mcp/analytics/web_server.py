"""Starlette + Uvicorn web server for Conversational People Analytics.

Serves the clean editorial web app and governed JSON API on 127.0.0.1:8794 by default.

Usage:
    python -m people_mcp.analytics.web_server --port 8794
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .chat import ConversationalAnalyst
from .engine import DEFAULT_ANALYTICS_DB, PeopleAnalyticsEngine
from .governance import ANALYTICS_ROLES, DEFAULT_ROLE_ID, AnalyticsAccessDenied, get_role
from .semantic import get_catalog_payload
from .storage import DEFAULT_STATE_DB, AnalyticsStore

WEB_DIR = Path(__file__).resolve().parent / "web"


def create_app(
    db_path: Path | None = None,
    state_db_path: Path | None = None,
    audit_path: Path | None = None,
) -> Starlette:
    engine = PeopleAnalyticsEngine(db_path=db_path or DEFAULT_ANALYTICS_DB, audit_path=audit_path)
    store = AnalyticsStore(db_path=state_db_path or DEFAULT_STATE_DB)
    analyst = ConversationalAnalyst(engine, store)

    async def index(_request: Request):
        return FileResponse(WEB_DIR / "index.html")

    async def health(_request: Request):
        db_ready = engine.db_path.exists()
        info = engine.get_build_info() if db_ready else {}
        return JSONResponse({
            "status": "ok" if db_ready else "missing_db",
            "db_ready": db_ready,
            "departments": str(info.get("departments", "")).split(",") if info.get("departments") else [],
            "employees_start": info.get("employees_start", 0),
            "employees_latest": info.get("employees_latest", 0),
            "fevs_responses": info.get("fevs_2024_respondents", 0),
            "fevs_matched_bureaus": info.get("fevs_matched_subagencies", 0),
            "llm_mode": analyst.llm_mode(),
            "budget": store.get_budget_status(),
        })

    async def roles(_request: Request):
        return JSONResponse({
            "roles": [r.as_dict() for r in ANALYTICS_ROLES.values()],
            "default_role": DEFAULT_ROLE_ID,
        })

    async def catalog(_request: Request):
        return JSONResponse(get_catalog_payload())

    async def budget(_request: Request):
        return JSONResponse(store.get_budget_status())

    async def chat_endpoint(request: Request):
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
        message = str(body.get("message") or "").strip()
        if not message:
            return JSONResponse({"error": "Message cannot be empty"}, status_code=400)
        role_id = body.get("role_id") or DEFAULT_ROLE_ID
        session_id = body.get("session_id")
        history = body.get("history") if isinstance(body.get("history"), list) else None
        try:
            result = analyst.answer(
                message=message,
                role_id=role_id,
                session_id=session_id,
                history=history,
            )
            return JSONResponse(result)
        except AnalyticsAccessDenied as exc:
            return JSONResponse({"error": str(exc), "access_denied": True}, status_code=403)
        except Exception as exc:
            return JSONResponse({"error": f"Query execution error: {exc}"}, status_code=500)

    async def list_pins(_request: Request):
        return JSONResponse({"pins": store.list_pins()})

    async def create_pin(request: Request):
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
        visual = body.get("visual")
        if not isinstance(visual, dict):
            return JSONResponse({"error": "visual object is required"}, status_code=400)
        role_id = str(body.get("role_id") or DEFAULT_ROLE_ID)
        question = str(body.get("question") or "")
        provenance = body.get("provenance") if isinstance(body.get("provenance"), dict) else {}
        try:
            pin = store.add_pin(visual=visual, role_id=role_id, question=question, provenance=provenance)
            return JSONResponse({"pin": pin}, status_code=201)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def remove_pin(request: Request):
        pin_id = request.path_params["pin_id"]
        deleted = store.delete_pin(pin_id)
        if not deleted:
            return JSONResponse({"error": "Pin not found"}, status_code=404)
        return JSONResponse({"deleted": True, "id": pin_id})

    async def refresh_pins(request: Request):
        try:
            body = await request.json()
        except Exception:
            body = {}
        role = get_role(body.get("role_id") or DEFAULT_ROLE_ID)
        pins = store.list_pins()
        refreshed: list[dict[str, Any]] = []
        for pin in pins:
            qspec = (pin.get("visual") or {}).get("query_spec")
            if not qspec:
                refreshed.append({**pin, "access_denied": False, "access_denied_reason": None})
                continue
            try:
                new_vis = analyst.execute_visual_spec(role, qspec)
                refreshed.append({
                    **pin,
                    "visual": new_vis,
                    "access_denied": False,
                    "access_denied_reason": None,
                    "refreshed_for_role": role.id,
                })
            except AnalyticsAccessDenied as exc:
                refreshed.append({
                    **pin,
                    "access_denied": True,
                    "access_denied_reason": str(exc),
                    "refreshed_for_role": role.id,
                })
            except Exception:
                refreshed.append({**pin, "access_denied": False, "access_denied_reason": None})
        return JSONResponse({"role": role.as_dict(), "pins": refreshed})

    routes = [
        Route("/", index),
        Route("/api/health", health),
        Route("/api/roles", roles),
        Route("/api/catalog", catalog),
        Route("/api/budget", budget),
        Route("/api/chat", chat_endpoint, methods=["POST"]),
        Route("/api/pins", list_pins, methods=["GET"]),
        Route("/api/pins", create_pin, methods=["POST"]),
        Route("/api/pins/refresh", refresh_pins, methods=["POST"]),
        Route("/api/pins/{pin_id:str}", remove_pin, methods=["DELETE"]),
        Mount("/static", app=StaticFiles(directory=str(WEB_DIR)), name="static"),
    ]
    return Starlette(debug=False, routes=routes)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run Conversational People Analytics web server")
    ap.add_argument("--host", default=os.environ.get("PEOPLE_ANALYTICS_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("PEOPLE_ANALYTICS_PORT", "8794")))
    args = ap.parse_args(argv)
    app = create_app()
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
