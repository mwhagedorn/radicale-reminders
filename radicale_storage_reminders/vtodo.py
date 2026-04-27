"""
Conversion between Apple Reminders dataclasses and VTODO iCalendar text.

UID-in-notes sentinel
---------------------
Because the apple-reminders FFI lacks a general update operation, updates
are implemented as delete-then-recreate, which changes the native reminder
ID.  To preserve CalDAV identity across updates, the CalDAV UID is stored
as the first line of the reminder's notes field:

    X-CALDAV-UID: <uid>\n<rest of notes>

The read path strips this prefix before exposing notes to CalDAV clients.
The write path preserves or injects it on every create/update.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

import pytz
import vobject

_SENTINEL_RE = re.compile(r"^X-CALDAV-UID: ([^\n]+)\n?", re.MULTILINE)
_SENTINEL_PREFIX = "X-CALDAV-UID: "

# Priority mappings
_APPLE_TO_CALDAV: dict[int, int] = {0: 0, 1: 1, 2: 5, 3: 9}
_CALDAV_TO_APPLE: dict[int, int] = {
    0: 0,
    1: 1, 2: 1, 3: 1, 4: 1,  # high
    5: 2,                       # medium
    6: 3, 7: 3, 8: 3, 9: 3,   # low
}


# ---------------------------------------------------------------------------
# Sentinel helpers
# ---------------------------------------------------------------------------

def extract_uid_from_notes(raw_notes: Optional[str]) -> tuple[Optional[str], str]:
    """Return (caldav_uid_or_None, cleaned_notes)."""
    if not raw_notes:
        return None, ""
    m = _SENTINEL_RE.match(raw_notes)
    if m:
        uid = m.group(1).strip()
        cleaned = raw_notes[m.end():]
        return uid, cleaned
    return None, raw_notes


def inject_uid_into_notes(uid: str, notes: Optional[str]) -> str:
    """Prefix notes with the UID sentinel, stripping any existing sentinel."""
    _, cleaned = extract_uid_from_notes(notes)
    return f"{_SENTINEL_PREFIX}{uid}\n{cleaned}"


# ---------------------------------------------------------------------------
# reminder → VTODO
# ---------------------------------------------------------------------------

def _to_utc_dt(dt: Optional[datetime]) -> Optional[datetime]:
    """Convert a datetime to a pytz.UTC datetime (required by vobject)."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(pytz.UTC)


def reminder_to_vtodo(reminder: Any) -> str:
    """
    Convert an apple_reminders Reminder dataclass to a VCALENDAR/VTODO string.

    The reminder must expose at least:
        .id, .title, .notes, .due_date, .completed,
        .priority, .modification_date, .creation_date
    """
    uid, notes = extract_uid_from_notes(getattr(reminder, "notes", None))
    if not uid:
        uid = str(reminder.id)

    cal = vobject.iCalendar()
    todo = cal.add("vtodo")

    todo.add("uid").value = uid
    todo.add("summary").value = reminder.title or ""

    if notes:
        todo.add("description").value = notes

    due = _to_utc_dt(getattr(reminder, "due_date", None))
    if due is not None:
        todo.add("due").value = due

    completed = getattr(reminder, "completed", False)
    todo.add("status").value = "COMPLETED" if completed else "NEEDS-ACTION"
    if completed:
        mod = _to_utc_dt(getattr(reminder, "modification_date", None))
        if mod is None:
            mod = datetime.now(pytz.UTC)
        todo.add("completed").value = mod

    priority = getattr(reminder, "priority", 0) or 0
    caldav_priority = _APPLE_TO_CALDAV.get(priority, 0)
    if caldav_priority:
        todo.add("priority").value = str(caldav_priority)

    created = _to_utc_dt(getattr(reminder, "creation_date", None))
    if created is not None:
        todo.add("created").value = created

    mod = _to_utc_dt(getattr(reminder, "modification_date", None))
    if mod is not None:
        todo.add("last-modified").value = mod

    return cal.serialize()


def reminder_href(reminder: Any) -> str:
    """Return the CalDAV href (filename) for a reminder."""
    uid, _ = extract_uid_from_notes(getattr(reminder, "notes", None))
    return f"{uid or reminder.id}.ics"


# ---------------------------------------------------------------------------
# VTODO → fields dict
# ---------------------------------------------------------------------------

def vtodo_to_fields(vobj_item: Any) -> dict:
    """
    Extract Reminder fields from a vobject VCALENDAR object containing a VTODO.

    Returns a dict with keys:
        uid, title, notes, due_date, completed, priority
    """
    try:
        todo = vobj_item.vtodo
    except AttributeError:
        try:
            todo = list(vobj_item.vtodo_list)[0]
        except (AttributeError, IndexError) as exc:
            raise ValueError("No VTODO component found") from exc

    uid = todo.uid.value if hasattr(todo, "uid") else str(uuid.uuid4())
    title = todo.summary.value if hasattr(todo, "summary") else ""

    raw_notes = todo.description.value if hasattr(todo, "description") else ""
    # Strip any stale sentinel (we'll re-inject at write time)
    _, notes = extract_uid_from_notes(raw_notes)

    due_date = None
    if hasattr(todo, "due"):
        due_val = todo.due.value
        if isinstance(due_val, datetime):
            due_date = due_val if due_val.tzinfo else due_val.replace(tzinfo=timezone.utc)
        else:
            # DATE only — treat as midnight UTC
            due_date = datetime(due_val.year, due_val.month, due_val.day, tzinfo=timezone.utc)

    completed = False
    if hasattr(todo, "status"):
        completed = todo.status.value.upper() == "COMPLETED"

    caldav_priority = 0
    if hasattr(todo, "priority"):
        try:
            caldav_priority = int(todo.priority.value)
        except (ValueError, TypeError):
            caldav_priority = 0
    apple_priority = _CALDAV_TO_APPLE.get(caldav_priority, 0)

    return {
        "uid": uid,
        "title": title,
        "notes": notes,
        "due_date": due_date,
        "completed": completed,
        "priority": apple_priority,
    }


# ---------------------------------------------------------------------------
# ETag helper
# ---------------------------------------------------------------------------

def compute_etag(reminders: list[Any]) -> str:
    """Compute a quoted ETag from a list of reminders."""
    parts = sorted(
        f"{r.id}:{getattr(r, 'modification_date', '')}" for r in reminders
    )
    digest = hashlib.sha256("".join(parts).encode()).hexdigest()
    return f'"{digest}"'
