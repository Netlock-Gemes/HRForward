from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from .auth import authenticate, is_authenticated, logout, require_auth
from .chats import ChatDirectory
from .config import Config
from .database import CAPTION_DEFAULTS, Database
from .forwarder import _build_filename_caption

VALID_CAPTION_MODES = {"original", "filename", "none"}


class RouteIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    sources: list[int | str]
    destinations: list[int | str]
    delay_seconds: int = 0
    caption_mode: str = CAPTION_DEFAULTS["caption_mode"]
    clean_filename: bool = False
    remove_texts: list[str] = []
    keep_extension: bool = False


class PreviewIn(BaseModel):
    filename: str
    clean_filename: bool = False
    remove_texts: list[str] = []
    keep_extension: bool = False


def _error(message: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        # Mongo returns naive datetimes that are really UTC.
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)

        return value.isoformat()

    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}

    if isinstance(value, list):
        return [_jsonable(item) for item in value]

    return value


def _route_out(route: dict[str, Any]) -> dict[str, Any]:
    route = dict(route)
    route.pop("source_destination_pairs", None)
    route.setdefault("stats", {})

    return _jsonable(route)


def _clean(body: RouteIn) -> dict[str, Any] | str:
    sources = _parse_chat_ids(body.sources)
    destinations = _parse_chat_ids(body.destinations)

    if not sources:
        return "Pick at least one source."

    if not destinations:
        return "Pick at least one destination."

    overlap = set(map(str, sources)) & set(map(str, destinations))

    if overlap:
        return "A chat cannot be both a source and a destination."

    caption_mode = (body.caption_mode or "").strip().lower()

    if caption_mode not in VALID_CAPTION_MODES:
        caption_mode = CAPTION_DEFAULTS["caption_mode"]

    return {
        "name": body.name.strip(),
        "sources": sources,
        "destinations": destinations,
        "delay_seconds": max(0, body.delay_seconds),
        "caption_mode": caption_mode,
        "clean_filename": body.clean_filename,
        "remove_texts": [text.strip() for text in body.remove_texts if text.strip()],
        "keep_extension": body.keep_extension,
    }


def create_router(
    config: Config,
    database: Database,
    chats: ChatDirectory,
    account: dict[str, Any],
) -> APIRouter:
    router = APIRouter()

    def guard(request: Request) -> JSONResponse | None:
        if not is_authenticated(request):
            return _error("Signed out. Reload the page to sign in again.", 401)

        return None

    # ---------- Pages ----------

    @router.get("/login", response_class=HTMLResponse)
    async def login_page(request: Request):
        if request.session.get("authenticated"):
            return RedirectResponse("/", status_code=303)

        return request.app.state.templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"error": None},
        )

    @router.post("/login")
    async def login(
        request: Request,
        username: str = Form(...),
        password: str = Form(...),
    ):
        if authenticate(request, username, password, config):
            return RedirectResponse("/", status_code=303)

        return request.app.state.templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"error": "Wrong username or password."},
            status_code=401,
        )

    @router.get("/", response_class=HTMLResponse)
    async def dashboard(request: Request):
        redirect = require_auth(request)

        if redirect:
            return redirect

        routes = await database.get_routes()

        return request.app.state.templates.TemplateResponse(
            request=request,
            name="dashboard.html",
            context={
                "boot": {
                    "routes": [_route_out(route) for route in routes],
                    "account": account,
                },
            },
        )

    @router.get("/logout")
    async def logout_route(request: Request):
        logout(request)

        return RedirectResponse("/login", status_code=303)

    # ---------- API ----------

    @router.get("/api/routes")
    async def api_routes(request: Request):
        if denied := guard(request):
            return denied

        routes = await database.get_routes()

        return {"routes": [_route_out(route) for route in routes]}

    @router.post("/api/routes")
    async def api_create(request: Request, body: RouteIn):
        if denied := guard(request):
            return denied

        data = _clean(body)

        if isinstance(data, str):
            return _error(data)

        try:
            route_id = await database.create_route(**data)
        except DuplicateKeyError:
            return _error(
                "Another route already sends one of these sources to the same destination."
            )

        return {"route": _route_out(await database.get_route(route_id))}

    @router.put("/api/routes/{route_id}")
    async def api_update(request: Request, route_id: str, body: RouteIn):
        if denied := guard(request):
            return denied

        route = await database.get_route(route_id)

        if route is None:
            return _error("This route no longer exists.", 404)

        data = _clean(body)

        if isinstance(data, str):
            return _error(data)

        try:
            await database.update_route(
                route_id=route_id,
                enabled=route["enabled"],
                **data,
            )
        except DuplicateKeyError:
            return _error(
                "Another route already sends one of these sources to the same destination."
            )

        return {"route": _route_out(await database.get_route(route_id))}

    @router.post("/api/routes/{route_id}/toggle")
    async def api_toggle(request: Request, route_id: str):
        if denied := guard(request):
            return denied

        route = await database.get_route(route_id)

        if route is None:
            return _error("This route no longer exists.", 404)

        await database.set_enabled(route_id, not route["enabled"])

        return {"route": _route_out(await database.get_route(route_id))}

    @router.delete("/api/routes/{route_id}")
    async def api_delete(request: Request, route_id: str):
        if denied := guard(request):
            return denied

        if await database.get_route(route_id) is None:
            return _error("This route no longer exists.", 404)

        await database.delete_route(route_id)

        return {"ok": True}

    @router.get("/api/activity")
    async def api_activity(request: Request):
        if denied := guard(request):
            return denied

        events = await database.get_activity()
        routes = await database.get_routes()

        return {
            "events": _jsonable(events),
            "stats": {route["_id"]: _jsonable(route.get("stats", {})) for route in routes},
        }

    @router.get("/api/chats")
    async def api_chats(request: Request, refresh: bool = False):
        if denied := guard(request):
            return denied

        try:
            return {"chats": await chats.list(refresh=refresh)}
        except Exception as e:
            return _error(f"Could not load chats from Telegram: {e}", 502)

    @router.get("/api/chats/{chat_id}/photo")
    async def api_chat_photo(request: Request, chat_id: int):
        if not is_authenticated(request):
            return Response(status_code=401)

        content = await chats.photo(chat_id)

        if content is None:
            return Response(status_code=404)

        return Response(
            content,
            media_type="image/jpeg",
            headers={"Cache-Control": "private, max-age=86400"},
        )

    @router.post("/api/caption-preview")
    async def api_preview(request: Request, body: PreviewIn):
        if denied := guard(request):
            return denied

        return {
            "caption": _build_filename_caption(
                body.filename,
                {
                    "clean_filename": body.clean_filename,
                    "remove_texts": body.remove_texts,
                    "keep_extension": body.keep_extension,
                },
            )
        }

    return router


def _parse_chat_ids(values: list[int | str]) -> list[int | str]:
    result: list[int | str] = []

    for value in values:
        item = str(value).strip()

        if not item:
            continue

        parsed: int | str = int(item) if item.lstrip("-").isdigit() else item

        if parsed not in result:
            result.append(parsed)

    return result
