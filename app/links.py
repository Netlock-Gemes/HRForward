"""Parse Telegram message links.

Accepted forms:
    https://t.me/c/1234567890/45          (private channel/group)
    https://t.me/c/1234567890/7/45        (topic in a group)
    https://t.me/username/45
    t.me/username/45?single
"""

import re
from dataclasses import dataclass

_LINK = re.compile(
    r"^(?:https?://)?(?:www\.)?(?:t|telegram)\.(?:me|dog)/(?P<path>[^?#]+)",
    re.IGNORECASE,
)


class LinkError(ValueError):
    pass


@dataclass(frozen=True)
class MessageLink:
    chat: int | str
    message_id: int


def parse_link(value: str) -> MessageLink:
    value = (value or "").strip()
    match = _LINK.match(value)

    if not match:
        raise LinkError(f"“{value[:60]}” is not a Telegram message link.")

    parts = [part for part in match.group("path").split("/") if part]

    if len(parts) < 2 or not parts[-1].isdigit():
        raise LinkError("The link has no message number at the end.")

    message_id = int(parts[-1])

    if parts[0] == "c":
        if len(parts) < 3 or not parts[1].isdigit():
            raise LinkError("This private link is missing the chat number.")

        return MessageLink(int(f"-100{parts[1]}"), message_id)

    if parts[0] in ("s", "joinchat", "+") or parts[0].startswith("+"):
        raise LinkError("That is an invite or story link, not a message link.")

    return MessageLink(parts[0], message_id)
