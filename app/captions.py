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

import os

from pyrogram.enums import ParseMode

CAPTION_LIMIT = 1024


def _get_message_filename(message) -> str | None:
    if message.document and message.document.file_name:
        return message.document.file_name

    if message.video and message.video.file_name:
        return message.video.file_name

    return None


def _strip_text_case_insensitive(text: str, remove_text: str) -> str:
    if not remove_text:
        return text

    lower_text = text.lower()
    lower_remove = remove_text.lower()

    pieces = []
    start = 0
    index = lower_text.find(lower_remove, start)

    while index != -1:
        pieces.append(text[start:index])
        start = index + len(remove_text)
        index = lower_text.find(lower_remove, start)

    pieces.append(text[start:])

    return "".join(pieces)


def _clean_filename_text(text: str) -> str:
    # Replace separators with spaces, then collapse/trim whitespace.
    # Hyphens and other meaningful characters are left untouched.
    cleaned = text.replace(".", " ").replace("_", " ")
    return " ".join(cleaned.split())


def _strip_extension(text: str, original_extension: str) -> str:
    if not original_extension:
        return text

    extension_no_dot = original_extension[1:]
    lower_text = text.lower()

    if extension_no_dot and lower_text.endswith(extension_no_dot.lower()):
        # Cleaning may have already turned the leading "." into a space
        # (or removed it), so match on the extension text itself and trim
        # any leftover separator.
        text = text[: len(text) - len(extension_no_dot)]

        return text.rstrip(" .")

    if lower_text.endswith(original_extension.lower()):
        return text[: len(text) - len(original_extension)]

    return text


def _build_filename_caption(filename: str, route) -> str:
    remove_texts = route.get("remove_texts")
    if remove_texts is None:
        remove_texts = [route.get("remove_text", "")]

    remove_texts = [text for text in remove_texts if text]
    clean_filename = route.get("clean_filename", False)
    keep_extension = route.get("keep_extension", False)

    stem, extension = os.path.splitext(filename)

    for remove_text in remove_texts:
        stem = _strip_text_case_insensitive(stem, remove_text)

    if clean_filename:
        stem = _clean_filename_text(stem)

    if keep_extension:
        return f"{stem.strip()}{extension}"

    return stem.strip()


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


_MODE_TO_BASE = {"original": "caption", "filename": "filename", "none": "none"}
BASE_TO_MODE = {base: mode for mode, base in _MODE_TO_BASE.items()}


def route_rules(route: dict[str, Any]) -> dict[str, Any]:
    """Caption rules of a route. Routes saved before full rules existed
    only had caption_mode + filename options; remove_texts then only
    applied to file names, so it is dropped for the other modes."""

    if route.get("caption_rules"):
        return normalize_rules(route["caption_rules"])

    base = _MODE_TO_BASE.get(route.get("caption_mode", "original"), "caption")

    return normalize_rules(
        {
            "base": base,
            "remove_texts": route.get("remove_texts") or [] if base == "filename" else [],
            "clean_filename": route.get("clean_filename", False),
            "keep_extension": route.get("keep_extension", False),
        }
    )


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
