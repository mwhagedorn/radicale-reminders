"""Unit tests for vtodo.py — no apple_reminders or Radicale dependency needed."""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
import vobject

from radicale_storage_reminders.vtodo import (
    _APPLE_TO_CALDAV,
    _CALDAV_TO_APPLE,
    compute_etag,
    extract_uid_from_notes,
    inject_uid_into_notes,
    reminder_href,
    reminder_to_vtodo,
    vtodo_to_fields,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_reminder(
    id="abc-123",
    title="Test Reminder",
    notes=None,
    due_date=None,
    completed=False,
    priority=0,
    creation_date=None,
    modification_date=None,
):
    return SimpleNamespace(
        id=id,
        title=title,
        notes=notes,
        due_date=due_date,
        completed=completed,
        priority=priority,
        creation_date=creation_date,
        modification_date=modification_date,
    )


def parse_vtodo(text: str):
    cal = vobject.readOne(text)
    return cal.vtodo


# ---------------------------------------------------------------------------
# Sentinel tests
# ---------------------------------------------------------------------------

class TestSentinel:
    def test_extract_from_empty(self):
        uid, notes = extract_uid_from_notes(None)
        assert uid is None
        assert notes == ""

    def test_extract_no_sentinel(self):
        uid, notes = extract_uid_from_notes("just notes")
        assert uid is None
        assert notes == "just notes"

    def test_extract_with_sentinel(self):
        raw = "X-CALDAV-UID: my-uid-123\nsome notes"
        uid, notes = extract_uid_from_notes(raw)
        assert uid == "my-uid-123"
        assert notes == "some notes"

    def test_inject_fresh(self):
        result = inject_uid_into_notes("my-uid", "some notes")
        assert result.startswith("X-CALDAV-UID: my-uid\n")
        assert "some notes" in result

    def test_inject_strips_existing(self):
        existing = "X-CALDAV-UID: old-uid\nnotes"
        result = inject_uid_into_notes("new-uid", existing)
        assert "old-uid" not in result
        assert result.startswith("X-CALDAV-UID: new-uid\n")

    def test_roundtrip(self):
        uid = "round-trip-uid"
        notes = "hello world"
        injected = inject_uid_into_notes(uid, notes)
        out_uid, out_notes = extract_uid_from_notes(injected)
        assert out_uid == uid
        assert out_notes == notes


# ---------------------------------------------------------------------------
# Priority mapping tests
# ---------------------------------------------------------------------------

class TestPriorityMapping:
    def test_apple_to_caldav(self):
        assert _APPLE_TO_CALDAV[0] == 0   # none
        assert _APPLE_TO_CALDAV[1] == 1   # high
        assert _APPLE_TO_CALDAV[2] == 5   # medium
        assert _APPLE_TO_CALDAV[3] == 9   # low

    def test_caldav_to_apple_boundaries(self):
        assert _CALDAV_TO_APPLE[0] == 0   # none
        assert _CALDAV_TO_APPLE[1] == 1   # high
        assert _CALDAV_TO_APPLE[4] == 1   # still high
        assert _CALDAV_TO_APPLE[5] == 2   # medium
        assert _CALDAV_TO_APPLE[6] == 3   # low
        assert _CALDAV_TO_APPLE[9] == 3   # still low

    def test_roundtrip_none(self):
        apple = 0
        caldav = _APPLE_TO_CALDAV[apple]
        assert _CALDAV_TO_APPLE[caldav] == apple

    def test_roundtrip_high(self):
        apple = 1
        caldav = _APPLE_TO_CALDAV[apple]
        assert _CALDAV_TO_APPLE[caldav] == apple


# ---------------------------------------------------------------------------
# reminder_to_vtodo tests
# ---------------------------------------------------------------------------

class TestReminderToVtodo:
    def test_basic_fields(self):
        r = make_reminder(title="Buy milk")
        text = reminder_to_vtodo(r)
        todo = parse_vtodo(text)
        assert todo.summary.value == "Buy milk"

    def test_uid_from_id_when_no_sentinel(self):
        r = make_reminder(id="native-id-999", notes=None)
        text = reminder_to_vtodo(r)
        todo = parse_vtodo(text)
        assert todo.uid.value == "native-id-999"

    def test_uid_from_sentinel_takes_precedence(self):
        r = make_reminder(id="native-id", notes="X-CALDAV-UID: caldav-uid\nnotes here")
        text = reminder_to_vtodo(r)
        todo = parse_vtodo(text)
        assert todo.uid.value == "caldav-uid"

    def test_notes_sentinel_stripped_from_description(self):
        r = make_reminder(notes="X-CALDAV-UID: some-uid\nactual notes")
        text = reminder_to_vtodo(r)
        todo = parse_vtodo(text)
        assert todo.description.value == "actual notes"

    def test_no_description_when_notes_empty(self):
        r = make_reminder(notes=None)
        text = reminder_to_vtodo(r)
        todo = parse_vtodo(text)
        assert not hasattr(todo, "description")

    def test_status_needs_action(self):
        r = make_reminder(completed=False)
        todo = parse_vtodo(reminder_to_vtodo(r))
        assert todo.status.value == "NEEDS-ACTION"

    def test_status_completed(self):
        r = make_reminder(
            completed=True,
            modification_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )
        todo = parse_vtodo(reminder_to_vtodo(r))
        assert todo.status.value == "COMPLETED"
        assert hasattr(todo, "completed")

    def test_due_date_utc(self):
        due = datetime(2026, 6, 15, 9, 0, 0, tzinfo=timezone.utc)
        r = make_reminder(due_date=due)
        todo = parse_vtodo(reminder_to_vtodo(r))
        assert hasattr(todo, "due")
        assert todo.due.value.year == 2026

    def test_priority_high(self):
        r = make_reminder(priority=1)
        todo = parse_vtodo(reminder_to_vtodo(r))
        assert hasattr(todo, "priority")
        assert int(todo.priority.value) == 1

    def test_priority_none_omitted(self):
        r = make_reminder(priority=0)
        todo = parse_vtodo(reminder_to_vtodo(r))
        assert not hasattr(todo, "priority")


# ---------------------------------------------------------------------------
# vtodo_to_fields tests
# ---------------------------------------------------------------------------

def make_vobj(
    uid="test-uid",
    summary="Test",
    description=None,
    due=None,
    status="NEEDS-ACTION",
    priority=None,
):
    import pytz
    cal = vobject.iCalendar()
    todo = cal.add("vtodo")
    todo.add("uid").value = uid
    todo.add("summary").value = summary
    if description:
        todo.add("description").value = description
    if due:
        if due.tzinfo is None:
            due = due.replace(tzinfo=pytz.UTC)
        todo.add("due").value = due.astimezone(pytz.UTC)
    todo.add("status").value = status
    if priority is not None:
        todo.add("priority").value = str(priority)
    return cal


class TestVtodoToFields:
    def test_basic(self):
        vobj = make_vobj(uid="u1", summary="Task")
        fields = vtodo_to_fields(vobj)
        assert fields["uid"] == "u1"
        assert fields["title"] == "Task"

    def test_completed_status(self):
        vobj = make_vobj(status="COMPLETED")
        fields = vtodo_to_fields(vobj)
        assert fields["completed"] is True

    def test_needs_action_status(self):
        vobj = make_vobj(status="NEEDS-ACTION")
        fields = vtodo_to_fields(vobj)
        assert fields["completed"] is False

    def test_due_date_parsed(self):
        due = datetime(2026, 7, 4, 12, 0, 0, tzinfo=timezone.utc)
        vobj = make_vobj(due=due)
        fields = vtodo_to_fields(vobj)
        assert fields["due_date"] == due

    def test_priority_medium(self):
        vobj = make_vobj(priority=5)
        fields = vtodo_to_fields(vobj)
        assert fields["priority"] == 2  # Apple medium

    def test_description_sentinel_stripped(self):
        vobj = make_vobj(description="X-CALDAV-UID: some-uid\nreal notes")
        fields = vtodo_to_fields(vobj)
        assert "X-CALDAV-UID" not in fields["notes"]
        assert fields["notes"] == "real notes"

    def test_no_description(self):
        vobj = make_vobj()
        fields = vtodo_to_fields(vobj)
        assert fields["notes"] == ""


# ---------------------------------------------------------------------------
# reminder_href tests
# ---------------------------------------------------------------------------

class TestReminderHref:
    def test_uses_native_id_without_sentinel(self):
        r = make_reminder(id="native-123", notes=None)
        assert reminder_href(r) == "native-123.ics"

    def test_uses_caldav_uid_with_sentinel(self):
        r = make_reminder(id="native-123", notes="X-CALDAV-UID: caldav-uid\nnotes")
        assert reminder_href(r) == "caldav-uid.ics"


# ---------------------------------------------------------------------------
# compute_etag tests
# ---------------------------------------------------------------------------

class TestComputeEtag:
    def test_empty_list(self):
        etag = compute_etag([])
        assert etag.startswith('"') and etag.endswith('"')

    def test_stable(self):
        r = make_reminder(id="x", modification_date=datetime(2026, 1, 1))
        assert compute_etag([r]) == compute_etag([r])

    def test_changes_on_modification(self):
        r1 = make_reminder(id="x", modification_date=datetime(2026, 1, 1))
        r2 = make_reminder(id="x", modification_date=datetime(2026, 1, 2))
        assert compute_etag([r1]) != compute_etag([r2])

    def test_order_independent(self):
        r1 = make_reminder(id="a", modification_date=datetime(2026, 1, 1))
        r2 = make_reminder(id="b", modification_date=datetime(2026, 1, 2))
        assert compute_etag([r1, r2]) == compute_etag([r2, r1])
