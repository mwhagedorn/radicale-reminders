"""
Collection — represents one Apple Reminders list as a CalDAV VCALENDAR collection.

Also used for the virtual root and principal collections (which hold no items
but act as containers for CalDAV discovery).
"""

from __future__ import annotations

import hashlib
import logging
from typing import TYPE_CHECKING, Any, Iterable, Mapping, Optional, Tuple

from radicale import item as radicale_item
from radicale.storage import BaseCollection

from .client import AppleRemindersClient, UnsupportedOperationError
from .vtodo import compute_etag, inject_uid_into_notes, reminder_href, reminder_to_vtodo, vtodo_to_fields

if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)

# CalDAV metadata for a VTODO-capable calendar collection
_VCALENDAR_META: dict[str, str] = {
    "tag": "VCALENDAR",
    "supported-calendar-component-set": "VTODO",
    "D:resourcetype": "{urn:ietf:params:xml:ns:caldav}calendar",
}

# Metadata for the principal collection (no tag = not a calendar)
_PRINCIPAL_META: dict[str, str] = {}


class Collection(BaseCollection):
    """
    A CalDAV collection backed by Apple Reminders.

    Three roles depending on path depth:
      - Root (path="")                 — virtual container
      - Principal (path="user")        — virtual user home; no items
      - List (path="user/list-id")     — one Reminders list as VTODO calendar
    """

    def __init__(
        self,
        client: AppleRemindersClient,
        path: str,
        list_id: Optional[str] = None,
        list_obj: Optional[Any] = None,
    ) -> None:
        self._client = client
        self._path = path
        self._list_id = list_id        # None for root / principal
        self._list_obj = list_obj      # cached apple_reminders list object

    # ------------------------------------------------------------------
    # BaseCollection required properties
    # ------------------------------------------------------------------

    @property
    def path(self) -> str:
        return self._path

    @property
    def etag(self) -> str:
        if self._list_id is None:
            # root / principal — etag over child list IDs
            try:
                lists = self._client.get_lists()
            except Exception:
                lists = []
            digest = hashlib.sha256(
                ",".join(sorted(l.id for l in lists)).encode()
            ).hexdigest()
            return f'"{digest}"'
        reminders = self._client.get_reminders_in_list(self._list_id)
        return compute_etag(reminders)

    @property
    def last_modified(self) -> str:
        from email.utils import formatdate
        return formatdate(usegmt=True)

    @property
    def tag(self) -> str:
        return self.get_meta("tag") or ""

    # ------------------------------------------------------------------
    # Metadata
    # ------------------------------------------------------------------

    def get_meta(self, key: Optional[str] = None):
        if self._list_id is None:
            meta = dict(_PRINCIPAL_META)
        else:
            lst = self._list_obj
            if lst is None:
                lst = self._client.get_list(self._list_id)
                self._list_obj = lst
            meta = dict(_VCALENDAR_META)
            if lst is not None:
                if lst.title:
                    meta["D:displayname"] = lst.title
                if getattr(lst, "color", None):
                    meta["ICAL:calendar-color"] = lst.color

        if key is None:
            return meta
        return meta.get(key)

    def set_meta(self, props: Mapping[str, str]) -> None:
        # Best-effort: log unsupported keys; apple_reminders has no list update API
        supported = {"D:displayname", "ICAL:calendar-color"}
        for k in props:
            if k not in supported:
                logger.debug("set_meta: ignoring unsupported property %r", k)
        # No write path available — silently accept to keep CalDAV clients happy
        if props:
            logger.debug(
                "set_meta: apple_reminders has no update_list API; "
                "changes to %s are not persisted", list(props.keys())
            )

    # ------------------------------------------------------------------
    # Read items
    # ------------------------------------------------------------------

    def get_all(self) -> Iterable[radicale_item.Item]:
        if self._list_id is None:
            return
        for reminder in self._client.get_reminders_in_list(self._list_id):
            yield self._reminder_to_item(reminder)

    def get_multi(
        self, hrefs: Iterable[str]
    ) -> Iterable[Tuple[str, Optional[radicale_item.Item]]]:
        href_set = set(hrefs)
        found: dict[str, radicale_item.Item] = {}
        if self._list_id is not None:
            for reminder in self._client.get_reminders_in_list(self._list_id):
                h = reminder_href(reminder)
                if h in href_set:
                    found[h] = self._reminder_to_item(reminder)
        for h in href_set:
            yield h, found.get(h)

    def _reminder_to_item(self, reminder: Any) -> radicale_item.Item:
        href = reminder_href(reminder)
        text = reminder_to_vtodo(reminder)
        return radicale_item.Item(
            collection=self,
            href=href,
            text=text,
            last_modified=self.last_modified,
        )

    # ------------------------------------------------------------------
    # Write items
    # ------------------------------------------------------------------

    def upload(
        self, href: str, item: radicale_item.Item
    ) -> Tuple[radicale_item.Item, Optional[radicale_item.Item]]:
        if self._list_id is None:
            raise ValueError("Cannot upload items to a principal or root collection")

        fields = vtodo_to_fields(item.vobject_item)
        uid = fields["uid"]
        if not uid:
            raise ValueError("VTODO has no UID")

        # Check if this UID already exists
        existing_reminder = self._client.get_reminder_by_uid(self._list_id, uid)
        old_item: Optional[radicale_item.Item] = None

        if existing_reminder is not None:
            old_item = self._reminder_to_item(existing_reminder)
            self._client.update_reminder(
                list_id=self._list_id,
                caldav_uid=uid,
                fields={
                    "title": fields["title"],
                    "notes": fields["notes"],
                    "due_date": fields["due_date"],
                    "completed": fields["completed"],
                    "priority": fields["priority"],
                },
            )
        else:
            self._client.create_reminder(
                caldav_uid=uid,
                title=fields["title"],
                list_id=self._list_id,
                notes=fields["notes"],
                due_date=fields["due_date"],
                priority=fields["priority"],
                completed=fields["completed"],
            )

        # Fetch the updated reminder to return the authoritative Item
        updated_reminder = self._client.get_reminder_by_uid(self._list_id, uid)
        if updated_reminder is None:
            # Create succeeded but lookup failed (eventual consistency)
            new_item = radicale_item.Item(
                collection=self,
                href=f"{uid}.ics",
                text=reminder_to_vtodo(type("_R", (), {
                    "id": uid, "title": fields["title"],
                    "notes": inject_uid_into_notes(uid, fields["notes"]),
                    "due_date": fields["due_date"], "completed": fields["completed"],
                    "priority": fields["priority"], "creation_date": None,
                    "modification_date": None,
                })()),
                last_modified=self.last_modified,
            )
        else:
            new_item = self._reminder_to_item(updated_reminder)

        return new_item, old_item

    def delete(self, href: Optional[str] = None) -> None:
        if href is None:
            # Delete the entire collection (list)
            try:
                self._client.delete_list(self._list_id)
            except UnsupportedOperationError as exc:
                raise ValueError(str(exc)) from exc
        else:
            # Delete a single reminder
            uid = href.removesuffix(".ics")
            try:
                self._client.delete_reminder(self._list_id, uid)
            except UnsupportedOperationError as exc:
                raise ValueError(str(exc)) from exc
