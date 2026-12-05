import asyncio
import logging

from pyrogram import Client, filters
from pyrogram.errors import FloodWait, RPCError

from .captions import _get_message_filename, build_caption, route_rules
from .config import Config
from .database import Database


log = logging.getLogger("tg-forwarder")

MAX_RETRIES = 3
RETRY_BACKOFF_SECONDS = 5


def _build_caption(message, route):
    """New caption for a routed message: (text, parse_mode), or None to keep it."""

    return build_caption(message, route_rules(route))


async def _copy_with_retry(
    message,
    destination_id,
    caption: tuple | None = None,
) -> tuple[bool, str | None]:
    last_error: str | None = None

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            if caption is None:
                await message.copy(destination_id)
            else:
                text, parse_mode = caption
                await message.copy(
                    destination_id,
                    caption=text,
                    parse_mode=parse_mode,
                )

            log.info(
                "Copied message %s from %s -> %s",
                message.id,
                message.chat.id,
                destination_id,
            )

            return True, None

        except FloodWait as e:
            log.warning(
                "FloodWait: sleeping %ss (attempt %s/%s) for destination %s",
                e.value,
                attempt,
                MAX_RETRIES,
                destination_id,
            )

            await asyncio.sleep(e.value)

        except RPCError as e:
            last_error = str(e)

            log.error(
                "RPC error on attempt %s/%s for message %s -> %s: %s",
                attempt,
                MAX_RETRIES,
                message.id,
                destination_id,
                e,
            )

            if attempt < MAX_RETRIES:
                await asyncio.sleep(RETRY_BACKOFF_SECONDS * attempt)

        except Exception as e:
            log.exception(
                "Unexpected error copying message %s -> %s",
                message.id,
                destination_id,
            )

            return False, str(e) or e.__class__.__name__

    log.error(
        "Giving up on message %s -> %s after %s attempts",
        message.id,
        destination_id,
        MAX_RETRIES,
    )

    return False, last_error or "Gave up after retries"


async def _forward_message(
    message,
    destinations,
    delay_seconds: int,
    route,
    database: Database,
) -> None:
    if delay_seconds > 0:
        log.info(
            "Message %s: waiting %s second(s) before forwarding",
            message.id,
            delay_seconds,
        )

        await asyncio.sleep(delay_seconds)

    # Caption is generated once per message, not once per destination.
    caption = _build_caption(message, route)

    tasks = [
        _copy_with_retry(
            message,
            destination_id,
            caption,
        )
        for destination_id in destinations
    ]

    results = await asyncio.gather(
        *tasks,
        return_exceptions=True,
    )

    file_name = _get_message_filename(message)
    successful = 0

    for destination_id, result in zip(destinations, results):
        if isinstance(result, BaseException):
            ok, error = False, str(result) or result.__class__.__name__
        else:
            ok, error = result

        successful += ok

        try:
            await database.log_activity(
                route,
                message.chat.id,
                destination_id,
                message.id,
                file_name,
                ok,
                error,
            )
        except Exception:
            log.exception("Could not record activity")

    failed = len(results) - successful

    if failed:
        log.warning(
            "Message %s: %s succeeded, %s failed",
            message.id,
            successful,
            failed,
        )
    else:
        log.info(
            "Message %s forwarded successfully to all %s destination(s)",
            message.id,
            successful,
        )


def build_client(
    config: Config,
    database: Database,
) -> Client:
    app = Client(
        "forwarder",
        api_id=config.api_id,
        api_hash=config.api_hash,
        session_string=config.session_string,
        in_memory=True,
    )

    @app.on_message(filters.video | filters.document)
    async def _on_message(
        client,
        message,
    ):
        if not message.chat:
            return

        source_id = message.chat.id

        routes = await database.get_routes_for_source(
            source_id,
            message.chat.username,
        )

        for route in routes:
            destinations = route["destinations"]
            delay_seconds = route.get(
                "delay_seconds",
                0,
            )

            log.info(
                "Message %s from source %s matched route '%s' (delay: %ss)",
                message.id,
                source_id,
                route["name"],
                delay_seconds,
            )

            # Each incoming message gets its own independent
            # forwarding task and timer.
            asyncio.create_task(
                _forward_message(
                    message,
                    destinations,
                    delay_seconds,
                    route,
                    database,
                )
            )

    return app
