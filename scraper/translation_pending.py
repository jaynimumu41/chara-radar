"""Private handoff of source-checked media candidates needing zh-TW copy."""

from __future__ import annotations

import hashlib
import json
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

PENDING_FILE = Path(__file__).resolve().parent / "logs" / "media-translation-pending.json"
PENDING_LIMIT = 39
BRANDS = {"chiikawa", "miffy", "pokemon"}
EVENT_FIELDS = (
    "id", "brand", "type", "country", "city", "title", "locationName",
    "startDate", "endDate", "needReservation", "hasLimitedGoods",
    "sourceType", "sourceTitle", "sourceUrl", "createdAt",
)
IDENTITY_FIELDS = (
    "brand", "type", "country", "city", "title", "locationName", "startDate",
    "endDate", "needReservation", "hasLimitedGoods", "sourceUrl",
)


def _has_article_url(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        url = urlsplit(value)
        return bool(
            url.scheme in {"http", "https"}
            and url.hostname
            and url.username is None
            and url.hostname != "news.google.com"
            and not (url.hostname in {"google.com", "www.google.com"} and url.path == "/search")
        )
    except ValueError:
        return False


def _stage_rows(today: str, events: list[dict]) -> list[dict]:
    rows: list[dict] = []
    seen: set[tuple] = set()
    for event in events:
        if (
            event.get("brand") not in BRANDS
            or event.get("sourceType") != "media"
            or event.get("createdAt") != today
            or not _has_article_url(event.get("sourceUrl"))
        ):
            continue
        row = {
            field: event[field]
            for field in EVENT_FIELDS
            if isinstance(event.get(field), (str, bool))
        }
        if not all(row.get(field) for field in ("id", "title", "sourceTitle")):
            continue
        identity = tuple(row.get(field, "") for field in IDENTITY_FIELDS)
        if identity in seen:
            continue
        seen.add(identity)
        rows.append(row)
        if len(rows) == PENDING_LIMIT:
            break
    return rows


def _marker(today: str, rows: list[dict], raw: bytes) -> str:
    digest = hashlib.sha256(raw).hexdigest()
    return f"media_translation_pending date={today} staged={len(rows)} cap={PENDING_LIMIT} digest={digest}"


def write_pending(today: str, events: list[dict], *, path: Path = PENDING_FILE) -> None:
    """Replace the most recent batch, including when no article needs translation."""
    rows = _stage_rows(today, events)
    raw = json.dumps({"date": today, "events": rows}, ensure_ascii=False, indent=2).encode("utf-8")
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(raw)
        temporary.replace(path)
    except OSError as exc:
        print(f"media_translation_pending date={today} write_failed={type(exc).__name__}")
        return
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
    print(_marker(today, rows, raw))


def read_pending(today: str, *, path: Path = PENDING_FILE) -> tuple[list[dict], str | None]:
    """Return current private rows and the marker expected in their scrape log."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return [], None
    batch = json.loads(raw)
    if not isinstance(batch, dict):
        raise ValueError("invalid media translation batch")
    if batch.get("date") != today:
        return [], None
    rows = batch.get("events")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("invalid media translation rows")
    if rows != _stage_rows(today, rows):
        raise ValueError("invalid media translation event data")
    return rows, _marker(today, rows, raw)
