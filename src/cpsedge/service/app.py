"""FastAPI adapter of the service (RQ6, spec 01: "M8, M13-M16 chạy như dịch vụ FastAPI riêng").

    uv run uvicorn --factory cpsedge.service.app:demo_app --port 8100      # the running example, for a look

Each route of `core.ROUTES` becomes one FastAPI route, so `/openapi.json` lists exactly what the service exposes
(S2). Authentication: `Authorization: Bearer <token>`; the principal comes from the token only.
"""
from typing import Any


def make_app(core):
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse

    from cpsedge.service.core import ROUTES

    app = FastAPI(title="CPS-Edge service (RQ6)", version="0.4.0")

    def endpoint(method: str):
        async def ep(request: Request) -> Any:
            auth = request.headers.get("authorization", "")
            token = auth[7:] if auth.lower().startswith("bearer ") else None
            body = {}
            if method != "GET":
                raw = await request.body()
                if raw:
                    try:
                        body = await request.json()
                    except ValueError:
                        return JSONResponse({"error": "BAD_JSON"}, status_code=400)
            status, out = core.handle(method, request.url.path, token, body if isinstance(body, dict) else {})
            return JSONResponse(out, status_code=status)
        return ep

    for method, path, handler, _ in ROUTES:
        app.add_api_route(path, endpoint(method), methods=[method], name=handler)
    return app


def demo_app():
    from cpsedge.service.security import make_env

    return make_app(make_env().core)


__all__ = ["make_app", "demo_app"]
