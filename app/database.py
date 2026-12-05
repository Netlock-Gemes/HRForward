from datetime import datetime, timezone
from typing import Any

from bson import ObjectId
from bson.errors import InvalidId
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo import DESCENDING


# Defaults for routes created before caption settings existed.
CAPTION_DEFAULTS = {
    "caption_mode": "original",
    "clean_filename": False,
    "remove_texts": [],
    "keep_extension": False,
}

# Name of the old unique index that only covered "sources", which
# incorrectly blocked multiple routes from sharing the same source.
_LEGACY_SOURCES_INDEX = "sources_1"


def _build_source_destination_pairs(
    sources: list[int | str],
    destinations: list[int | str],
) -> list[str]:
    """Flatten sources/destinations into "source::destination" pairs.

    A unique multikey index on this single array field enforces that no
    two routes share an identical source -> destination pair, while still
    allowing the same source (or destination) to appear across routes.
    A compound index directly on ``sources``/``destinations`` isn't
    possible here since MongoDB doesn't allow indexing two array fields
    together ("parallel arrays") - both fields hold lists.
    """

    return sorted(
        {
            f"{source}::{destination}"
            for source in sources
            for destination in destinations
        }
    )


class Database:
    def __init__(self, uri: str, database_name: str):
        self.client = AsyncIOMotorClient(uri)
        self.db = self.client[database_name]
        self.routes = self.db["routes"]
        self.activity = self.db["activity"]

    async def connect(self) -> None:
        await self.client.admin.command("ping")

        # Backfill routes that predate source_destination_pairs so the
        # unique index below can be built without failing on documents
        # that are missing the field. No existing route data is changed
        # beyond adding this derived field.
        async for route in self.routes.find(
            {"source_destination_pairs": {"$exists": False}}
        ):
            await self.routes.update_one(
                {"_id": route["_id"]},
                {
                    "$set": {
                        "source_destination_pairs": (
                            _build_source_destination_pairs(
                                route.get("sources", []),
                                route.get("destinations", []),
                            )
                        ),
                    }
                },
            )

        # Replace the old sources-only unique index (which blocked any
        # two routes from sharing a source at all) with a uniqueness
        # constraint on each individual source -> destination pair.
        existing_indexes = await self.routes.index_information()

        if _LEGACY_SOURCES_INDEX in existing_indexes:
            await self.routes.drop_index(_LEGACY_SOURCES_INDEX)

        await self.routes.create_index(
            "source_destination_pairs",
            unique=True,
        )

        # Recent forwarding events for the dashboard's activity feed.
        # Capped, so it never grows past a fixed size.
        collections = await self.db.list_collection_names()

        if "activity" not in collections:
            await self.db.create_collection(
                "activity",
                capped=True,
                size=2 * 1024 * 1024,
                max=2000,
            )

    async def close(self) -> None:
        self.client.close()

    async def get_routes(self) -> list[dict[str, Any]]:
        cursor = self.routes.find().sort("created_at", 1)
        routes = []

        async for route in cursor:
            route["_id"] = str(route["_id"])

            # Support routes created before delay_seconds was added.
            route.setdefault("delay_seconds", 0)

            # Support routes created before caption settings were added.
            for key, value in CAPTION_DEFAULTS.items():
                route.setdefault(key, value)

            routes.append(route)

        return routes

    async def get_route(self, route_id: str) -> dict[str, Any] | None:
        try:
            oid = ObjectId(route_id)
        except InvalidId:
            return None

        route = await self.routes.find_one({"_id": oid})

        if route is None:
            return None

        route["_id"] = str(route["_id"])
        route.setdefault("delay_seconds", 0)

        for key, value in CAPTION_DEFAULTS.items():
            route.setdefault(key, value)

        return route

    async def get_routes_for_source(
        self,
        source_id: int,
        username: str | None = None,
    ) -> list[dict[str, Any]]:
        """Every enabled route that watches this source.

        Several routes may share a source (only identical
        source -> destination pairs are blocked), so all of them run.
        """

        keys: list[int | str] = [source_id]

        if username:
            keys += [username, f"@{username}"]

        routes = []

        async for route in self.routes.find(
            {"sources": {"$in": keys}, "enabled": True}
        ):
            route.setdefault("delay_seconds", 0)

            for key, value in CAPTION_DEFAULTS.items():
                route.setdefault(key, value)

            routes.append(route)

        return routes

    async def log_activity(
        self,
        route: dict[str, Any],
        source: int | str,
        destination: int | str,
        message_id: int,
        file_name: str | None,
        ok: bool,
        error: str | None = None,
    ) -> None:
        now = datetime.now(timezone.utc)

        await self.activity.insert_one(
            {
                "route_id": str(route["_id"]),
                "route_name": route.get("name", ""),
                "source": source,
                "destination": destination,
                "message_id": message_id,
                "file_name": file_name,
                "ok": ok,
                "error": error,
                "at": now,
            }
        )

        update: dict[str, Any] = {
            "$inc": {"stats.sent" if ok else "stats.failed": 1},
        }

        if ok:
            update["$set"] = {"stats.last_sent_at": now}
        else:
            update["$set"] = {
                "stats.last_error": error,
                "stats.last_error_at": now,
            }

        await self.routes.update_one({"_id": route["_id"]}, update)

    async def get_activity(self, limit: int = 60) -> list[dict[str, Any]]:
        events = []

        cursor = self.activity.find().sort("$natural", DESCENDING).limit(limit)

        async for event in cursor:
            event["_id"] = str(event["_id"])
            events.append(event)

        return events

    async def create_route(
        self,
        name: str,
        sources: list[int | str],
        destinations: list[int | str],
        delay_seconds: int,
        caption_mode: str = CAPTION_DEFAULTS["caption_mode"],
        clean_filename: bool = CAPTION_DEFAULTS["clean_filename"],
        remove_texts: list[str] = CAPTION_DEFAULTS["remove_texts"],
        keep_extension: bool = CAPTION_DEFAULTS["keep_extension"],
        caption_rules: dict[str, Any] | None = None,
    ) -> str:
        now = datetime.now(timezone.utc)

        document = {
            "name": name,
            "sources": sources,
            "destinations": destinations,
            "source_destination_pairs": _build_source_destination_pairs(
                sources,
                destinations,
            ),
            "delay_seconds": delay_seconds,
            "caption_mode": caption_mode,
            "clean_filename": clean_filename,
            "remove_texts": remove_texts,
            "keep_extension": keep_extension,
            "caption_rules": caption_rules,
            "enabled": True,
            "created_at": now,
            "updated_at": now,
        }

        result = await self.routes.insert_one(document)

        return str(result.inserted_id)

    async def update_route(
        self,
        route_id: str,
        name: str,
        sources: list[int | str],
        destinations: list[int | str],
        delay_seconds: int,
        enabled: bool,
        caption_mode: str = CAPTION_DEFAULTS["caption_mode"],
        clean_filename: bool = CAPTION_DEFAULTS["clean_filename"],
        remove_texts: list[str] = CAPTION_DEFAULTS["remove_texts"],
        keep_extension: bool = CAPTION_DEFAULTS["keep_extension"],
        caption_rules: dict[str, Any] | None = None,
    ) -> bool:
        result = await self.routes.update_one(
            {"_id": ObjectId(route_id)},
            {
                "$set": {
                    "name": name,
                    "sources": sources,
                    "destinations": destinations,
                    "source_destination_pairs": _build_source_destination_pairs(
                        sources,
                        destinations,
                    ),
                    "delay_seconds": delay_seconds,
                    "enabled": enabled,
                    "caption_mode": caption_mode,
                    "clean_filename": clean_filename,
                    "remove_texts": remove_texts,
                    "keep_extension": keep_extension,
                    "caption_rules": caption_rules,
                    "updated_at": datetime.now(timezone.utc),
                }
            },
        )

        return result.modified_count > 0

    async def set_enabled(self, route_id: str, enabled: bool) -> bool:
        result = await self.routes.update_one(
            {"_id": ObjectId(route_id)},
            {
                "$set": {
                    "enabled": enabled,
                    "updated_at": datetime.now(timezone.utc),
                }
            },
        )

        return result.matched_count > 0

    async def delete_route(
        self,
        route_id: str,
    ) -> bool:
        result = await self.routes.delete_one(
            {"_id": ObjectId(route_id)}
        )

        return result.deleted_count > 0