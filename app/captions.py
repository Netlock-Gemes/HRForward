"""Caption rules shared by range copies and caption edits.

rules = {
    "base": "caption" | "filename" | "none",
    "remove_texts": [...],        # case-insensitive
    "regex_find": "", "regex_replace": "", "regex_ignore_case": True,
    "prefix": "", "suffix": "",
    "clean_filename": bool, "keep_extension": bool,   # base == filename
}
"""

import html
import re
from typing import Any

from pyrogram.enums import ParseMode

from .forwarder import (
    _build_filename_caption,
    _get_message_filename,
    _strip_text_case_insensitive,
)

CAPTION_LIMIT = 1024


class RuleError(ValueError):
    pass


def normalize_rules(raw: dict[str, Any]) -> dict[str, Any]:
    base = raw.get("base", "caption")

    if base not in ("caption", "filename", "none"):
        base = "caption"

    rules = {
        "base": base,
        "remove_texts": [t for t in (raw.get("remove_texts") or []) if str(t).strip()],
        "regex_find": raw.get("regex_find") or "",
        "regex_replace": raw.get("regex_replace") or "",
        "regex_ignore_case": bool(raw.get("regex_ignore_case", True)),
        "prefix": raw.get("prefix") or "",
        "suffix": raw.get("suffix") or "",
        "clean_filename": bool(raw.get("clean_filename")),
        "keep_extension": bool(raw.get("keep_extension")),
    }

    if rules["regex_find"]:
        try:
            re.compile(rules["regex_find"])
        except re.error as e:
            raise RuleError(f"The pattern doesn't work: {e}") from e

    return rules


def rules_change_anything(rules: dict[str, Any]) -> bool:
    return bool(
        rules["base"] != "caption"
        or rules["remove_texts"]
        or rules["regex_find"]
        or rules["prefix"]
        or rules["suffix"]
    )


def _tidy(text: str) -> str:
    lines = [" ".join(line.split()) for line in text.split("\n")]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text)

    return text.strip()


def _apply_text_edits(text: str, rules: dict[str, Any]) -> str:
    for remove in rules["remove_texts"]:
        text = _strip_text_case_insensitive(text, remove)

    if rules["regex_find"]:
        flags = re.IGNORECASE if rules["regex_ignore_case"] else 0
        text = re.sub(rules["regex_find"], rules["regex_replace"], text, flags=flags)

    return _tidy(text)


def build_caption(message, rules: dict[str, Any]) -> tuple[str, ParseMode] | None:
    """New caption for a media message, or None when it stays as it is."""

    if not message.media:
        return None

    old = message.caption or ""
    base = rules["base"]

    if base == "none":
        return ("", ParseMode.DISABLED) if old else None

    if base == "filename":
        filename = _get_message_filename(message)

        if not filename:
            return None

        text = _build_filename_caption(
            filename,
            {
                "clean_filename": rules["clean_filename"],
                "keep_extension": rules["keep_extension"],
                "remove_texts": rules["remove_texts"],
            },
        )
        text = _apply_text_edits(text, {**rules, "remove_texts": []})

    elif not rules["remove_texts"] and not rules["regex_find"]:
        # Only adding text: keep the old caption's formatting.
        if not rules["prefix"] and not rules["suffix"]:
            return None

        old_html = old.html if old else ""
        new_html = (
            html.escape(rules["prefix"], quote=False)
            + old_html
            + html.escape(rules["suffix"], quote=False)
        )

        if not old:
            new_html = new_html.strip()

        return new_html, ParseMode.HTML

    else:
        text = _apply_text_edits(old, rules)

    text = f"{rules['prefix']}{text}{rules['suffix']}"[:CAPTION_LIMIT]

    if text == old:
        return None

    return text, ParseMode.DISABLED


def preview_text(message, rules: dict[str, Any]) -> str | None:
    """Plain-text version of the new caption, for showing in the dashboard."""

    result = build_caption(message, rules)

    if result is None:
        return None

    text, mode = result

    if mode == ParseMode.HTML:
        old = message.caption or ""
        return f"{rules['prefix']}{old}{rules['suffix']}"

    return text
