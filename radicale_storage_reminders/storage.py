"""
Storage — Radicale v3 storage backend that reads/writes Apple Reminders.

Path structure:
  /                    → root Collection (virtual, never has items)
  /user/               → principal Collection per authenticated user
  /user/list-id/       → one Reminders list as a VTODO calendar Collection
  /user/list-id/x.ics  → individual reminder Item

Because the apple_reminders FFI is not thread-safe, all operations are
serialized via a single threading.RLock held at the Storage level.

Usage in radicale.conf:

    [storage]
    type = radicale_storage_reminders.Storage
"""

from __future__ import annotations

import logging
import threading
from contextlib import contextmanager
from typing import Dict, Iterable, Iterator, List, Mapping, Optional, Set, Tuple

from radicale import item as radicale_item
from radicale import types
from radicale.storage import BaseCollection, BaseStorage

from .client import AppleRemindersClient
from .collection import Collection
from .vtodo import reminder_href

logger = logging.getLogger(__name__)

_DEFAULT_USER = "user"


class Storage(BaseStorage):
    """Radicale storage backend backed by Apple Reminders."""

    def __init__(self, configuration) -> None:
        super().__init__(configuration)
        self._lock = threading.RLock()
        try:
            self._client = AppleRemindersClient()
        except ImportError as exc:
            raise RuntimeError(
                "apple_reminders is not installed. "
                "On macOS: pip install git+https://github.com/luizribeiro/apple-reminders.git"
            ) from exc

    # ------------------------------------------------------------------
    # Locking
    # ------------------------------------------------------------------

    @types.contextmanager
    def acquire_lock(self, mode: str, user: str = "", *args, **kwargs) -> Iterator[None]:
        """Acquire a reentrant lock. Both 'r' and 'w' modes use the same lock."""
        with self._lock:
            yield

    # ------------------------------------------------------------------
    # Discovery
    # ------------------------------------------------------------------

    def discover(
        self,
        path: str,
        depth: str = "0",
        child_context_manager=None,
        user_groups: Set[str] = set(),
    ) -> Iterable[types.CollectionOrItem]:
        """
        Yield Collection or Item objects at/under the given path.

        Path routing:
          ""  or  "/"          → root Collection (depth=0), or principal Collections (depth=1)
          "user"               → principal Collection (depth=0), or list Collections (depth=1)
          "user/list-id"       → list Collection (depth=0), or reminder Items (depth=1)
          "user/list-id/x.ics" → single Item
        """
        path = path.strip("/")
        parts = path.split("/") if path else []

        if len(parts) == 0:
            # Root
            yield Collection(self._client, "")
            if depth != "0":
                # Yield all principal collections
                for principal in self._principals():
                    yield principal

        elif len(parts) == 1:
            user = parts[0]
            principal = Collection(self._client, user)
            yield principal
            if depth != "0":
                for col in self._list_collections(user):
                    yield col

        elif len(parts) == 2:
            user, list_id = parts
            col = self._get_list_collection(user, list_id)
            if col is None:
                return
            yield col
            if depth != "0":
                for item in col.get_all():
                    yield item

        elif len(parts) == 3:
            user, list_id, href = parts
            col = self._get_list_collection(user, list_id)
            if col is None:
                return
            uid = href.removesuffix(".ics")
            reminder = self._client.get_reminder_by_uid(list_id, uid)
            if reminder is not None:
                items = dict(col.get_multi([href]))
                item = items.get(href)
                if item is not None:
                    yield item

    def _principals(self) -> list[Collection]:
        """Return all principal collections (one per distinct user)."""
        return [Collection(self._client, _DEFAULT_USER)]

    def _list_collections(self, user: str) -> list[Collection]:
        """Return all Reminders lists as Collection objects for a user."""
        result = []
        for lst in self._client.get_lists():
            col_path = f"{user}/{lst.id}"
            result.append(Collection(self._client, col_path, list_id=lst.id, list_obj=lst))
        return result

    def _get_list_collection(self, user: str, list_id: str) -> Optional[Collection]:
        """Look up a single list Collection by list_id."""
        lst = self._client.get_list(list_id)
        if lst is None:
            return None
        col_path = f"{user}/{list_id}"
        return Collection(self._client, col_path, list_id=list_id, list_obj=lst)

    # ------------------------------------------------------------------
    # Collection operations
    # ------------------------------------------------------------------

    def create_collection(
        self,
        href: str,
        items: Optional[Iterable[radicale_item.Item]] = None,
        props: Optional[Mapping[str, str]] = None,
    ) -> Tuple[BaseCollection, Dict[str, radicale_item.Item], List[str]]:
        """
        Create a new Reminders list as a CalDAV collection.

        ``href`` is the sanitized path, e.g. "user/my-list".
        ``props`` should include {"tag": "VCALENDAR", "D:displayname": "..."}
        """
        href = href.strip("/")
        parts = href.split("/")

        if len(parts) != 2:
            raise ValueError(
                f"Cannot create collection at path {href!r}: "
                "expected 'user/list-name'"
            )

        user, list_name = parts
        displayname = (props or {}).get("D:displayname") or list_name
        color = (props or {}).get("ICAL:calendar-color")
        tag = (props or {}).get("tag")

        if tag and tag != "VCALENDAR":
            raise ValueError(
                f"This backend only supports VCALENDAR collections, got tag={tag!r}"
            )

        lst = self._client.create_list(title=displayname, color=color)
        col_path = f"{user}/{lst.id}"
        col = Collection(self._client, col_path, list_id=lst.id, list_obj=lst)

        uploaded: Dict[str, radicale_item.Item] = {}
        new_hrefs: List[str] = []
        if items:
            for item in items:
                if item.href:
                    new_item, _ = col.upload(item.href, item)
                    uploaded[new_item.href] = new_item
                    new_hrefs.append(new_item.href)

        return col, uploaded, new_hrefs

    def move(
        self,
        item: radicale_item.Item,
        to_collection: BaseCollection,
        to_href: str,
    ) -> None:
        """
        Move a reminder to a different list.

        Apple Reminders has no native move, so this is delete-then-recreate.
        The delete step will raise ValueError (HTTP 405) because the
        apple_reminders FFI has no delete.  The caller (Radicale) will
        convert this to an HTTP error for the CalDAV client.
        """
        from_collection = item.collection
        if from_collection is None:
            raise ValueError("Item has no parent collection")
        assert isinstance(from_collection, Collection)
        assert isinstance(to_collection, Collection)

        # Upload to destination first (non-destructive; may create a duplicate)
        to_collection.upload(to_href, item)
        # Delete from source — will raise ValueError/405 if FFI lacks delete
        if item.href:
            from_collection.delete(href=item.href)

    # ------------------------------------------------------------------
    # Verification
    # ------------------------------------------------------------------

    def verify(self) -> bool:
        """
        Verify the storage is accessible.

        Calls get_lists() and warns if the result is empty, which usually
        means EventKit permission was denied in System Settings > Privacy.
        """
        try:
            lists = self._client.get_lists()
        except Exception as exc:
            logger.error("apple_reminders: get_lists() failed: %s", exc)
            return False

        if not lists:
            logger.warning(
                "apple_reminders: get_lists() returned no lists. "
                "If you have Reminder lists, Reminders access may be denied. "
                "Check System Settings > Privacy & Security > Reminders."
            )
        return True
