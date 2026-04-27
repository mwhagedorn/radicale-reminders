"""Unit tests for client.py — mocks apple_reminders.Client."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from radicale_storage_reminders.client import AppleRemindersClient, UnsupportedOperationError
from radicale_storage_reminders.vtodo import inject_uid_into_notes


def make_list(id="list-1", title="My List", color="#FF0000"):
    return SimpleNamespace(id=id, title=title, color=color)


def make_reminder(
    id="rem-1",
    title="Test",
    notes=None,
    list_id="list-1",
    completed=False,
    priority=0,
    due_date=None,
):
    return SimpleNamespace(
        id=id,
        title=title,
        notes=notes,
        list_id=list_id,
        completed=completed,
        priority=priority,
        due_date=due_date,
    )


@pytest.fixture
def mock_apple_client():
    """Return a mock apple_reminders.Client instance."""
    client = MagicMock()
    client.get_lists.return_value = [make_list()]
    client.get_all_reminders.return_value = []
    return client


@pytest.fixture
def adapter(mock_apple_client):
    """Return AppleRemindersClient with mocked underlying client."""
    with patch("radicale_storage_reminders.client._import_client") as mock_import:
        mock_cls = MagicMock(return_value=mock_apple_client)
        mock_import.return_value = mock_cls
        c = AppleRemindersClient()
    c._client = mock_apple_client
    return c, mock_apple_client


class TestGetLists:
    def test_delegates_to_client(self, adapter):
        c, mock = adapter
        lists = c.get_lists()
        mock.get_lists.assert_called_once()
        assert len(lists) == 1

    def test_get_list_found(self, adapter):
        c, mock = adapter
        lst = c.get_list("list-1")
        assert lst.id == "list-1"

    def test_get_list_not_found(self, adapter):
        c, mock = adapter
        assert c.get_list("nonexistent") is None


class TestCreateList:
    def test_delegates_to_client(self, adapter):
        c, mock = adapter
        mock.create_list.return_value = make_list(id="new-list")
        result = c.create_list(title="Shopping", color="#00FF00")
        mock.create_list.assert_called_once_with(title="Shopping", color="#00FF00")
        assert result.id == "new-list"


class TestDeleteList:
    def test_raises_unsupported(self, adapter):
        c, _ = adapter
        with pytest.raises(UnsupportedOperationError):
            c.delete_list("list-1")


class TestGetRemindersInList:
    def test_filters_by_list_id(self, adapter):
        c, mock = adapter
        mock.get_all_reminders.return_value = [
            make_reminder(id="r1", list_id="list-1"),
            make_reminder(id="r2", list_id="list-2"),
            make_reminder(id="r3", list_id="list-1"),
        ]
        results = c.get_reminders_in_list("list-1")
        assert len(results) == 2
        assert all(r.list_id == "list-1" for r in results)


class TestGetReminderByUid:
    def test_finds_by_native_id(self, adapter):
        c, mock = adapter
        mock.get_all_reminders.return_value = [make_reminder(id="native-1")]
        r = c.get_reminder_by_uid("list-1", "native-1")
        assert r is not None
        assert r.id == "native-1"

    def test_finds_by_sentinel_uid(self, adapter):
        c, mock = adapter
        notes = inject_uid_into_notes("caldav-uid", "some notes")
        mock.get_all_reminders.return_value = [
            make_reminder(id="native-999", notes=notes)
        ]
        r = c.get_reminder_by_uid("list-1", "caldav-uid")
        assert r is not None

    def test_returns_none_when_not_found(self, adapter):
        c, mock = adapter
        mock.get_all_reminders.return_value = []
        assert c.get_reminder_by_uid("list-1", "missing") is None


class TestCreateReminder:
    def test_injects_uid_into_notes(self, adapter):
        c, mock = adapter
        mock.create_reminder.return_value = make_reminder(id="new-r")
        c.create_reminder(caldav_uid="my-uid", title="Task", list_id="list-1")
        call_kwargs = mock.create_reminder.call_args.kwargs
        assert "X-CALDAV-UID: my-uid" in call_kwargs["notes"]

    def test_marks_completed(self, adapter):
        c, mock = adapter
        mock.create_reminder.return_value = make_reminder(id="new-r")
        c.create_reminder(
            caldav_uid="uid", title="Done", list_id="list-1", completed=True
        )
        mock.complete_reminder.assert_called_once_with("new-r")

    def test_no_completion_call_when_not_completed(self, adapter):
        c, mock = adapter
        mock.create_reminder.return_value = make_reminder(id="new-r")
        c.create_reminder(caldav_uid="uid", title="Task", list_id="list-1")
        mock.complete_reminder.assert_not_called()


class TestUpdateReminderCompletionOnly:
    def test_completes_via_api(self, adapter):
        c, mock = adapter
        notes = inject_uid_into_notes("uid-1", "notes")
        mock.get_all_reminders.return_value = [
            make_reminder(id="r1", notes=notes, completed=False)
        ]
        c.update_reminder(list_id="list-1", caldav_uid="uid-1", fields={"completed": True})
        mock.complete_reminder.assert_called_once_with("r1")

    def test_uncompletes_via_api(self, adapter):
        c, mock = adapter
        notes = inject_uid_into_notes("uid-1", "")
        mock.get_all_reminders.return_value = [
            make_reminder(id="r1", notes=notes, completed=True)
        ]
        c.update_reminder(list_id="list-1", caldav_uid="uid-1", fields={"completed": False})
        mock.uncomplete_reminder.assert_called_once_with("r1")


class TestDeleteReminder:
    def test_raises_unsupported(self, adapter):
        c, _ = adapter
        with pytest.raises(UnsupportedOperationError):
            c.delete_reminder("list-1", "uid-1")
