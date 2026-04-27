"""Unit tests for collection.py — mocks AppleRemindersClient."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import vobject

from radicale_storage_reminders.collection import Collection
from radicale_storage_reminders.client import UnsupportedOperationError
from radicale_storage_reminders.vtodo import inject_uid_into_notes


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def make_list(id="list-1", title="My List", color="#1BADF8"):
    return SimpleNamespace(id=id, title=title, color=color)


def make_reminder(
    id="rem-1",
    title="Test Reminder",
    notes=None,
    list_id="list-1",
    completed=False,
    priority=0,
    due_date=None,
    creation_date=None,
    modification_date=None,
):
    return SimpleNamespace(
        id=id,
        title=title,
        notes=notes,
        list_id=list_id,
        completed=completed,
        priority=priority,
        due_date=due_date,
        creation_date=creation_date,
        modification_date=modification_date,
    )


def make_mock_client(lists=None, reminders=None):
    client = MagicMock()
    client.get_lists.return_value = lists or []
    client.get_all_reminders.return_value = reminders or []
    client.get_reminders_in_list.side_effect = lambda lid: [
        r for r in (reminders or []) if r.list_id == lid
    ]
    return client


def make_vtodo_item(collection, uid="test-uid", title="Test", completed=False, due_date=None):
    """Build a minimal Radicale Item with a VTODO."""
    import pytz
    from radicale import item as radicale_item

    cal = vobject.iCalendar()
    todo = cal.add("vtodo")
    todo.add("uid").value = uid
    todo.add("summary").value = title
    todo.add("status").value = "COMPLETED" if completed else "NEEDS-ACTION"
    if due_date:
        todo.add("due").value = due_date.astimezone(pytz.UTC)
    return radicale_item.Item(collection=collection, href=f"{uid}.ics", vobject_item=cal)


@pytest.fixture
def list_col():
    client = make_mock_client(
        lists=[make_list()],
        reminders=[
            make_reminder(id="r1", notes=inject_uid_into_notes("uid-1", "notes")),
            make_reminder(id="r2", notes=inject_uid_into_notes("uid-2", "notes 2")),
        ],
    )
    client.get_list.return_value = make_list()
    return Collection(client, "user/list-1", list_id="list-1", list_obj=make_list())


@pytest.fixture
def principal_col():
    client = make_mock_client(lists=[make_list()])
    return Collection(client, "user")


# ---------------------------------------------------------------------------
# Path and properties
# ---------------------------------------------------------------------------

class TestProperties:
    def test_path(self, list_col):
        assert list_col.path == "user/list-1"

    def test_tag_vcalendar(self, list_col):
        assert list_col.tag == "VCALENDAR"

    def test_tag_principal_empty(self, principal_col):
        assert principal_col.tag == ""

    def test_etag_quoted(self, list_col):
        etag = list_col.etag
        assert etag.startswith('"') and etag.endswith('"')

    def test_etag_changes(self, list_col):
        etag1 = list_col.etag
        list_col._client.get_reminders_in_list.side_effect = lambda lid: [
            make_reminder(id="r1", notes=inject_uid_into_notes("uid-1", "changed"))
        ]
        etag2 = list_col.etag
        assert etag1 != etag2


# ---------------------------------------------------------------------------
# Metadata
# ---------------------------------------------------------------------------

class TestGetMeta:
    def test_vcalendar_tag(self, list_col):
        assert list_col.get_meta("tag") == "VCALENDAR"

    def test_displayname(self, list_col):
        assert list_col.get_meta("D:displayname") == "My List"

    def test_color(self, list_col):
        assert list_col.get_meta("ICAL:calendar-color") == "#1BADF8"

    def test_full_meta_dict(self, list_col):
        meta = list_col.get_meta()
        assert isinstance(meta, dict)
        assert "tag" in meta

    def test_principal_meta_empty(self, principal_col):
        meta = principal_col.get_meta()
        assert meta == {}

    def test_missing_key_returns_none(self, list_col):
        assert list_col.get_meta("nonexistent") is None


class TestSetMeta:
    def test_does_not_raise(self, list_col):
        list_col.set_meta({"D:displayname": "New Name"})


# ---------------------------------------------------------------------------
# get_all / get_multi
# ---------------------------------------------------------------------------

class TestGetAll:
    def test_returns_items(self, list_col):
        items = list(list_col.get_all())
        assert len(items) == 2

    def test_item_hrefs(self, list_col):
        hrefs = {item.href for item in list_col.get_all()}
        assert "uid-1.ics" in hrefs
        assert "uid-2.ics" in hrefs

    def test_principal_returns_empty(self, principal_col):
        assert list(principal_col.get_all()) == []


class TestGetMulti:
    def test_found_items(self, list_col):
        results = dict(list_col.get_multi(["uid-1.ics", "uid-2.ics"]))
        assert results["uid-1.ics"] is not None
        assert results["uid-2.ics"] is not None

    def test_missing_item_is_none(self, list_col):
        results = dict(list_col.get_multi(["missing.ics"]))
        assert results["missing.ics"] is None


# ---------------------------------------------------------------------------
# upload
# ---------------------------------------------------------------------------

class TestUpload:
    def test_creates_new_reminder(self, list_col):
        list_col._client.get_reminder_by_uid.return_value = None
        created = make_reminder(id="new-r", notes=inject_uid_into_notes("new-uid", ""))
        list_col._client.create_reminder.return_value = created
        list_col._client.get_reminder_by_uid.side_effect = [None, created]

        item = make_vtodo_item(list_col, uid="new-uid", title="New Task")
        new_item, old_item = list_col.upload("new-uid.ics", item)

        list_col._client.create_reminder.assert_called_once()
        assert old_item is None
        assert new_item is not None

    def test_updates_existing_reminder(self, list_col):
        existing = make_reminder(id="r1", notes=inject_uid_into_notes("uid-1", "old"))
        list_col._client.get_reminder_by_uid.side_effect = [existing, existing]
        list_col._client.update_reminder.return_value = existing

        item = make_vtodo_item(list_col, uid="uid-1", title="Updated Task")
        new_item, old_item = list_col.upload("uid-1.ics", item)

        list_col._client.update_reminder.assert_called_once()
        assert old_item is not None

    def test_raises_on_principal(self, principal_col):
        with pytest.raises(ValueError, match="principal"):
            principal_col.upload("x.ics", MagicMock())


# ---------------------------------------------------------------------------
# delete
# ---------------------------------------------------------------------------

class TestDelete:
    def test_delete_list_raises_unsupported(self, list_col):
        list_col._client.delete_list.side_effect = UnsupportedOperationError("no delete")
        with pytest.raises(ValueError, match="no delete"):
            list_col.delete(href=None)

    def test_delete_item_raises_unsupported(self, list_col):
        list_col._client.delete_reminder.side_effect = UnsupportedOperationError("no delete")
        with pytest.raises(ValueError, match="no delete"):
            list_col.delete(href="uid-1.ics")

    def test_delete_item_uid_extraction(self, list_col):
        list_col._client.delete_reminder.side_effect = UnsupportedOperationError("x")
        with pytest.raises(ValueError):
            list_col.delete(href="some-uid.ics")
        # Verify uid was extracted correctly (without .ics)
        list_col._client.delete_reminder.assert_called_once_with("list-1", "some-uid")
