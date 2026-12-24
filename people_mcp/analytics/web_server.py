"""Starlette + Uvicorn web server for Conversational People Analytics.

Serves the clean editorial web app and governed JSON API on 127.0.0.1:8794 by default.

Usage:
    python -m people_mcp.analytics.web_server --port 8794
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from ..proof import stamp
from .chat import ConversationalAnalyst
from .engine import DEFAULT_ANALYTICS_DB, PeopleAnalyticsEngine
from .governance import ANALYTICS_ROLES, DEFAULT_ROLE_ID, AnalyticsAccessDenied, AnalyticsRole, get_role
from .semantic import get_catalog_payload
from .storage import DEFAULT_STATE_DB, AnalyticsStore, dedupe_visuals

WEB_DIR = Path(__file__).resolve().parent / "web"
_VISITOR_COOKIE = "fb_vid"
_VISITOR_RE = re.compile(r"^[a-f0-9]{16,32}$")


def _is_truthy(val: str | None) -> bool:
    return str(val or "").strip().lower() in ("1", "true", "yes", "on")


class _BadRequest(ValueError):
    """The request body is not the JSON object the endpoint expects."""


async def _json_object(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception:
        raise _BadRequest("Invalid JSON body") from None
    if not isinstance(body, dict):
        raise _BadRequest("Expected a JSON object")
    return body


def _requested_role(value: Any) -> AnalyticsRole:
    """An omitted role means the demo default. Anything else must name a known role exactly."""
    return get_role(DEFAULT_ROLE_ID if value is None else value)


def _client_ip(request: Request, *, trusted_proxies: int) -> str:
    """Address the rate limit counts. Callers can send their own X-Forwarded-For and each trusted
    proxy appends the address it saw, so the caller is the Nth entry from the right, never the first."""
    if trusted_proxies:
        seen = [e.strip() for e in request.headers.get("x-forwarded-for", "").split(",") if e.strip()]
        if seen:
            return seen[-min(trusted_proxies, len(seen))]
    return request.client.host if request.client else "unknown"


class _VisitorIsolationMiddleware(BaseHTTPMiddleware):
    """Assign each public visitor an isolated anonymous HttpOnly cookie ID."""

    def __init__(self, app, *, enabled: bool) -> None:
        super().__init__(app)
        self.enabled = enabled

    async def dispatch(self, request: Request, call_next):
        if not self.enabled:
            request.state.visitor_id = "default"
            return await call_next(request)
        existing = request.cookies.get(_VISITOR_COOKIE, "")
        if _VISITOR_RE.match(existing):
            visitor_id = existing
            needs_cookie = False
        else:
            visitor_id = uuid.uuid4().hex[:24]
            needs_cookie = True
        request.state.visitor_id = visitor_id
        response = await call_next(request)
        if needs_cookie:
            is_https = (
                request.url.scheme == "https"
                or request.headers.get("x-forwarded-proto", "").lower() == "https"
            )
            response.set_cookie(
                key=_VISITOR_COOKIE,
                value=visitor_id,
                max_age=2_592_000,
                path="/",
                httponly=True,
                samesite="lax",
                secure=is_https,
            )
        return response


def create_app(
    db_path: Path | None = None,
    state_db_path: Path | None = None,
    audit_path: Path | None = None,
) -> Starlette:
    engine = PeopleAnalyticsEngine(db_path=db_path or DEFAULT_ANALYTICS_DB, audit_path=audit_path)
    # No server without a passing check for exactly the database it is about to serve.
    proof = stamp.verify(engine.db_path) if engine.db_path.exists() else {}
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
            "fevs_2022_2024_responses": info.get("fevs_2022_2024_respondents", 0),
            "fevs_matched_bureaus": info.get("fevs_matched_subagencies", 0),
            "ai_task_profiles": info.get("ai_task_profiles", 0),
            "proof": proof,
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

    public_mode = _is_truthy(os.environ.get("PEOPLE_ANALYTICS_PUBLIC_MODE"))
    trust_proxy = public_mode or _is_truthy(os.environ.get("PEOPLE_ANALYTICS_TRUST_PROXY"))
    # Entries appended by our own infrastructure: 1 on a run.app address, 2 behind an extra load balancer.
    trusted_proxies = max(1, int(os.environ.get("PEOPLE_ANALYTICS_TRUSTED_PROXIES", "1"))) if trust_proxy else 0
    limit_per_min = max(1, int(os.environ.get("PEOPLE_ANALYTICS_RATE_LIMIT_PER_MIN", "30")))
    limit_per_hour = max(0, int(os.environ.get("PEOPLE_ANALYTICS_RATE_LIMIT_PER_HOUR", "0")))
    arrivals: dict[tuple[str, int, str], deque[float]] = {}
    last_cleanup = time.monotonic()

    def _vid(request: Request) -> str:
        return str(getattr(request.state, "visitor_id", "default") or "default")

    def _rate_limited(request: Request, action: str) -> JSONResponse | None:
        """Count one request per address and action, or return the 429 that refuses it."""
        nonlocal last_cleanup
        now = time.monotonic()
        if now - last_cleanup >= 60:
            for key in [k for k, seen in arrivals.items() if not seen or seen[-1] <= now - k[1]]:
                del arrivals[key]
            last_cleanup = now
        ip = _client_ip(request, trusted_proxies=trusted_proxies)
        windows = []
        for seconds, limit in ((60, limit_per_min), (3600, limit_per_hour)):
            if not limit:
                continue
            seen = arrivals.setdefault((action, seconds, ip), deque())
            while seen and seen[0] <= now - seconds:
                seen.popleft()
            if len(seen) >= limit:
                retry = max(1, int(seconds + 1 - (now - seen[0])))
                error = ("Rate limit exceeded. Please try again shortly." if seconds == 60
                         else "Hourly limit reached for this network. Please try again later.")
                return JSONResponse({"error": error, "retry_after": retry}, status_code=429,
                                    headers={"Retry-After": str(retry)})
            windows.append(seen)
        for seen in windows:
            seen.append(now)
        return None

    async def chat_endpoint(request: Request):
        # The nightly check asks with ?ai=off, so it costs nothing and uses up nobody's questions.
        use_ai = request.query_params.get("ai") != "off"
        if limited := _rate_limited(request, "chat" if use_ai else "check"):
            return limited
        body = await _json_object(request)
        message = str(body.get("message") or "").strip()
        if not message:
            return JSONResponse({"error": "Message cannot be empty"}, status_code=400)
        role_id = _requested_role(body.get("role_id")).id
        session_id = str(body.get("session_id") or "").strip() or None
        history = body.get("history") if isinstance(body.get("history"), list) else None
        filters = body.get("filters") if isinstance(body.get("filters"), dict) else None
        vid = _vid(request)
        try:
            result = await run_in_threadpool(
                analyst.answer,
                message=message,
                role_id=role_id,
                session_id=session_id,
                history=history,
                filters=filters,
                visitor_id=vid,
                use_ai=use_ai,
            )
            return JSONResponse(result)
        except AnalyticsAccessDenied as exc:
            return JSONResponse({"error": str(exc), "access_denied": True}, status_code=403)
        except Exception as exc:
            return JSONResponse({"error": f"Query execution error: {exc}"}, status_code=500)

    def _stripped_pin(pin: dict[str, Any], *, role_id: str, reason: str) -> dict[str, Any]:
        """Fail-closed pin payload: strips all cached series/rows/provenance on denial or error."""
        vis = pin.get("visual") or {}
        safe_vis = {
            "id": vis.get("id"),
            "kind": vis.get("kind", pin.get("visual_kind")),
            "chart_type": vis.get("chart_type"),
            "title": vis.get("title") or pin.get("title"),
            "subtitle": "",
        }
        return {
            "id": pin["id"],
            "created_at": pin["created_at"],
            "pinned_role_id": pin["pinned_role_id"],
            "question": pin["question"],
            "visual_kind": pin["visual_kind"],
            "title": pin["title"],
            "position": pin["position"],
            "visual": safe_vis,
            "provenance": {"role_scope": role_id, "engine_layer": "Deterministic RBAC Policy Gate"},
            "access_denied": True,
            "access_denied_reason": reason,
            "refreshed_for_role": role_id,
        }

    def _refresh_pins_for_role(role_id: str, *, visitor_id: str = "default") -> tuple[dict[str, Any], list[dict[str, Any]]]:
        role = get_role(role_id)
        pins = store.list_pins(visitor_id=visitor_id)
        refreshed: list[dict[str, Any]] = []
        for pin in pins:
            qspec = (pin.get("visual") or {}).get("query_spec")
            if not qspec:
                if role.id != pin.get("pinned_role_id") and role.scope_level != "enterprise":
                    refreshed.append(
                        _stripped_pin(
                            pin,
                            role_id=role.id,
                            reason="This static pinned visual cannot be re-verified under your restricted role.",
                        )
                    )
                else:
                    refreshed.append({**pin, "access_denied": False, "access_denied_reason": None, "refreshed_for_role": role.id})
                continue
            try:
                new_vis = analyst.execute_visual_spec(role, qspec)
                refreshed.append({
                    **pin,
                    "visual": new_vis,
                    "provenance": {
                        **(pin["provenance"] if pin["pinned_role_id"] == role.id else {}),
                        "role_scope": role.scope_summary,
                        **new_vis.get("provenance", {}),
                    },
                    "access_denied": False,
                    "access_denied_reason": None,
                    "refreshed_for_role": role.id,
                })
            except AnalyticsAccessDenied as exc:
                refreshed.append(_stripped_pin(pin, role_id=role.id, reason=str(exc)))
            except Exception:
                # Fail closed: never return cached data from a broader role if live refresh fails
                refreshed.append(
                    _stripped_pin(
                        pin,
                        role_id=role.id,
                        reason="Unable to re-verify this pinned visual under your current role.",
                    )
                )
        return role.as_dict(), refreshed

    async def list_pins(request: Request):
        vid = _vid(request)
        role_id = request.query_params.get("role_id")
        if role_id:
            role_dict, refreshed = _refresh_pins_for_role(role_id, visitor_id=vid)
            return JSONResponse({"role": role_dict, "pins": refreshed})
        # Without role_id, return safe pin metadata only (no cached series/rows!)
        safe_list = [
            {
                "id": p["id"],
                "created_at": p["created_at"],
                "pinned_role_id": p["pinned_role_id"],
                "question": p["question"],
                "visual_kind": p["visual_kind"],
                "title": p["title"],
                "position": p["position"],
            }
            for p in store.list_pins(visitor_id=vid)
        ]
        return JSONResponse({"pins": safe_list})

    async def create_pin(request: Request):
        vid = _vid(request)
        body = await _json_object(request)
        visual = body.get("visual")
        if not isinstance(visual, dict):
            return JSONResponse({"error": "visual object is required"}, status_code=400)
        role_id = _requested_role(body.get("role_id")).id
        question = str(body.get("question") or "")
        provenance = body.get("provenance") if isinstance(body.get("provenance"), dict) else {}
        try:
            pin = store.add_pin(visual=visual, role_id=role_id, question=question, provenance=provenance, visitor_id=vid)
            return JSONResponse({"pin": pin}, status_code=201)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def remove_pin(request: Request):
        vid = _vid(request)
        pin_id = request.path_params["pin_id"]
        deleted = store.delete_pin(pin_id, visitor_id=vid)
        if not deleted:
            return JSONResponse({"error": "Pin not found"}, status_code=404)
        return JSONResponse({"deleted": True, "id": pin_id})

    async def refresh_pins(request: Request):
        vid = _vid(request)
        body = await _json_object(request)
        role_dict, refreshed = _refresh_pins_for_role(_requested_role(body.get("role_id")).id, visitor_id=vid)
        return JSONResponse({"role": role_dict, "pins": refreshed})

    async def reorder_pins(request: Request):
        vid = _vid(request)
        body = await _json_object(request)
        pin_ids = body.get("pin_ids")
        if not isinstance(pin_ids, list):
            return JSONResponse({"error": "pin_ids list is required"}, status_code=400)
        store.reorder_pins([str(x) for x in pin_ids], visitor_id=vid)
        return JSONResponse({"ok": True, "pin_ids": [p["id"] for p in store.list_pins(visitor_id=vid)]})

    async def list_sessions_endpoint(request: Request):
        vid = _vid(request)
        role_id = _requested_role(request.query_params.get("role_id")).id
        return JSONResponse({"sessions": store.list_sessions(role_id=role_id, limit=30, visitor_id=vid)})

    async def get_session_endpoint(request: Request):
        vid = _vid(request)
        session_id = request.path_params["session_id"]
        role_id = _requested_role(request.query_params.get("role_id")).id
        session = store.get_session(session_id, role_id=role_id, visitor_id=vid)
        if not session:
            return JSONResponse({"error": "Conversation not found"}, status_code=404)
        # Re-render any legacy chart_mode ('net_change', 'span', 'hiring') saved before normalization
        role = get_role(role_id)
        legacy_modes = {"net_change", "span", "hiring"}
        for msg in session.get("messages") or []:
            payload = msg.get("payload")
            if not isinstance(payload, dict) or not payload.get("visuals"):
                continue
            rebuilt = []
            for vis in payload["visuals"]:
                qspec = (vis or {}).get("query_spec") or {}
                cmode = (qspec.get("args") or {}).get("chart_mode")
                if cmode in legacy_modes:
                    try:
                        rebuilt.append(analyst.execute_visual_spec(role, qspec))
                    except Exception:
                        pass  # omit stale mis-rendered card so Visualize this can regenerate cleanly
                else:
                    rebuilt.append(vis)
            payload["visuals"] = dedupe_visuals(rebuilt)
        return JSONResponse({"session": session})

    async def delete_session_endpoint(request: Request):
        vid = _vid(request)
        session_id = request.path_params["session_id"]
        deleted = store.delete_session(session_id, visitor_id=vid)
        if not deleted:
            return JSONResponse({"error": "Conversation not found"}, status_code=404)
        return JSONResponse({"deleted": True, "id": session_id})

    async def visualize_endpoint(request: Request):
        # With a model key this endpoint can make a paid call, so it needs the same limit as chat.
        if limited := _rate_limited(request, "visualize"):
            return limited
        vid = _vid(request)
        body = await _json_object(request)
        vctx = body.get("visual_context")
        if not isinstance(vctx, dict):
            return JSONResponse({"error": "visual_context is required"}, status_code=400)
        role = _requested_role(body.get("role_id"))
        question = str(body.get("question") or "")
        session_id = str(body.get("session_id") or "").strip()
        message_id = body.get("message_id")
        try:
            visual = await run_in_threadpool(analyst.visualize_context, role, vctx, question=question)
            if session_id:
                store.append_visual_to_message(
                    session_id=session_id,
                    message_id=int(message_id) if message_id else None,
                    visual=visual,
                    visitor_id=vid,
                    role_id=role.id,
                )
            return JSONResponse({"visual": visual})
        except AnalyticsAccessDenied as exc:
            return JSONResponse({"error": str(exc), "access_denied": True}, status_code=403)
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def export_csv_endpoint(request: Request):
        if limited := _rate_limited(request, "export"):
            return limited
        body = await _json_object(request)
        vctx = body.get("visual_context")
        if not isinstance(vctx, dict):
            return JSONResponse({"error": "visual_context is required"}, status_code=400)
        role = _requested_role(body.get("role_id"))
        try:
            filename, csv_text = await run_in_threadpool(analyst.export_csv_context, role, vctx)
            return Response(
                content=csv_text,
                media_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="{filename}"'},
            )
        except AnalyticsAccessDenied as exc:
            return JSONResponse({"error": str(exc), "access_denied": True}, status_code=403)
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    routes = [
        Route("/", index),
        Route("/api/health", health),
        Route("/api/roles", roles),
        Route("/api/catalog", catalog),
        Route("/api/budget", budget),
        Route("/api/chat", chat_endpoint, methods=["POST"]),
        Route("/api/visualize", visualize_endpoint, methods=["POST"]),
        Route("/api/export-csv", export_csv_endpoint, methods=["POST"]),
        Route("/api/sessions", list_sessions_endpoint, methods=["GET"]),
        Route("/api/sessions/{session_id}", get_session_endpoint, methods=["GET"]),
        Route("/api/sessions/{session_id}", delete_session_endpoint, methods=["DELETE"]),
        Route("/api/pins", list_pins, methods=["GET"]),
        Route("/api/pins", create_pin, methods=["POST"]),
        Route("/api/pins/refresh", refresh_pins, methods=["POST"]),
        Route("/api/pins/reorder", reorder_pins, methods=["POST"]),
        Route("/api/pins/{pin_id:str}", remove_pin, methods=["DELETE"]),
        Mount("/static", app=StaticFiles(directory=str(WEB_DIR)), name="static"),
    ]
    async def denied(_request: Request, exc: Exception):
        return JSONResponse({"error": str(exc), "access_denied": True}, status_code=403)

    async def bad_request(_request: Request, exc: Exception):
        return JSONResponse({"error": str(exc)}, status_code=400)

    app = Starlette(debug=False, routes=routes,
                    exception_handlers={AnalyticsAccessDenied: denied, _BadRequest: bad_request})
    app.add_middleware(_VisitorIsolationMiddleware, enabled=public_mode)
    return app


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
