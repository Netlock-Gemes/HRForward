from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from .auth import authenticate, is_authenticated, logout, require_auth
from types import SimpleNamespace

from pyrogram.types.messages_and_media.message import Str

from .captions import (
    BASE_TO_MODE,
    RuleError,
    normalize_rules,
    preview_text,
    route_rules,
    rules_change_anything,
)
from .chats import ChatDirectory
from .config import Config
from .database import CAPTION_DEFAULTS, Database
from .jobs import JobError, JobRunner
from .links import LinkError

VALID_CAPTION_MODES = {"original", "filename", "none"}


class CaptionRulesIn(BaseModel):
    base: str = "caption"
    remove_texts: list[str] = []
    regex_find: str = ""
    regex_replace: str = ""
    regex_ignore_case: bool = True
    prefix: str = ""
    suffix: str = ""
    clean_filename: bool = False
    keep_extension: bool = False


class RouteIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    sources: list[int | str]
    destinations: list[int | str]
    delay_seconds: int = 0
    caption_mode: str = CAPTION_DEFAULTS["caption_mode"]
    clean_filename: bool = False
    remove_texts: list[str] = []
    keep_extension: bool = False
    rules: CaptionRulesIn | None = None


class PreviewIn(BaseModel):
    filename: str = ""
    caption: str = ""
    rules: CaptionRulesIn


class RangeIn(BaseModel):
    first: str
    last: str


class CopyJobIn(RangeIn):
    destinations: list[int | str]
    only_files: bool = False
    gap_seconds: float = 2
    rules: CaptionRulesIn = CaptionRulesIn()


class CaptionJobIn(RangeIn):
    rules: CaptionRulesIn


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
    route["caption_rules"] = route_rules(route)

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

    if body.rules is not None:
        try:
            rules = normalize_rules(body.rules.model_dump())
        except RuleError as e:
            return str(e)
    else:
        rules = route_rules(
            {
                "caption_mode": body.caption_mode,
                "clean_filename": body.clean_filename,
                "remove_texts": body.remove_texts,
                "keep_extension": body.keep_extension,
            }
        )

    # Old fields are kept in step so an older build still reads the route.
    return {
        "name": body.name.strip(),
        "sources": sources,
        "destinations": destinations,
        "delay_seconds": max(0, body.delay_seconds),
        "caption_mode": BASE_TO_MODE[rules["base"]],
        "clean_filename": rules["clean_filename"],
        "remove_texts": rules["remove_texts"],
        "keep_extension": rules["keep_extension"],
        "caption_rules": rules,
    }


def create_router(
    config: Config,
    database: Database,
    chats: ChatDirectory,
    account: dict[str, Any],
    jobs: JobRunner,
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

    async def _page(request: Request, page: str):
        redirect = require_auth(request)

        if redirect:
            return redirect

        routes = await database.get_routes() if page == "routes" else []

        return request.app.state.templates.TemplateResponse(
            request=request,
            name="dashboard.html",
            context={
                "page": page,
                "boot": {
                    "page": page,
                    "routes": [_route_out(route) for route in routes],
                    "account": account,
                },
            },
        )

    @router.get("/", response_class=HTMLResponse)
    async def dashboard(request: Request):
        return await _page(request, "routes")

    @router.get("/copy", response_class=HTMLResponse)
    async def copy_page(request: Request):
        return await _page(request, "copy")

    @router.get("/captions", response_class=HTMLResponse)
    async def captions_page(request: Request):
        return await _page(request, "captions")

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

        try:
            rules = normalize_rules(body.rules.model_dump())
        except RuleError as e:
            return _error(str(e))

        message = SimpleNamespace(
            media=True,
            caption=Str(body.caption).init([]) if body.caption else None,
            document=SimpleNamespace(file_name=body.filename or None),
            video=None,
        )
        after = preview_text(message, rules)

        return {"changed": after is not None, "caption": after if after is not None else body.caption}

    # ---------- Jobs: copy a range / edit captions ----------

    async def _resolve(body: RangeIn) -> dict[str, Any]:
        try:
            return await jobs.resolve_range(body.first, body.last)
        except (LinkError, JobError) as e:
            raise _Fail(str(e))

    def _rules(raw: CaptionRulesIn) -> dict[str, Any]:
        try:
            return normalize_rules(raw.model_dump())
        except RuleError as e:
            raise _Fail(str(e))

    @router.post("/api/range")
    async def api_range(request: Request, body: RangeIn, edit: bool = False):
        if denied := guard(request):
            return denied

        try:
            info = await _resolve(body)
            info["can_edit"] = None

            if edit:
                try:
                    await jobs.check_can_edit(info["chat_id"])
                    info["can_edit"] = True
                except JobError as e:
                    info["can_edit"] = False
                    info["edit_error"] = str(e)

            return {"range": info}
        except _Fail as e:
            return _error(str(e))

    @router.post("/api/range/preview")
    async def api_range_preview(request: Request, body: CaptionJobIn):
        if denied := guard(request):
            return denied

        try:
            info = await _resolve(body)
            samples = await jobs.preview(info, _rules(body.rules))
        except _Fail as e:
            return _error(str(e))
        except Exception as e:
            return _error(f"Could not read messages: {e}", 502)

        return {"range": info, "samples": samples}

    @router.post("/api/jobs/copy")
    async def api_copy_job(request: Request, body: CopyJobIn):
        if denied := guard(request):
            return denied

        destinations = _parse_chat_ids(body.destinations)

        if not destinations:
            return _error("Pick at least one channel under To.")

        try:
            info = await _resolve(body)
            rules = _rules(body.rules)
        except _Fail as e:
            return _error(str(e))

        if info["chat_id"] in destinations:
            return _error("The chat you copy from can't also be a destination.")

        job_id = await jobs.create(
            "copy",
            {
                **info,
                "total": info["count"],
                "destinations": destinations,
                "only_files": body.only_files,
                "gap_seconds": min(max(body.gap_seconds, 0.5), 60),
                "rules": rules,
            },
        )

        return {"job": _jsonable(await jobs.get(job_id))}

    @router.post("/api/jobs/caption")
    async def api_caption_job(request: Request, body: CaptionJobIn):
        if denied := guard(request):
            return denied

        try:
            info = await _resolve(body)
            rules = _rules(body.rules)
        except _Fail as e:
            return _error(str(e))

        if not rules_change_anything(rules):
            return _error("Nothing would change. Pick a new caption source or add a change.")

        try:
            await jobs.check_can_edit(info["chat_id"])
        except JobError as e:
            return _error(str(e))

        job_id = await jobs.create(
            "caption",
            {**info, "total": info["count"], "gap_seconds": 1, "rules": rules},
        )

        return {"job": _jsonable(await jobs.get(job_id))}

    @router.get("/api/jobs")
    async def api_jobs(request: Request, kind: str | None = None):
        if denied := guard(request):
            return denied

        return {"jobs": _jsonable(await jobs.list(kind))}

    @router.post("/api/jobs/{job_id}/{action}")
    async def api_job_action(request: Request, job_id: str, action: str):
        if denied := guard(request):
            return denied

        if await jobs.get(job_id) is None:
            return _error("This job no longer exists.", 404)

        try:
            if action == "pause":
                await jobs.pause(job_id)
            elif action == "resume":
                await jobs.resume(job_id)
            elif action == "cancel":
                await jobs.cancel(job_id)
            elif action == "hide":
                await jobs.hide(job_id)
            elif action == "undo":
                new_id = await jobs.undo(job_id)
                return {"job": _jsonable(await jobs.get(new_id))}
            else:
                return _error("Unknown action.", 404)
        except JobError as e:
            return _error(str(e))

        return {"job": _jsonable(await jobs.get(job_id))}

    return router


class _Fail(Exception):
    pass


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
