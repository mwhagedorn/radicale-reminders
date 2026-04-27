"""Unit tests for storage.py — mocks AppleRemindersClient."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from radicale_storage_reminders.collection import Collection
from radicale_storage_reminders.storage import Storage
from radicale_storage_reminders.vtodo import inject_uid_into_notes


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def make_list(id="list-1", title="Reminders", color="#FF0000"):
    return SimpleNamespace(id=id, title=title, color=color)


def make_reminder(id="r1", title="Task", notes=None, list_id="list-1",
                  completed=False, priority=0, due_date=None,
                  creation_date=None, modification_date=None):
    return SimpleNamespace(
        id=id, title=title, notes=notes, list_id=list_id,
        completed=completed, priority=priority, due_date=due_date,
        creation_date=creation_date, modification_date=modification_date,
    )


def make_storage(lists=None, reminders=None):
    """Create a Storage with a mocked AppleRemindersClient."""
    mock_client = MagicMock()
    mock_client.get_lists.return_value = lists or []
    mock_client.get_all_reminders.return_value = reminders or []
    mock_client.get_reminders_in_list.side_effect = lambda lid: [
        r for r in (reminders or []) if r.list_id == lid
    ]
    mock_client.get_list.side_effect = lambda lid: next(
        (l for l in (lists or []) if l.id == lid), None
    )
    mock_client.get_reminder_by_uid.return_value = None

    with patch("radicale_storage_reminders.storage.AppleRemindersClient") as MockClient:
        MockClient.return_value = mock_client
        storage = Storage.__new__(Storage)
        storage.configuration = MagicMock()
        import threading
        storage._lock = threading.RLock()
        storage._client = mock_client

    return storage, mock_client


# ---------------------------------------------------------------------------
# acquire_lock
# ---------------------------------------------------------------------------

class TestAcquireLock:
    def test_context_manager_works(self):
        s, _ = make_storage()
        with s.acquire_lock("r"):
            pass  # Should not raise

    def test_write_lock_works(self):
        s, _ = make_storage()
        with s.acquire_lock("w"):
            pass


# ---------------------------------------------------------------------------
# discover
# ---------------------------------------------------------------------------

class TestDiscover:
    def test_root_depth_0_returns_root_collection(self):
        s, _ = make_storage()
        results = list(s.discover("", depth="0"))
        assert len(results) == 1
        assert isinstance(results[0], Collection)
        assert results[0].path == ""

    def test_root_depth_1_yields_principal(self):
        s, _ = make_storage()
        results = list(s.discover("", depth="1"))
        paths = [r.path for r in results if isinstance(r, Collection)]
        assert "" in paths
        assert "user" in paths

    def test_principal_depth_0(self):
        s, _ = make_storage(lists=[make_list()])
        results = list(s.discover("user", depth="0"))
        assert len(results) == 1
        assert results[0].path == "user"

    def test_principal_depth_1_yields_list_collections(self):
        s, _ = make_storage(lists=[make_list(id="list-1"), make_list(id="list-2")])
        results = list(s.discover("user", depth="1"))
        paths = [r.path for r in results if isinstance(r, Collection)]
        assert "user/list-1" in paths
        assert "user/list-2" in paths

    def test_list_depth_0(self):
        s, _ = make_storage(lists=[make_list()])
        results = list(s.discover("user/list-1", depth="0"))
        assert len(results) == 1
        assert results[0].path == "user/list-1"

    def test_list_depth_1_yields_items(self):
        notes = inject_uid_into_notes("uid-1", "")
        s, mock = make_storage(
            lists=[make_list()],
            reminders=[make_reminder(id="r1", notes=notes)],
        )
        results = list(s.discover("user/list-1", depth="1"))
        # Should have collection + item
        from radicale import item as radicale_item
        items = [r for r in results if isinstance(r, radicale_item.Item)]
        assert len(items) == 1
        assert items[0].href == "uid-1.ics"

    def test_list_not_found_returns_empty(self):
        s, _ = make_storage(lists=[])
        results = list(s.discover("user/nonexistent", depth="0"))
        assert results == []

    def test_item_discover(self):
        notes = inject_uid_into_notes("uid-1", "")
        reminder = make_reminder(id="r1", notes=notes)
        s, mock = make_storage(lists=[make_list()], reminders=[reminder])
        mock.get_reminder_by_uid.return_value = reminder
        mock.get_reminders_in_list.return_value = [reminder]
        results = list(s.discover("user/list-1/uid-1.ics", depth="0"))
        from radicale import item as radicale_item
        assert any(isinstance(r, radicale_item.Item) for r in results)


# ---------------------------------------------------------------------------
# create_collection
# ---------------------------------------------------------------------------

class TestCreateCollection:
    def test_creates_list(self):
        s, mock = make_storage()
        new_list = make_list(id="new-list-id", title="Shopping")
        mock.create_list.return_value = new_list
        mock.get_list.return_value = new_list

        col, uploaded, hrefs = s.create_collection(
            "user/Shopping",
            props={"tag": "VCALENDAR", "D:displayname": "Shopping"},
        )
        mock.create_list.assert_called_once_with(title="Shopping", color=None)
        assert isinstance(col, Collection)
        assert col._list_id == "new-list-id"

    def test_raises_on_vcard(self):
        s, _ = make_storage()
        with pytest.raises(ValueError, match="VCALENDAR"):
            s.create_collection("user/contacts", props={"tag": "VADDRESSBOOK"})

    def test_raises_on_invalid_depth(self):
        s, _ = make_storage()
        with pytest.raises(ValueError):
            s.create_collection("tooshallow")


# ---------------------------------------------------------------------------
# verify
# ---------------------------------------------------------------------------

class TestVerify:
    def test_returns_true_with_lists(self):
        s, _ = make_storage(lists=[make_list()])
        assert s.verify() is True

    def test_returns_true_but_warns_on_empty(self, caplog):
        import logging
        s, _ = make_storage(lists=[])
        with caplog.at_level(logging.WARNING, logger="radicale_storage_reminders.storage"):
            result = s.verify()
        assert result is True
        assert "denied" in caplog.text or "no lists" in caplog.text.lower() or caplog.records

    def test_returns_false_on_exception(self):
        s, mock = make_storage()
        mock.get_lists.side_effect = RuntimeError("FFI error")
        assert s.verify() is False
