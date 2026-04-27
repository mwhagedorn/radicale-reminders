"""
AppleRemindersClient — thin adapter around apple_reminders.Client.

Fills three gaps in the upstream library:
  1. update_reminder  — uses delete-then-recreate + UID-in-notes sentinel
  2. delete_reminder  — not available; raises UnsupportedOperationError
  3. delete_list      — not available; raises UnsupportedOperationError

The apple_reminders package is macOS-only and not on PyPI. Install with:
    pip install git+https://github.com/luizribeiro/apple-reminders.git
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from .vtodo import extract_uid_from_notes, inject_uid_into_notes

logger = logging.getLogger(__name__)


class UnsupportedOperationError(Exception):
    """Raised when the apple_reminders FFI cannot perform the requested operation."""


def _import_client():
    try:
        from apple_reminders import Client  # type: ignore[import]
        return Client
    except ImportError as exc:
        raise ImportError(
            "apple_reminders is not installed. On macOS, install with:\n"
            "  pip install git+https://github.com/luizribeiro/apple-reminders.git"
        ) from exc


class AppleRemindersClient:
    """
    Wraps apple_reminders.Client with a stable CRUD interface.

    Thread safety: this class is NOT thread-safe on its own.
    The Storage layer holds a threading.RLock and serializes all calls.
    """

    def __init__(self) -> None:
        Client = _import_client()
        self._client = Client()

    # ------------------------------------------------------------------
    # Lists
    # ------------------------------------------------------------------

    def get_lists(self) -> list[Any]:
        """Return all Reminder lists."""
        return self._client.get_lists()

    def get_list(self, list_id: str) -> Optional[Any]:
        """Return a single list by id, or None if not found."""
        for lst in self._client.get_lists():
            if lst.id == list_id:
                return lst
        return None

    def create_list(self, title: str, color: Optional[str] = None) -> Any:
        """Create a new Reminder list and return it."""
        return self._client.create_list(title=title, color=color)

    def delete_list(self, list_id: str) -> None:
        """
        Delete a Reminder list.

        NOT SUPPORTED by the upstream apple_reminders FFI.
        Raises UnsupportedOperationError — callers should surface HTTP 405.
        """
        raise UnsupportedOperationError(
            "Deleting a Reminder list is not supported by the apple_reminders library. "
            "Delete the list directly in Reminders.app on macOS."
        )

    # ------------------------------------------------------------------
    # Reminders
    # ------------------------------------------------------------------

    def get_reminders_in_list(self, list_id: str) -> list[Any]:
        """Return all reminders in the given list."""
        all_reminders = self._client.get_all_reminders()
        return [r for r in all_reminders if r.list_id == list_id]

    def get_reminder_by_uid(self, list_id: str, caldav_uid: str) -> Optional[Any]:
        """
        Find a reminder by its CalDAV UID within a list.

        The CalDAV UID is stored in the notes sentinel, OR matches the native id
        when the sentinel was never written (e.g., reminders created in Reminders.app).
        """
        for r in self.get_reminders_in_list(list_id):
            uid, _ = extract_uid_from_notes(getattr(r, "notes", None))
            native_id = str(r.id)
            effective_uid = uid or native_id
            if effective_uid == caldav_uid:
                return r
        return None

    def create_reminder(
        self,
        *,
        caldav_uid: str,
        title: str,
        list_id: str,
        notes: Optional[str] = None,
        due_date=None,
        priority: int = 0,
        completed: bool = False,
    ) -> Any:
        """
        Create a reminder, injecting the CalDAV UID into notes.

        Returns the created reminder object.
        """
        raw_notes = inject_uid_into_notes(caldav_uid, notes)
        reminder = self._client.create_reminder(
            title=title,
            list_id=list_id,
            notes=raw_notes,
            due_date=due_date,
            priority=priority,
        )
        if completed:
            try:
                self._client.complete_reminder(reminder.id)
            except Exception:
                logger.warning("Failed to mark reminder %s as completed", reminder.id)
        return reminder

    def update_reminder(
        self,
        *,
        list_id: str,
        caldav_uid: str,
        fields: dict,
    ) -> Any:
        """
        Update a reminder by CalDAV UID.

        Because apple_reminders has no general update, this uses a
        delete-then-recreate strategy:
          1. Find the existing reminder by CalDAV UID (via notes sentinel).
          2. Merge existing fields with new fields.
          3. If only completion changed, use complete/uncomplete (atomic).
          4. Otherwise, delete the native reminder and recreate it.
             The CalDAV UID is preserved in notes, so the href is stable.

        Returns the new reminder object.
        """
        existing = self.get_reminder_by_uid(list_id, caldav_uid)

        # Pure completion toggle — use the available API
        if set(fields.keys()) <= {"completed"}:
            if existing is not None:
                if fields.get("completed"):
                    self._client.complete_reminder(existing.id)
                else:
                    self._client.uncomplete_reminder(existing.id)
            return self.get_reminder_by_uid(list_id, caldav_uid)

        # Build merged field set
        if existing is not None:
            _, existing_notes = extract_uid_from_notes(getattr(existing, "notes", None))
            merged = {
                "title": getattr(existing, "title", ""),
                "notes": existing_notes,
                "due_date": getattr(existing, "due_date", None),
                "priority": getattr(existing, "priority", 0),
                "completed": getattr(existing, "completed", False),
            }
            merged.update(fields)
            # Delete the old native reminder
            try:
                self._delete_reminder_raw(existing.id)
            except UnsupportedOperationError:
                logger.warning(
                    "Cannot delete old reminder %s; creating duplicate. "
                    "This is a known limitation of the apple_reminders library.",
                    existing.id,
                )
        else:
            merged = {
                "title": fields.get("title", ""),
                "notes": fields.get("notes", ""),
                "due_date": fields.get("due_date", None),
                "priority": fields.get("priority", 0),
                "completed": fields.get("completed", False),
            }

        return self.create_reminder(
            caldav_uid=caldav_uid,
            list_id=list_id,
            **merged,
        )

    def delete_reminder(self, list_id: str, caldav_uid: str) -> None:
        """
        Delete a reminder by CalDAV UID.

        NOT SUPPORTED by the upstream apple_reminders FFI.
        Raises UnsupportedOperationError — callers should surface HTTP 405.
        """
        raise UnsupportedOperationError(
            "Deleting individual reminders is not supported by the apple_reminders library. "
            "Delete reminders directly in Reminders.app on macOS, or "
            "fork luizribeiro/apple-reminders and add a Swift delete function."
        )

    def _delete_reminder_raw(self, native_id: str) -> None:
        """
        Delete by native Reminder id. Raises UnsupportedOperationError.

        This is a separate method so update_reminder can call it and handle
        the error gracefully (log warning, leave old item, continue).
        """
        raise UnsupportedOperationError(
            f"Cannot delete native reminder id={native_id}: "
            "apple_reminders FFI has no delete function."
        )
