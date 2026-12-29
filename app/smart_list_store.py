"""The one place that writes smart playlists (Rekordbox: intelligent playlists).

NOT WIRED: nothing in the app calls this yet (plan: Task 4 and 5 of
``docs/research/implement/inprogress_smart-playlists-rekordbox-format.md``).

A smart playlist is one ``djmdPlaylist`` row with Attribute 4 and the rule text in
``SmartList``, plus one node in ``masterPlaylists6.xml``. It has no track rows. The rule
text comes from ``app/smart_list_rules.py`` alone.

Before the first change, under one ``db_lock()`` hold, in this order:

1. Rekordbox is closed.
2. ``masterPlaylists6.xml`` is there, readable and writable. Without it rbox writes the row
   alone and Rekordbox drops the list on its next start. If the file cannot be written, rbox
   0.1.7 ends the whole process, after it has changed the row. So it is asked again before
   every single write.
3. The target is what the caller thinks it is: a smart list, a folder.
4. A backup set (``.smartbak-*``, beside ``master.db``) exists for this session.
   Rollback: ``restore_master_db(path, marker=BACKUP_MARKER)``.

rbox 0.1.7 cannot change a rule, so an edit is a replace: the new list is created at the
place of the old one and read back, only then the old one is deleted. Up to the delete every
failure is undone; a crash in between leaves two lists, never none. The new list has a new
id, USB profiles follow. rbox draws that id inside the insert, the rule text therefore
carries ``Id="0"``. The app's own database layer will change the rule in place.
"""

from __future__ import annotations

import logging
import time
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from . import phrase_db_writer as snapshots
from .database import db_lock
from .smart_list_rules import SmartListError, SmartRule, serialize
from .usb_manager import UsbProfileManager

if TYPE_CHECKING:
    from .live_database import LiveRekordboxDB

logger = logging.getLogger(__name__)

#: Suffix of this module's backup sets, and how many of them stay.
BACKUP_MARKER = ".smartbak-"
BACKUP_KEEP = 5

ATTR_FOLDER = 1
ATTR_SMART = 4

#: master.db path -> the backup set taken before this session's first write.
_session_backups: dict[str, list[str]] = {}

#: What a failed write left behind: the old state, two lists, the new list only, or unclear.
Outcome = Literal["unchanged", "duplicate", "replaced", "unknown"]


class SmartListWriteRefused(RuntimeError):
    """Not written, nothing changed. ``reason`` is the short code that is also logged."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


class SmartListWriteFailed(RuntimeError):
    """A write broke off. The message says what the library holds now.

    ``new_id`` is set when a new list is still there, ``backups`` is the set from before the
    first smart list write of this session (older than this write if it was not the first).
    ``profiles_remapped`` as in ``ReplaceResult``; it says something for ``replaced`` only.
    """

    def __init__(
        self,
        message: str,
        outcome: Outcome,
        backups: list[str],
        new_id: str | None = None,
        profiles_remapped: int | None = 0,
    ) -> None:
        super().__init__(message)
        self.outcome = outcome
        self.backups = backups
        self.new_id = new_id
        self.profiles_remapped = profiles_remapped


@dataclass(frozen=True)
class ReplaceResult:
    """``replaced`` False: changed in place, both ids are the same.

    ``profiles_remapped`` None: the USB profiles could not be read or saved. They are as they
    were, so one that syncs this list still names the old id.
    """

    new_id: str
    old_id: str
    replaced: bool
    profiles_remapped: int | None = 0


def edit_mode(live: LiveRekordboxDB) -> Literal["replace", "in_place"]:
    """``in_place`` once the app's own database layer is active and can update a rule."""
    if _active_backend() == "own" and hasattr(live.db, "update_smart_list"):
        return "in_place"
    return "replace"


def create(live: LiveRekordboxDB, name: str, parent_id: str | None, rule: SmartRule) -> dict:
    """Create a smart list at the end of folder ``parent_id`` (None / ROOT: top level).

    Returns the tree node. Raises SmartListWriteRefused or SmartListWriteFailed.
    """
    started = time.perf_counter()
    text = _rule_text(rule, 0)
    with db_lock():
        _check_library(live)
        with _reading():
            parent = _folder_id(live, parent_id)
        backups = _prepare_write(live)
        with _reading():
            before = _child_ids(live, parent)
        row = None
        try:
            row = live.db.create_playlist_node(name, ATTR_SMART, parent, None, None, text)
            _check_stored(live, str(row.id), name, parent, text)
        except Exception as exc:  # compiled extension: no contractual error type
            raise _undo_create(live, parent, before, row, text, backups, exc) from exc
        _refresh(live)
    logger.info(
        "op=smart_list_create id=%s parent=%s conditions=%d backend=rbox ms=%d",
        row.id,
        parent,
        len(rule.conditions),
        _ms(started),
    )
    return live._playlist_node(row)


def replace(live: LiveRekordboxDB, pid: str, rule: SmartRule) -> ReplaceResult:
    """Give smart list ``pid`` a new rule; name, folder and position stay.

    Raises SmartListWriteRefused (nothing written) or SmartListWriteFailed.
    """
    started = time.perf_counter()
    pid = str(pid)
    with db_lock():
        if edit_mode(live) == "in_place":
            return _update_in_place(live, pid, rule, started)
        text = _rule_text(rule, 0)
        _check_library(live)
        with _reading():
            old = _smart_row(live, pid)
        backups = _prepare_write(live)
        new_id, problem = _swap(live, old, text, backups)
        remapped = _remap_profiles(pid, new_id)
        _refresh(live)
        live.playlists_tracks.pop(pid, None)
    logger.info(
        "op=smart_list_replace old=%s new=%s seq=%s profiles_remapped=%s ms=%d",
        pid,
        new_id,
        old.seq,
        remapped,
        _ms(started),
    )
    if problem:
        logger.error("op=smart_list_replace new=%s incomplete: %s", new_id, problem)
        stale = (
            "The USB profiles could not be updated: a stick that syncs this list still asks "
            f"for the old id {pid}. "
            if remapped is None
            else ""
        )
        raise SmartListWriteFailed(
            f"The list is saved with its new rule (id {new_id}), but {problem}. {stale}"
            + _backup_hint(backups),
            "replaced",
            backups,
            new_id,
            remapped,
        )
    return ReplaceResult(new_id, pid, True, remapped)


# ------------------------------------------------------------------ guards


def _refuse(reason: str, message: str) -> SmartListWriteRefused:
    logger.warning("op=smart_list_refused reason=%s", reason)
    return SmartListWriteRefused(reason, message)


def _rule_text(rule: SmartRule, list_id: int | str) -> str:
    try:
        return serialize(rule, list_id)
    except SmartListError as exc:
        raise _refuse("invalid_rule", f"The rule cannot be saved: {exc}") from exc


def _check_library(live: LiveRekordboxDB) -> None:
    """Rekordbox closed and ``masterPlaylists6.xml`` usable, else a refusal."""
    if snapshots._rekordbox_running():
        raise _refuse("rekordbox_running", "Rekordbox is running. Close it and save again.")
    _playlist_xml(live)


def _playlist_xml(live: LiveRekordboxDB) -> ET.Element:
    """The parsed ``masterPlaylists6.xml``; a refusal when rbox could not rewrite it."""
    path = live.playlist_xml_path()
    if not path or not Path(path).is_file():
        raise _refuse(
            "xml_missing",
            "masterPlaylists6.xml is missing: Rekordbox would drop the list on its next start.",
        )
    try:
        with Path(path).open("r+b") as fh:
            return ET.parse(fh).getroot()
    except (OSError, ET.ParseError) as exc:
        raise _refuse(
            "xml_unusable",
            f"masterPlaylists6.xml cannot be read or written ({type(exc).__name__}).",
        ) from exc


def _prepare_write(live: LiveRekordboxDB) -> list[str]:
    """Backup set, then Rekordbox and the XML once more: the copy takes a moment."""
    backups = _backup_once(live)
    _check_library(live)
    return backups


def _backup_once(live: LiveRekordboxDB) -> list[str]:
    """The backup set from before this session's first smart list write."""
    path = str(live.db_path)
    known = _session_backups.get(path)
    if known and all(Path(member).is_file() for member in known):
        return known
    started = time.perf_counter()
    try:
        created = snapshots.backup_master_db(path, marker=BACKUP_MARKER)
    except OSError as exc:
        raise _refuse(
            "backup_failed",
            f"master.db could not be backed up ({exc.strerror or type(exc).__name__}), "
            "nothing was changed.",
        ) from exc
    if not created:
        raise _refuse("backup_failed", "There is no master.db to back up, nothing was changed.")
    _session_backups[path] = created
    try:
        snapshots.prune_backup_sets(path, marker=BACKUP_MARKER, keep=BACKUP_KEEP)
    except OSError as exc:  # the new set is complete: old ones that stay are no reason to stop
        logger.warning(
            "op=smart_list_backup prune failed err=%s", exc.strerror or type(exc).__name__
        )
    logger.info("op=smart_list_backup files=%d ms=%d", len(created), _ms(started))
    return created


# --------------------------------------------------------------- reading rows


@contextmanager
def _reading() -> Iterator[None]:
    """For reads before the first write: when one fails, nothing was changed yet."""
    try:
        yield
    except SmartListWriteRefused:
        raise
    except Exception as exc:  # compiled extension: no contractual error type
        logger.error("op=smart_list_read err=%s", exc)
        raise _refuse(
            "library_unreadable",
            f"The library could not be read ({type(exc).__name__}), nothing was changed.",
        ) from exc


def _attribute(row: Any) -> int:
    """rbox answers a ``PlaylistType`` object, not a number."""
    return int(getattr(row.attribute, "value", row.attribute))


def _parent_of(row: Any) -> str:
    """Parent id as rbox takes it: ``root`` for the top level."""
    parent = str(row.parent_id or "root")
    return "root" if parent.lower() == "root" else parent


def _smart_row(live: LiveRekordboxDB, pid: str) -> Any:
    row = live.db.get_playlist_by_id(pid)
    if row is None:
        raise _refuse("unknown_list", f"There is no playlist with the id {pid}.")
    if _attribute(row) != ATTR_SMART:
        raise _refuse("not_smart", f"Playlist {pid} is not a smart playlist.")
    return row


def _folder_id(live: LiveRekordboxDB, parent_id: str | None) -> str:
    """rbox ends the process on a parent that does not exist, so it is looked up first."""
    parent = str(parent_id or "root")
    if parent.lower() == "root":
        return "root"
    row = live.db.get_playlist_by_id(parent)
    if row is None or _attribute(row) != ATTR_FOLDER:
        raise _refuse("bad_parent", f"There is no playlist folder with the id {parent}.")
    return parent


def _child_ids(live: LiveRekordboxDB, parent: str) -> list[str]:
    """Ids in display order."""
    rows = sorted(live.db.get_playlist_children(parent), key=lambda row: int(row.seq or 0))
    return [str(row.id) for row in rows]


def _xml_node(live: LiveRekordboxDB, pid: str) -> ET.Element | None:
    """The XML names playlists by their id in upper case hex."""
    wanted = f"{int(pid):X}"
    return next((n for n in _playlist_xml(live).iter("NODE") if n.get("Id") == wanted), None)


def _check_stored(live: LiveRekordboxDB, pid: str, name: str, parent: str, text: str) -> None:
    """Read the list back from the database and the XML; RuntimeError when it differs."""
    row = live.db.get_playlist_by_id(pid)
    if (
        row is None
        or _attribute(row) != ATTR_SMART
        or (row.name, _parent_of(row), row.smart_list) != (name, parent, text)
    ):
        raise RuntimeError("master.db does not hold the list as it was written")
    node = _xml_node(live, pid)
    parent_hex = "0" if parent == "root" else f"{int(parent):X}"
    if (
        node is None
        or node.get("Attribute") != str(ATTR_SMART)
        or node.get("ParentId") != parent_hex
    ):
        raise RuntimeError("masterPlaylists6.xml does not hold the new list")


# ----------------------------------------------------------- write and undo


def _swap(live: LiveRekordboxDB, old: Any, text: str, backups: list[str]) -> tuple[str, str | None]:
    """New list in, old list out. Returns the new id and what is not right, if anything.

    The new list goes straight to the old one's ``seq``: appending it and moving it later
    can swap neighbours in folders whose numbers have gaps, and moving it after the delete
    is a step that could no longer be undone. rbox takes no number above count + 1.
    """
    with _reading():
        old_id, parent = str(old.id), _parent_of(old)
        before = _child_ids(live, parent)
        seq = max(1, min(int(old.seq or 1), len(before) + 1))
    row = None
    try:
        row = live.db.create_playlist_node(old.name, ATTR_SMART, parent, seq, old.image_path, text)
        new_id = str(row.id)
        _check_stored(live, new_id, old.name, parent, text)
        live.db.delete_playlist(old_id)
    except Exception as exc:  # compiled extension: no contractual error type
        if row is None or _exists(live, old_id) is not False:
            raise _undo_create(live, parent, before, row, text, backups, exc) from exc
        # rbox deleted the row and failed after it: the new list is the only one left.
        logger.error("op=smart_list_replace old=%s deleted with an error err=%s", old_id, exc)
    try:
        # rbox renumbers the folder without gaps on a delete, so place = number.
        place = before.index(old_id)
        if _child_ids(live, parent).index(new_id) != place:
            _playlist_xml(live)
            live.db.move_playlist(new_id, seq=place + 1)
        if _child_ids(live, parent).index(new_id) != place:
            return new_id, "it is not at its old place in the folder"
        if _exists(live, old_id) or _xml_node(live, old_id) is not None:
            return new_id, "the old list was not removed completely"
        _check_stored(live, new_id, old.name, parent, text)
    except Exception as exc:  # same: no common base type
        logger.error("op=smart_list_replace new=%s check failed err=%s", new_id, exc)
        return new_id, "its place in the folder could not be set or checked"
    return new_id, None


def _exists(live: LiveRekordboxDB, pid: str) -> bool | None:
    """None: the database does not answer."""
    try:
        return live.db.get_playlist_by_id(pid) is not None
    except Exception as exc:  # compiled extension: no contractual error type
        logger.error("op=smart_list_check id=%s err=%s", pid, exc)
        return None


def _undo_create(
    live: LiveRekordboxDB,
    parent: str,
    before: list[str],
    created: Any,
    text: str,
    backups: list[str],
    cause: Exception,
) -> SmartListWriteFailed:
    """Remove what a failed create left and say what the library holds now.

    ``created`` is None when the call itself failed. rbox can have inserted the row all the
    same, so then it is looked up by its rule text.
    """
    logger.error("op=smart_list_write failed err=%s", cause)
    outcome: Outcome = "unchanged"
    detail = "The library is as it was before."
    new_id = None
    try:
        rows = live.db.get_playlist_children(parent)
        added = [r for r in rows if str(r.id) not in before]
        new_id = next(
            (str(r.id) for r in added if r.smart_list == text or (created and r.id == created.id)),
            None,
        )
        if set(before) - {str(r.id) for r in rows}:
            # The old list may be gone: the new one must not go as well.
            outcome = "unknown"
        elif new_id is not None:
            outcome = "duplicate"
            _playlist_xml(live)
            live.db.delete_playlist(new_id)
            if _exists(live, new_id) is False and _xml_node(live, new_id) is None:
                new_id, outcome = None, "unchanged"
    except Exception as exc:  # compiled extension: no contractual error type
        logger.error("op=smart_list_undo id=%s err=%s", new_id, exc)
        if new_id is None:
            outcome = "unknown"
    if outcome == "duplicate":
        detail = f"What was there before is unchanged, but a new list (id {new_id}) was left over."
    elif outcome == "unknown":
        detail = "The state of the library could not be checked."
        if new_id is not None:
            detail += f" The new list has the id {new_id}."
    _refresh(live)
    return SmartListWriteFailed(
        f"The smart playlist was not saved. {detail} {_backup_hint(backups)}",
        outcome,
        backups,
        new_id,
    )


def _backup_hint(backups: list[str]) -> str:
    return (
        "Backup from before the first smart playlist change of this session: "
        f"{Path(backups[0]).name}"
    )


def _remap_profiles(old_id: str, new_id: str) -> int | None:
    """The list is replaced already: profiles that cannot be saved must not fail the call."""
    try:
        return UsbProfileManager.remap_playlist_id(old_id, new_id)
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        logger.error("op=smart_list_remap old=%s new=%s err=%s", old_id, new_id, exc)
        return None


def _refresh(live: LiveRekordboxDB) -> None:
    """Tree cache from the database. A failure here says nothing about the write."""
    try:
        live._refresh_playlist_nodes()
    except Exception as exc:  # compiled extension: no contractual error type
        logger.error("op=smart_list_refresh err=%s", exc)


def _ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


# ---------------------------------------------------- the app's own database layer


def _active_backend() -> str:
    """``own`` or ``rbox``. The switch comes with the own layer, until then it is rbox."""
    try:
        from .rekordbox_backend import active_backend
    except ImportError:
        return "rbox"
    return str(active_backend())


def _update_in_place(
    live: LiveRekordboxDB, pid: str, rule: SmartRule, started: float
) -> ReplaceResult:
    """Change the rule text of row ``pid``. Runs under the caller's ``db_lock()``."""
    text = _rule_text(rule, pid)
    _check_library(live)
    with _reading():
        stored = _smart_row(live, pid).smart_list
    backups = _prepare_write(live)
    try:
        live.db.update_smart_list(pid, text)
        if live.db.get_playlist_by_id(pid).smart_list != text:
            raise RuntimeError("master.db does not hold the rule as it was written")
    except Exception as exc:  # the layer does not exist yet: no error type to name
        logger.error("op=smart_list_update_inplace id=%s err=%s", pid, exc)
        raise _undo_update(live, pid, stored, backups) from exc
    _refresh(live)
    logger.info("op=smart_list_update_inplace id=%s ms=%d", pid, _ms(started))
    return ReplaceResult(pid, pid, False)


def _undo_update(
    live: LiveRekordboxDB, pid: str, stored: str, backups: list[str]
) -> SmartListWriteFailed:
    outcome: Outcome = "unknown"
    try:
        if live.db.get_playlist_by_id(pid).smart_list != stored:
            live.db.update_smart_list(pid, stored)
        if live.db.get_playlist_by_id(pid).smart_list == stored:
            outcome = "unchanged"
    except Exception as exc:  # same: no error type to name
        logger.error("op=smart_list_undo id=%s err=%s", pid, exc)
    detail = (
        "The list keeps its old rule."
        if outcome == "unchanged"
        else "The state of the list could not be checked."
    )
    return SmartListWriteFailed(
        f"The new rule was not saved. {detail} {_backup_hint(backups)}", outcome, backups
    )
