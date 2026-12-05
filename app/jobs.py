"""Background jobs: copy a range of old messages, or edit captions in a range.

Jobs live in MongoDB so progress survives page reloads. A job that was
running when the app stopped is marked "interrupted" and can be resumed
from the message it reached.
"""

import asyncio
import html
import logging
from datetime import datetime, timezone
from typing import Any

from bson import ObjectId
from bson.errors import InvalidId
from pyrogram import Client
from pyrogram.enums import ChatMemberStatus, ChatType, ParseMode
from pyrogram.errors import FloodWait, MessageNotModified, RPCError

from .captions import build_caption, preview_text
from .chats import ChatDirectory
from .database import Database
from .links import parse_link

log = logging.getLogger("tg-forwarder")

BATCH = 100
MAX_RANGE = 20000
ACTIVE = ("queued", "running")


class JobError(ValueError):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


class JobRunner:
    def __init__(self, client: Client, database: Database, chats: ChatDirectory):
        self.client = client
        self.chats = chats
        self.jobs = database.db["jobs"]
        self.backups = database.db["caption_backups"]
        self.tasks: dict[str, asyncio.Task] = {}
        self.control: dict[str, str] = {}

    async def startup(self) -> None:
        await self.backups.create_index([("job_id", 1), ("message_id", 1)])
        await self.jobs.update_many(
            {"status": {"$in": list(ACTIVE)}},
            {"$set": {"status": "interrupted", "updated_at": _now()}},
        )

    async def shutdown(self) -> None:
        for task in self.tasks.values():
            task.cancel()

    # ---------- Lookups ----------

    async def resolve_range(self, first: str, last: str) -> dict[str, Any]:
        a = parse_link(first)
        b = parse_link(last)

        if str(a.chat).lower() != str(b.chat).lower():
            raise JobError("Both links must be from the same chat.")

        # Loading dialogs makes private chats (t.me/c/...) resolvable.
        try:
            await self.chats.list()
        except Exception:
            pass

        try:
            chat = await self.client.get_chat(a.chat)
        except RPCError as e:
            raise JobError(
                f"Can't open this chat ({e.ID or e}). Is your account a member?"
            ) from e

        lo, hi = sorted((a.message_id, b.message_id))

        if hi - lo + 1 > MAX_RANGE:
            raise JobError(
                f"That's {hi - lo + 1:,} messages. Split it into parts of up to {MAX_RANGE:,}."
            )

        return {
            "chat_id": chat.id,
            "chat_title": chat.title or chat.first_name or str(chat.id),
            "chat_type": chat.type.name.lower() if chat.type else "chat",
            "first_id": lo,
            "last_id": hi,
            "count": hi - lo + 1,
        }

    async def check_can_edit(self, chat_id: int) -> None:
        chat = await self.client.get_chat(chat_id)

        if chat.type != ChatType.CHANNEL:
            raise JobError(
                "Captions can only be changed in channels. In groups, admins can't edit other people's posts."
            )

        try:
            member = await self.client.get_chat_member(chat_id, "me")
        except RPCError as e:
            raise JobError(f"Can't check your rights in this channel ({e.ID or e}).") from e

        if member.status == ChatMemberStatus.OWNER:
            return

        privileges = member.privileges

        if member.status == ChatMemberStatus.ADMINISTRATOR and privileges and privileges.can_edit_messages:
            return

        raise JobError("Your account needs to be an admin with “Edit messages” rights in this channel.")

    async def preview(self, info: dict[str, Any], rules: dict[str, Any], limit: int = 6) -> list[dict[str, Any]]:
        samples = []
        cursor = info["first_id"]

        while cursor <= info["last_id"] and len(samples) < limit and cursor - info["first_id"] < 400:
            ids = list(range(cursor, min(cursor + 50, info["last_id"] + 1)))
            messages = await self._call(self.client.get_messages, info["chat_id"], ids)
            cursor = ids[-1] + 1

            for message in messages:
                if message.empty or not message.media:
                    continue

                after = preview_text(message, rules)
                samples.append(
                    {
                        "id": message.id,
                        "file_name": _file_name(message),
                        "before": message.caption or "",
                        "after": after,
                        "changed": after is not None,
                    }
                )

                if len(samples) >= limit:
                    break

        return samples

    # ---------- Job records ----------

    async def create(self, kind: str, data: dict[str, Any]) -> str:
        now = _now()
        doc = {
            "kind": kind,
            "status": "queued",
            "done": 0,
            "skipped": 0,
            "failed": 0,
            "errors": [],
            "created_at": now,
            "updated_at": now,
            **data,
        }
        result = await self.jobs.insert_one(doc)
        job_id = str(result.inserted_id)
        self._launch(job_id)

        return job_id

    async def get(self, job_id: str) -> dict[str, Any] | None:
        try:
            oid = ObjectId(job_id)
        except InvalidId:
            return None

        job = await self.jobs.find_one({"_id": oid})

        if job:
            job["_id"] = str(job["_id"])

        return job

    async def list(self, kind: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        query: dict[str, Any] = {"hidden": {"$ne": True}}

        if kind == "caption":
            query["kind"] = {"$in": ["caption", "restore"]}
        elif kind:
            query["kind"] = kind

        jobs = []

        async for job in self.jobs.find(query).sort("created_at", -1).limit(limit):
            job["_id"] = str(job["_id"])
            jobs.append(job)

        return jobs

    async def _set(self, job_id: str, **fields: Any) -> None:
        fields["updated_at"] = _now()
        await self.jobs.update_one({"_id": ObjectId(job_id)}, {"$set": fields})

    async def _count(self, job_id: str, field: str, next_id: int | None = None, error: str | None = None) -> None:
        update: dict[str, Any] = {
            "$inc": {field: 1},
            "$set": {"updated_at": _now(), "waiting_until": None},
        }

        if next_id is not None:
            update["$set"]["next_id"] = next_id

        if error:
            update["$push"] = {"errors": {"$each": [error], "$slice": -20}}

        await self.jobs.update_one({"_id": ObjectId(job_id)}, update)

    # ---------- Controls ----------

    async def pause(self, job_id: str) -> None:
        if job_id in self.tasks:
            self.control[job_id] = "pause"

    async def cancel(self, job_id: str) -> None:
        if job_id in self.tasks:
            self.control[job_id] = "cancel"
        else:
            await self._set(job_id, status="cancelled", finished_at=_now())

    async def resume(self, job_id: str) -> None:
        job = await self.get(job_id)

        if job and job["status"] in ("paused", "interrupted", "failed") and job_id not in self.tasks:
            await self._set(job_id, status="queued")
            self._launch(job_id)

    async def hide(self, job_id: str) -> None:
        await self._set(job_id, hidden=True)

    async def undo(self, job_id: str) -> str:
        job = await self.get(job_id)

        if not job or job["kind"] != "caption":
            raise JobError("Only caption changes can be undone.")

        if job_id in self.tasks:
            raise JobError("Stop this job before undoing it.")

        total = await self.backups.count_documents({"job_id": job_id})

        if not total:
            raise JobError("Nothing to undo: no captions were changed.")

        await self._set(job_id, undone=True)

        return await self.create(
            "restore",
            {
                "source_job": job_id,
                "chat_id": job["chat_id"],
                "chat_title": job["chat_title"],
                "first_id": job["first_id"],
                "last_id": job["last_id"],
                "total": total,
                "cursor": 0,
            },
        )

    # ---------- Running ----------

    def _launch(self, job_id: str) -> None:
        task = asyncio.create_task(self._run(job_id))
        self.tasks[job_id] = task
        task.add_done_callback(lambda _: (self.tasks.pop(job_id, None), self.control.pop(job_id, None)))

    async def _call(self, func, *args, job_id: str | None = None, **kwargs):
        for _ in range(6):
            try:
                return await func(*args, **kwargs)
            except FloodWait as e:
                wait = int(e.value) + 1
                log.warning("FloodWait %ss in job %s", wait, job_id)

                if job_id:
                    await self._set(
                        job_id,
                        waiting_until=datetime.fromtimestamp(
                            _now().timestamp() + wait, timezone.utc
                        ),
                    )

                await asyncio.sleep(wait)

        return await func(*args, **kwargs)

    async def _run(self, job_id: str) -> None:
        job = await self.get(job_id)

        if job is None:
            return

        await self._set(job_id, status="running", started_at=job.get("started_at") or _now())

        try:
            if job["kind"] == "restore":
                finished = await self._run_restore(job)
            else:
                finished = await self._run_range(job)

            if finished:
                await self._set(job_id, status="done", finished_at=_now(), waiting_until=None)

        except asyncio.CancelledError:
            raise

        except Exception as e:
            log.exception("Job %s failed", job_id)
            await self._set(job_id, status="failed", last_error=str(e) or e.__class__.__name__)

    def _stop_requested(self, job_id: str) -> str | None:
        return self.control.get(job_id)

    async def _handle_stop(self, job_id: str, signal: str) -> None:
        if signal == "pause":
            await self._set(job_id, status="paused", waiting_until=None)
        else:
            await self._set(job_id, status="cancelled", finished_at=_now(), waiting_until=None)

    async def _run_range(self, job: dict[str, Any]) -> bool:
        job_id = job["_id"]
        chat_id = job["chat_id"]
        cursor = job.get("next_id") or job["first_id"]
        last = job["last_id"]
        gap = max(0.0, float(job.get("gap_seconds", 1)))
        last_group = None

        while cursor <= last:
            ids = list(range(cursor, min(cursor + BATCH, last + 1)))
            messages = await self._call(self.client.get_messages, chat_id, ids, job_id=job_id)
            by_id = {m.id: m for m in messages if m and not m.empty}

            index = 0

            while index < len(ids):
                if signal := self._stop_requested(job_id):
                    await self._set(job_id, next_id=ids[index])
                    await self._handle_stop(job_id, signal)
                    return False

                message_id = ids[index]
                message = by_id.get(message_id)
                index += 1

                if message is None or message.service:
                    await self._count(job_id, "skipped", next_id=message_id + 1)
                    continue

                if job["kind"] == "copy":
                    if message.media_group_id and message.media_group_id == last_group:
                        # Already sent with the rest of its album.
                        await self._count(job_id, "skipped", next_id=message_id + 1)
                        continue

                    acted = await self._copy_one(job, message)

                    if message.media_group_id:
                        last_group = message.media_group_id

                else:
                    acted = await self._edit_one(job, message)

                if acted:
                    await asyncio.sleep(gap)

            cursor = ids[-1] + 1

        return True

    async def _copy_one(self, job: dict[str, Any], message) -> bool:
        job_id = job["_id"]

        if job.get("only_files") and not (message.video or message.document):
            await self._count(job_id, "skipped", next_id=message.id + 1)
            return False

        rules = job["rules"]
        errors = []

        for destination in job["destinations"]:
            try:
                if message.media_group_id:
                    await self._copy_album(job, message, destination)
                else:
                    new = build_caption(message, rules)

                    if new is None:
                        await self._call(
                            self.client.copy_message,
                            destination,
                            job["chat_id"],
                            message.id,
                            job_id=job_id,
                        )
                    else:
                        text, mode = new
                        await self._call(
                            self.client.copy_message,
                            destination,
                            job["chat_id"],
                            message.id,
                            caption=text,
                            parse_mode=mode,
                            job_id=job_id,
                        )

            except RPCError as e:
                errors.append(f"#{message.id} → {destination}: {e.ID or e}")

        if errors and len(errors) == len(job["destinations"]):
            await self._count(job_id, "failed", next_id=message.id + 1, error="; ".join(errors))
        else:
            await self._count(
                job_id,
                "done",
                next_id=message.id + 1,
                error="; ".join(errors) if errors else None,
            )

        return True

    async def _copy_album(self, job: dict[str, Any], message, destination) -> None:
        rules = job["rules"]
        group = await self._call(
            self.client.get_media_group, job["chat_id"], message.id, job_id=job["_id"]
        )

        if job.get("only_files") and not any(m.video or m.document for m in group):
            return

        captions = []

        for item in group:
            new = build_caption(item, rules)

            if new is None:
                captions.append(item.caption.html if item.caption else "")
            elif new[1] == ParseMode.HTML:
                captions.append(new[0])
            else:
                captions.append(html.escape(new[0], quote=False))

        await self._call(
            self.client.copy_media_group,
            destination,
            job["chat_id"],
            message.id,
            captions=captions,
            parse_mode=ParseMode.HTML,
            job_id=job["_id"],
        )

    async def _edit_one(self, job: dict[str, Any], message) -> bool:
        job_id = job["_id"]
        new = build_caption(message, job["rules"])

        if new is None:
            await self._count(job_id, "skipped", next_id=message.id + 1)
            return False

        text, mode = new

        await self.backups.update_one(
            {"job_id": job_id, "message_id": message.id},
            {
                "$setOnInsert": {
                    "job_id": job_id,
                    "chat_id": job["chat_id"],
                    "message_id": message.id,
                    "html": message.caption.html if message.caption else "",
                    "saved_at": _now(),
                }
            },
            upsert=True,
        )

        try:
            await self._call(
                self.client.edit_message_caption,
                job["chat_id"],
                message.id,
                text,
                parse_mode=mode,
                job_id=job_id,
            )
        except MessageNotModified:
            await self._count(job_id, "skipped", next_id=message.id + 1)
            return False
        except RPCError as e:
            await self._count(job_id, "failed", next_id=message.id + 1, error=f"#{message.id}: {e.ID or e}")
            return True

        await self._count(job_id, "done", next_id=message.id + 1)

        return True

    async def _run_restore(self, job: dict[str, Any]) -> bool:
        job_id = job["_id"]
        position = job.get("cursor", 0)

        cursor = (
            self.backups.find({"job_id": job["source_job"]})
            .sort("message_id", 1)
            .skip(position)
        )

        async for backup in cursor:
            if signal := self._stop_requested(job_id):
                await self._handle_stop(job_id, signal)
                return False

            try:
                await self._call(
                    self.client.edit_message_caption,
                    job["chat_id"],
                    backup["message_id"],
                    backup["html"],
                    parse_mode=ParseMode.HTML,
                    job_id=job_id,
                )
                field, error = "done", None
            except MessageNotModified:
                field, error = "skipped", None
            except RPCError as e:
                field, error = "failed", f"#{backup['message_id']}: {e.ID or e}"

            position += 1
            await self._count(job_id, field, error=error)
            await self._set(job_id, cursor=position)
            await asyncio.sleep(1)

        return True


def _file_name(message) -> str | None:
    for media in (message.document, message.video, message.audio):
        if media and getattr(media, "file_name", None):
            return media.file_name

    return None
