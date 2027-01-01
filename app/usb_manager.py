"""
USB Device Manager for Rekordbox Editor Pro.
Handles USB detection, sync profiles, smart synchronization, and device management.
"""

import ctypes
import errno
import hashlib
import json
import logging
import math
import os
import re
import shutil
import socket
import string
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
from collections import Counter, deque
from collections.abc import Collection, Generator, Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import contextmanager, suppress
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Any, ClassVar

import psutil

if TYPE_CHECKING:
    from .library_source import LibrarySource
    from .usb_metadata_sync import WriteStart

if sys.platform == "win32":
    _windll = ctypes.windll
    _get_last_error = ctypes.GetLastError

logger = logging.getLogger(__name__)
# Req 28: Dedicated rotating file handler for USB module to prevent unbounded log growth
try:
    usb_log_handler = RotatingFileHandler(
        "usb_sync.log", maxBytes=5 * 1024 * 1024, backupCount=2, encoding="utf-8"
    )
    usb_log_handler.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - %(message)s"))
    logger.addHandler(usb_log_handler)
except Exception:
    pass

# Playlist names that should NEVER be propagated to a USB stick.
# Lowercased + matched case-insensitively. The "Import" playlist is auto-
# created by ImportManager for every locally imported file — it's a working-
# memory bucket and would just clutter the CDJ playlist menu.
EXCLUDED_USB_PLAYLISTS: frozenset = frozenset({"import"})


def _drive_letter(drive: str) -> str | None:
    """Single drive letter from a caller-supplied drive string, or ``None``.

    Both Windows drive paths get spliced into PowerShell command strings, so a
    lenient strip is not enough — quotes, semicolons and ``#`` survive
    ``rstrip`` and turn ``ParseName('{d}:')`` into arbitrary code execution.
    Anything that is not exactly one ASCII letter is rejected outright.
    """
    if not drive:
        return None
    candidate = drive.strip().rstrip("\\").rstrip("/").rstrip(":")
    return candidate.upper() if re.fullmatch(r"[A-Za-z]", candidate) else None


def _is_folder_path(drive: str) -> bool:
    """True for a folder used as a stick (``C:\\test\\stick``, ``/media/cdj``), not a drive root.

    Read with Windows rules on every OS: ``G:``, ``G:\\`` and ``G:/`` have no name part.
    """
    return _drive_letter(drive) is None and bool(PureWindowsPath(drive or "").name)


def _stick_root(drive: str) -> Path | None:
    """The root of a stick (drive or folder), None when nothing is there. Creates nothing."""
    letter = _drive_letter(drive)
    root = f"{letter}:\\" if letter else drive
    # os.path.isdir: a reader without a medium counts as absent instead of raising.
    return Path(root) if root and os.path.isdir(root) else None


class StickNotConnectedError(Exception):
    """The profile's stick is not in a fresh scan; its stored drive letter must not be used."""

    def __init__(self, label: str) -> None:
        super().__init__(
            f"Stick '{label}' is not connected. Plug it in and scan again. Nothing was changed."
        )


class StickUnclearError(StickNotConnectedError):
    """The stored drive hangs and another drive has the id: that one may be an image copy."""

    def __init__(self, label: str, stored: str, found: str) -> None:
        Exception.__init__(
            self,
            f"Drive {stored} of stick '{label}' does not answer, and {found} has the same ID. "
            f"Unplug the wrong one and scan again. Nothing was changed.",
        )


class NoStickToInitializeError(StickNotConnectedError):
    """Nothing is at the drive or folder that should get a new library."""

    def __init__(self, drive: str) -> None:
        shown = drive.strip().rstrip("\\/") or "no drive given"
        Exception.__init__(self, f"Stick not connected ({shown}). Plug it in and scan again.")


class DuplicateStickIdError(Exception):
    """Two connected volumes share a serial (one is an image of the other): no way to pick."""

    def __init__(self) -> None:
        super().__init__("Two connected sticks have the same ID, unplug one. Nothing was changed.")


class StickSwappedError(Exception):
    """During a sync the drive stopped being the stick the sync was started for."""

    def __init__(self, label: str) -> None:
        super().__init__(
            f"Stick '{label}' was removed or replaced during the sync. "
            f"The sync was stopped; plug it in again and sync once more."
        )


# The XML writer: audio files between two looks at the drive's serial
# (`UsbSyncEngine.check_stick`). The OneLibrary writer looks before each track.
_CHECK_STICK_EVERY_FILES = 5


# STORAGE_BUS_TYPE (winioctl.h) -> the names PowerShell's Get-Disk prints.
_STORAGE_BUS_NAMES = {
    0: "Unknown",
    1: "SCSI",
    2: "ATAPI",
    3: "ATA",
    4: "1394",
    5: "SSA",
    6: "Fibre Channel",
    7: "USB",
    8: "RAID",
    9: "iSCSI",
    10: "SAS",
    11: "SATA",
    12: "SD",
    13: "MMC",
    14: "Virtual",
    15: "File Backed Virtual",
    16: "Spaces",
    17: "NVMe",
    18: "SCM",
    19: "UFS",
}
_IOCTL_STORAGE_QUERY_PROPERTY = 0x002D1400
_FILE_SHARE_READ_WRITE = 0x1 | 0x2
_OPEN_EXISTING = 3


class _StoragePropertyQuery(ctypes.Structure):
    _fields_ = [
        ("PropertyId", ctypes.c_int),  # StorageDeviceProperty = 0
        ("QueryType", ctypes.c_int),  # PropertyStandardQuery = 0
        ("AdditionalParameters", ctypes.c_ubyte * 1),
    ]


class _StorageDeviceDescriptor(ctypes.Structure):
    _fields_ = [
        ("Version", ctypes.c_ulong),
        ("Size", ctypes.c_ulong),
        ("DeviceType", ctypes.c_ubyte),
        ("DeviceTypeModifier", ctypes.c_ubyte),
        ("RemovableMedia", ctypes.c_ubyte),
        ("CommandQueueing", ctypes.c_ubyte),
        ("VendorIdOffset", ctypes.c_ulong),
        ("ProductIdOffset", ctypes.c_ulong),
        ("ProductRevisionOffset", ctypes.c_ulong),
        ("SerialNumberOffset", ctypes.c_ulong),
        ("BusType", ctypes.c_int),
        ("RawPropertiesLength", ctypes.c_ulong),
        ("RawDeviceProperties", ctypes.c_ubyte * 1),
    ]


def _bus_type_ioctl(drive: str) -> str | None:
    """Bus type ("USB", "NVMe", …) of the disk behind a drive letter, or None.

    IOCTL_STORAGE_QUERY_PROPERTY on the volume handle: well under a millisecond,
    where Get-Disk + Get-Partition cost two PowerShell starts (~4 s per scan).
    Zero access rights are enough for this query, so it needs no admin.
    """
    if sys.platform != "win32":
        return None
    letter = _drive_letter(drive)
    if letter is None:
        return None
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    k32.DeviceIoControl.restype = wintypes.BOOL
    k32.DeviceIoControl.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
    ]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]

    handle = k32.CreateFileW(
        f"\\\\.\\{letter}:", 0, _FILE_SHARE_READ_WRITE, None, _OPEN_EXISTING, 0, None
    )
    if handle in (None, wintypes.HANDLE(-1).value):
        return None
    try:
        query = _StoragePropertyQuery(0, 0)
        desc = _StorageDeviceDescriptor()
        returned = wintypes.DWORD(0)
        ok = k32.DeviceIoControl(
            handle,
            _IOCTL_STORAGE_QUERY_PROPERTY,
            ctypes.byref(query),
            ctypes.sizeof(query),
            ctypes.byref(desc),
            ctypes.sizeof(desc),
            ctypes.byref(returned),
            None,
        )
        if not ok or returned.value < _StorageDeviceDescriptor.BusType.offset + 4:
            return None
        return _STORAGE_BUS_NAMES.get(desc.BusType, "Unknown")
    finally:
        k32.CloseHandle(handle)


# GetDriveTypeW return values.
DRIVE_UNKNOWN, DRIVE_NO_ROOT_DIR, DRIVE_REMOVABLE, DRIVE_FIXED = 0, 1, 2, 3
DRIVE_REMOTE, DRIVE_CDROM, DRIVE_RAMDISK = 4, 5, 6

# REMOVABLE *and* FIXED are both accepted: modern USB sticks and SD readers
# routinely enumerate as FIXED, so excluding type 3 would break the app's whole
# purpose. The gate's job is to refuse the things that are never a target.
_FORMATTABLE_DRIVE_TYPES = frozenset({DRIVE_REMOVABLE, DRIVE_FIXED})


def _root_backing_devices() -> set[str]:
    """Block devices that carry ``/``, from /proc/mounts. Empty if unreadable."""
    devices: set[str] = set()
    try:
        with open("/proc/mounts", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 2 and parts[1] == "/" and parts[0].startswith("/dev/"):
                    devices.add(parts[0])
    except OSError:
        return devices
    # /dev/sda1 carries / -> formatting /dev/sda destroys it too.
    for dev in list(devices):
        devices.add(dev.rstrip("0123456789"))
    return devices


def _refuse_reason_posix(drive: str) -> str | None:
    """POSIX counterpart: the format path here takes a block device path
    (``/dev/sdb1``), not a drive letter, so the Windows checks do not apply."""
    path = str(drive or "").strip()
    if not path:
        return "Invalid drive."
    if not path.startswith("/dev/") or len(path) <= len("/dev/"):
        return f"Refusing to format {path!r} — expected a block device path like /dev/sdb1."
    root_devices = _root_backing_devices()
    if path.rstrip("/") in root_devices:
        return f"Refusing to format {path} — it carries the root filesystem."
    return None


def refuse_reason_for_format(drive: str) -> str | None:
    """Why ``drive`` must not be formatted, or None if it may be.

    Neither the format routes nor UsbActions.format_drive asked anything about
    the target beyond "does the path exist", and the existing
    `_get_removable_drives()` helper is not a safety gate — it deliberately
    returns FIXED drives too and was never called from the format path. A
    direct API call or a UI refactor could therefore wipe an internal disk.

    This cannot distinguish a USB stick from an internal data disk (Windows
    reports both as FIXED), so it is a floor, not a guarantee: it refuses the
    system volume, network shares, CD/DVD and RAM disks. The typed-phrase
    confirmation stays the primary defence.
    """
    if sys.platform != "win32":
        return _refuse_reason_posix(drive)

    letter = _drive_letter(drive)
    if letter is None:
        return "Invalid drive."

    system_root = os.environ.get("SYSTEMROOT") or os.environ.get("WINDIR") or ""
    system_letter = _drive_letter(system_root[:2]) if len(system_root) >= 2 else None
    if system_letter and letter == system_letter:
        return f"Refusing to format the system drive {letter}:."

    try:
        drive_type = _windll.kernel32.GetDriveTypeW(f"{letter}:\\")
    except OSError as e:
        logger.warning("format gate: GetDriveTypeW failed for %s: %s", letter, e)
        return f"Could not determine the drive type of {letter}: — refusing to format."

    if drive_type not in _FORMATTABLE_DRIVE_TYPES:
        names = {
            DRIVE_UNKNOWN: "an unrecognised device",
            DRIVE_NO_ROOT_DIR: "not a mounted volume",
            DRIVE_REMOTE: "a network share",
            DRIVE_CDROM: "an optical drive",
            DRIVE_RAMDISK: "a RAM disk",
        }
        what = names.get(drive_type, f"drive type {drive_type}")
        return f"Refusing to format {letter}: — it is {what}."
    return None


def _is_excluded_playlist(name: str) -> bool:
    return (name or "").strip().lower() in EXCLUDED_USB_PLAYLISTS


#: The file in the root of a stick that keeps a second writer out.
_LOCK_NAME = ".rbep_sync_lock"
#: After this long a lock nobody can vouch for no longer counts.
_LOCK_STALE_S = 600
#: Two readings of one process start may differ by this much (Linux derives it from the clock).
_LOCK_START_SLACK_S = 2.0
#: Sticks this process is writing to right now (`_stick_key`).
_running_sticks: set[str] = set()
# Reentrant: the garbage collector may close an abandoned sync generator at any point.
_running_guard = threading.RLock()


class StickLockedError(Exception):
    """A sync or reset holds the stick, or one did a moment ago and did not finish."""


def _stick_key(root: Path) -> str:
    """One name per stick folder, whatever spelling, link or `subst` drive leads there."""
    return os.path.normcase(os.path.realpath(root))


def _computer_key() -> str:
    """Tells computers apart in the lock file without writing the computer's name on a stick."""
    return hashlib.sha256(socket.gethostname().encode("utf-8", "replace")).hexdigest()[:12]


def _process_start(pid: int) -> float | None:
    """Start time of a running process, None when it cannot be read. NoSuchProcess: it is gone."""
    try:
        return float(psutil.Process(pid).create_time())
    except psutil.NoSuchProcess:
        raise
    except (psutil.Error, OSError, ValueError, OverflowError) as exc:
        logger.debug("usb_manager: start time of process %s not readable (%s)", pid, exc)
        return None


def _lock_owner_state(text: str) -> str:
    """`dead`, `alive` or `unknown` for the process that wrote this lock.

    The caller has made sure that this process runs no sync on the stick, so a lock of
    our own pid is a leftover: of a stick pulled earlier, or of a process before us that
    had the same pid.
    """
    try:
        lock = json.loads(text)
    except ValueError:
        return "unknown"
    if not isinstance(lock, dict) or lock.get("computer") != _computer_key():
        return "unknown"
    pid, started = lock.get("pid"), lock.get("started")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return "unknown"
    if pid == os.getpid():
        return "dead"
    try:
        now_there = _process_start(pid)
    except psutil.NoSuchProcess:
        return "dead"
    if now_there is None or not isinstance(started, (int, float)):
        return "unknown"
    return "alive" if abs(now_there - started) <= _LOCK_START_SLACK_S else "dead"


def _clear_left_lock(lock_file: Path) -> None:
    """Remove a lock whose sync is over. StickLockedError while it may still be running."""
    try:
        age = time.time() - lock_file.stat().st_mtime
        text = lock_file.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return
    except OSError as exc:
        raise StickLockedError(
            f"This stick is locked and its lock file cannot be read ({exc.strerror or exc}). "
            f"Delete the file {_LOCK_NAME} on the stick and try again."
        ) from exc
    owner = _lock_owner_state(text)
    if owner == "alive":
        raise StickLockedError(
            "This stick is locked: another running copy of this app is writing to it. "
            "Wait until it has finished, or close it, then try again."
        )
    if owner == "unknown" and age <= _LOCK_STALE_S:
        minutes = max(1, math.ceil(min(_LOCK_STALE_S, _LOCK_STALE_S - age) / 60))
        raise StickLockedError(
            "This stick is locked by a sync that is still running elsewhere or was cut off. "
            f"Try again in {minutes} min. If no other sync is running, delete the file "
            f"{_LOCK_NAME} on the stick to go on at once."
        )
    logger.warning("usb_manager: lock of a sync that is over taken over (owner %s)", owner)
    try:
        lock_file.unlink(missing_ok=True)
    except OSError as exc:
        raise StickLockedError(
            f"This stick is locked by a sync that was cut off, and its lock file cannot be "
            f"removed ({exc.strerror or exc}). Delete the file {_LOCK_NAME} on the stick."
        ) from exc


def _write_lock(lock_file: Path) -> str:
    """Create the lock file, never over an existing one. Returns what it holds."""
    try:
        started = _process_start(os.getpid())
    except psutil.NoSuchProcess:
        started = None
    text = json.dumps(
        {
            "computer": _computer_key(),
            "pid": os.getpid(),
            "started": started,
            "time": datetime.now().isoformat(timespec="microseconds"),
        }
    )
    data = text.encode("utf-8")
    # No buffered file: it would write the same text again on close and raise there.
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    fd = os.open(lock_file, flags, 0o666)
    try:
        if os.write(fd, data) != len(data):
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
    except OSError as exc:
        # A full stick still takes an empty file, which locks by its age alone.
        logger.warning("usb_manager: lock file without an owner (%s)", exc)
        os.ftruncate(fd, 0)
        return ""
    finally:
        os.close(fd)
    return text


@contextmanager
def locked_sync(usb_root: Path) -> Generator[None, None, None]:
    """One writer per stick (Req 24), in this process and across processes.

    The lock file names its owner. A lock whose process is gone (crash, pulled stick) is
    taken over at once; one nobody can vouch for (another computer, empty, unreadable)
    keeps the stick closed for `_LOCK_STALE_S`. StickLockedError when it is taken.
    """
    letter = _drive_letter(str(usb_root))
    root = Path(f"{letter}:\\") if letter else Path(usb_root)
    lock_file = root / _LOCK_NAME
    key = _stick_key(root)
    with _running_guard:
        if key in _running_sticks:
            raise StickLockedError(
                "This stick is locked: a sync or reset is already running on it. "
                "Wait until it has finished, then try again."
            )
        _running_sticks.add(key)
    try:
        _clear_left_lock(lock_file)
        try:
            mark = _write_lock(lock_file)
        except FileExistsError as exc:
            raise StickLockedError(
                "This stick is locked: another sync has just started on it. "
                "Wait until it has finished, then try again."
            ) from exc
        try:
            yield
        finally:
            # A pulled stick is no error of its own, and a stick swapped in on the same
            # letter may carry a lock that is not ours.
            try:
                if lock_file.read_text(encoding="utf-8", errors="replace") == mark:
                    lock_file.unlink()
            except OSError as exc:
                logger.debug("usb_manager: lock_file release failed (%s)", exc)
    finally:
        with _running_guard:
            _running_sticks.discard(key)


# --- USB Detection ---


class UsbDetector:
    """Scans Windows drives for Rekordbox-formatted USB devices."""

    PIONEER_MARKER = "PIONEER"
    RB_DB_PATH = "PIONEER/rekordbox/exportLibrary.db"
    LEGACY_PDB = "PIONEER/rekordbox/export.pdb"

    # USB scan resilience (see scan()). The USB view used to appear to
    # "load forever" when a drive was slow/unresponsive (empty card-reader
    # slot, stale mount). A short TTL cache collapses the several
    # near-simultaneous callers (devices endpoint, profile auto-create,
    # settings view); a per-drive probe timeout skips one bad drive instead
    # of stalling the whole scan.
    _scan_cache = None  # (monotonic_ts, list[dict]) | None
    _scan_lock = threading.Lock()
    _SCAN_TTL_SEC = 3.0
    _PROBE_TIMEOUT_SEC = 4.0
    # Probes that outlived their scan. Guarded by _scan_lock.
    _hung_probes: ClassVar[dict[str, Future]] = {}

    # 32-byte device-identification blob accepted by CDJ-2000NXS2 / CDJ-3000.
    # Some firmware revisions check for this file before mounting the stick as
    # a Rekordbox device. Format is "PIONEER DEVICE" + null padding to 32 bytes.
    DEVICE_PIONEER_MAGIC = b"PIONEER DEVICE"
    DEVICE_PIONEER_SIZE = 32

    @classmethod
    def _write_device_pioneer(cls, pioneer_path: Path) -> None:
        """Create /PIONEER/DEVICE.PIONEER if missing. Never overwrites."""
        target = pioneer_path / "DEVICE.PIONEER"
        if target.exists():
            return
        try:
            blob = cls.DEVICE_PIONEER_MAGIC + b"\x00" * (
                cls.DEVICE_PIONEER_SIZE - len(cls.DEVICE_PIONEER_MAGIC)
            )
            target.write_bytes(blob)
            logger.info(f"Wrote DEVICE.PIONEER marker at {target}")
        except Exception as e:
            logger.warning(f"Failed to write DEVICE.PIONEER at {target}: {e}")

    @staticmethod
    def _get_removable_drives() -> list[str]:
        """Get all removable drive letters on Windows."""
        drives = []
        try:
            bitmask = _windll.kernel32.GetLogicalDrives()
            for i, letter in enumerate(string.ascii_uppercase):
                if bitmask & (1 << i):
                    drive = f"{letter}:\\"
                    try:
                        drive_type = _windll.kernel32.GetDriveTypeW(drive)
                        # 2 = REMOVABLE, 3 = FIXED
                        # Modern USB/SD can be 3. We filter internal disks in scan().
                        if drive_type in [2, 3]:
                            drives.append(drive)
                    except Exception:
                        pass
        except Exception as e:
            logger.error(f"Drive enumeration failed: {e}")
        return drives

    @staticmethod
    def _get_volume_info(drive: str) -> dict:
        """Get volume label and serial number for a drive."""
        try:
            vol_name = ctypes.create_unicode_buffer(1024)
            serial = ctypes.c_ulong()
            max_len = ctypes.c_ulong()
            flags = ctypes.c_ulong()
            fs_name = ctypes.create_unicode_buffer(1024)
            _windll.kernel32.GetVolumeInformationW(
                drive,
                vol_name,
                1024,
                ctypes.byref(serial),
                ctypes.byref(max_len),
                ctypes.byref(flags),
                fs_name,
                1024,
            )
            return {
                "label": vol_name.value or "USB Drive",
                "serial": serial.value,
                "filesystem": fs_name.value,
            }
        except Exception as e:
            logger.warning(f"Could not read volume info for {drive}: {e}")
            return {"label": "Unknown", "serial": 0, "filesystem": "Unknown"}

    @staticmethod
    def _device_id(drive: str, serial: int) -> str:
        """The id profiles are stored under. `drive` as ``E:\\``; it counts without a serial."""
        return hashlib.md5(str(serial or drive).encode()).hexdigest()[:12]

    @classmethod
    def read_device_id(cls, drive: str) -> str | None:
        """Id of what is mounted on this drive root right now, None when nothing answers.

        Reads the volume serial only: no scan, no write test, no database opened.
        """
        # Per thread, as in `_probe_drive`: an empty card slot must not open a dialog.
        with suppress(Exception):
            _windll.kernel32.SetThreadErrorMode(0x0001, None)
        vol = cls._get_volume_info(drive)
        if not vol["serial"] and vol["filesystem"] in ("", "Unknown"):
            return None
        return cls._device_id(drive, vol["serial"])

    @staticmethod
    def _get_drive_size(drive: str) -> dict:
        """Get total and free space for a drive."""
        try:
            total, used, free = shutil.disk_usage(drive)
            return {"total": total, "used": used, "free": free}
        except Exception:
            return {"total": 0, "used": 0, "free": 0}

    @classmethod
    def is_rekordbox_usb(cls, drive: str) -> bool:
        """Check if a drive has a PIONEER/rekordbox structure."""
        return (Path(drive) / cls.PIONEER_MARKER).is_dir()

    @staticmethod
    def _get_bus_types() -> dict[str, str]:
        """Fetch Windows bus types (USB, NVMe, SATA) for each drive letter."""
        import json
        import subprocess

        try:
            CREATE_NO_WINDOW = 0x08000000
            ps_cmd = "Get-Disk | Select-Object Number, BusType | ConvertTo-Json -Compress"
            output = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                text=True,
                creationflags=CREATE_NO_WINDOW,
                timeout=10,
            )
            disks = json.loads(output)
            if isinstance(disks, dict):
                disks = [disks]

            ps_part = (
                "Get-Partition | Select-Object DiskNumber, DriveLetter | ConvertTo-Json -Compress"
            )
            out_part = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", ps_part],
                text=True,
                creationflags=CREATE_NO_WINDOW,
                timeout=10,
            )
            parts = json.loads(out_part)
            if isinstance(parts, dict):
                parts = [parts]

            bus_map = {}
            disk_bus = {d["Number"]: d["BusType"] for d in disks}
            for p in parts:
                dl = p.get("DriveLetter")
                if dl and str(dl).strip():
                    letter = f"{dl}:\\"
                    bus_map[letter] = disk_bus.get(p["DiskNumber"])
            return bus_map
        except subprocess.TimeoutExpired as e:
            logger.error("usb_manager: PowerShell bus-type query timed out (%s)", e)
            return {}
        except Exception as e:
            logger.error(f"Failed to get bus types: {e}")
            return {}

    @classmethod
    def _bus_type_for(cls, drive: str, bus_types: dict) -> str:
        """Bus type of one drive: given map, else the IOCTL, else PowerShell."""
        known = bus_types.get(drive)
        if known:
            return known
        try:
            found = _bus_type_ioctl(drive)
        except (OSError, AttributeError, ValueError) as e:
            logger.debug("usb scan: bus-type IOCTL failed for %s: %s", drive, e)
            found = None
        if found is None:
            found = cls._get_bus_types().get(drive)
        return found or "Unknown"

    @classmethod
    def scan(cls) -> list[dict]:
        """Scan all removable drives and return Rekordbox USB info.

        Short-TTL cached: the USB view fires several near-simultaneous
        callers (devices endpoint, profile auto-create, settings view).
        Caching collapses them to one real scan and stops a slow scan from
        being paid three times back-to-back. A fresh scan runs once the
        cache expires (``_SCAN_TTL_SEC``).

        The lock makes parallel callers (the USB view requests devices and
        profiles at once) wait for one scan instead of each running their own.
        The timestamp is taken after the scan: stamped before it, a scan slower
        than the TTL was stale on arrival and the next caller scanned again.
        """
        with cls._scan_lock:
            cached = cls._scan_cache
            if cached and (time.monotonic() - cached[0]) < cls._SCAN_TTL_SEC:
                return cached[1]
            devices = cls._scan_uncached()
            cls._scan_cache = (time.monotonic(), devices)
            return devices

    @classmethod
    def rescan(cls) -> list[dict]:
        """Scan without the cache. Waits for a running scan first, whose data may be older."""
        with cls._scan_lock:
            cls._scan_cache = None
        return cls.scan()

    @classmethod
    def find_connected(cls, device_id: str) -> dict | None:
        """The one device with this id in a fresh scan, None when absent.

        Raises DuplicateStickIdError, see `only_hit`.
        """
        return cls.only_hit(cls.rescan(), device_id)

    @staticmethod
    def only_hit(devices: list[dict], device_id: str) -> dict | None:
        """The one device with this id among `devices`, None when absent.

        The id comes from the volume serial, which an image copy shares. Raises
        DuplicateStickIdError then: the first hit could be the stick nobody picked.
        """
        hits = [d for d in devices if d["device_id"] == device_id]
        if len(hits) > 1:
            logger.warning(
                "usb scan: id %s is on several drives: %s", device_id, [d["drive"] for d in hits]
            )
            raise DuplicateStickIdError
        return hits[0] if hits else None

    @classmethod
    def is_hanging(cls, drive: str) -> bool:
        """True when the last scan got no answer from this drive (``F:`` or ``F:\\``).

        A drive that is gone by now does not count, even if its probe never ended.
        """
        wanted = drive.rstrip("\\/")
        return any(d.rstrip("\\/") == wanted for d in cls._hung_probes) and any(
            d.rstrip("\\/") == wanted for d in cls._get_removable_drives()
        )

    @classmethod
    def _scan_uncached(cls) -> list[dict]:
        """Probe every removable drive; the whole scan ends after ``_PROBE_TIMEOUT_SEC``.

        Drives are probed in parallel worker threads so one unresponsive
        drive (empty card-reader slot, stale network/USB mount) is skipped
        instead of stalling the scan — the root cause of the USB view
        appearing to "load forever". Its thread is left behind, and the drive is
        skipped until that probe ends: no pile of threads, no two probes at once.
        """
        cls._hung_probes = {d: f for d, f in cls._hung_probes.items() if not f.done()}
        if cls._hung_probes:
            logger.warning("usb scan: still unresponsive, skipped: %s", list(cls._hung_probes))
        drives = [d for d in cls._get_removable_drives() if d not in cls._hung_probes]
        if not drives:
            logger.info("Scan complete. Found 0 total devices.")
            return []

        # Bus types are looked up per drive, and only for fixed drives that hold
        # a PIONEER folder (_probe_drive). Fetching them all up front through
        # PowerShell cost ~4 s per scan, with or without a stick.
        bus_types: dict[str, str] = {}
        devices = []
        # No `with`: leaving that block waits for the hung threads too.
        pool = ThreadPoolExecutor(max_workers=len(drives), thread_name_prefix="usb-probe")
        try:
            futures = {pool.submit(cls._probe_drive, d, bus_types): d for d in drives}
            deadline = time.monotonic() + cls._PROBE_TIMEOUT_SEC
            for fut, drive in futures.items():
                try:
                    info = fut.result(timeout=max(0.0, deadline - time.monotonic()))
                    if info:
                        devices.append(info)
                except FutureTimeout:
                    cls._hung_probes[drive] = fut
                    logger.warning(
                        "usb scan: probe for %s exceeded %ss — skipping (unresponsive drive)",
                        drive,
                        cls._PROBE_TIMEOUT_SEC,
                    )
                except Exception as e:
                    logger.warning("usb scan: probe for %s failed: %s", drive, e)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

        logger.info(f"Scan complete. Found {len(devices)} total devices.")
        return devices

    @classmethod
    def _probe_drive(cls, drive: str, bus_types: dict) -> dict | None:
        """Probe one drive → device dict, or None to skip it.

        Runs in a worker thread (see ``_scan_uncached``) under a per-drive
        timeout. Sets ``SEM_FAILCRITICALERRORS`` on *this* thread first —
        the error mode is per-thread, so it must be set inside the worker —
        so an empty/unreadable removable drive fails fast instead of
        blocking on the Windows critical-error dialog/wait.
        """
        # SEM_FAILCRITICALERRORS = 0x0001 — no "insert disk" dialog/wait.
        with suppress(Exception):
            _windll.kernel32.SetThreadErrorMode(0x0001, None)

        drive_type = _windll.kernel32.GetDriveTypeW(drive)
        is_rb = cls.is_rekordbox_usb(drive)
        bus_type = bus_types.get(drive, "Unknown")

        # Fixed drives (type 3) only count when they hold Rekordbox data AND sit on
        # a USB bus — internal NVMe/SATA disks never show up as sticks, even with
        # a PIONEER folder. The rekordbox check runs first because it is a cheap
        # stat; the bus is queried only for the drives that pass it.
        if drive_type == 3:
            if not is_rb:
                logger.debug(f"Skipping fixed drive without Rekordbox structure: {drive}")
                return None
            bus_type = cls._bus_type_for(drive, bus_types)
            if bus_type != "USB":
                logger.debug(f"Skipping fixed internal drive {drive} (BusType: {bus_type})")
                return None

        logger.info(f"Scanning drive {drive}: type={drive_type}, bus={bus_type}, is_rb={is_rb}")

        vol = cls._get_volume_info(drive)
        size = cls._get_drive_size(drive)

        # Req 29: Detect Ghost Drives
        if size["total"] == 0 and size["free"] == 0:
            logger.debug(f"Skipping ghost drive or unreadable media: {drive}")
            return None

        # Req 12 & 21: Check write protections and permissions strictly
        is_writable = False
        try:
            test_file = Path(drive) / ".rbep_write_test"
            test_file.write_text("test")
            test_file.unlink()
            is_writable = True
        except OSError:
            is_writable = False

        # Fallback for label if empty. Pre-extract the trimmed drive
        # letter because Python 3.10 f-strings can't contain backslash
        # escapes inside expression braces (added in 3.12).
        trimmed_drive = drive.strip(":\\")
        label = vol["label"] or f"USB Drive ({trimmed_drive})"

        device_id = cls._device_id(drive, vol["serial"])
        db_path = Path(drive) / cls.RB_DB_PATH if is_rb else None
        has_legacy = (Path(drive) / cls.LEGACY_PDB).exists() if is_rb else False

        # Cheap track count from exportLibrary.db when present.
        # rbox opens the SQLCipher DB and we count rows lazily — wrapped
        # in try/except because Rekordbox may hold a read handle on it
        # which can cause transient open failures.
        track_count = 0
        try:
            l1_path = Path(drive) / "PIONEER" / "rekordbox" / "exportLibrary.db"
            if l1_path.exists():
                import rbox as _rbox

                _onedb = _rbox.OneLibrary(str(l1_path))
                track_count = sum(
                    1
                    for c in _onedb.get_contents()
                    if not (c.title or "").startswith("__placeholder_")
                )
        except Exception as e:
            logger.debug(f"track_count probe failed for {drive}: {e}")

        dev_info = {
            "device_id": device_id,
            "drive": drive.rstrip("\\"),
            "label": label,
            "serial": vol["serial"],
            "filesystem": vol["filesystem"],
            "is_rekordbox": is_rb,
            "is_writable": is_writable,
            "has_legacy_pdb": has_legacy,
            "has_export_db": db_path.exists() if db_path else False,
            "track_count": track_count,
            "total_space": size["total"],
            "used_space": size["used"],
            "free_space": size["free"],
        }
        logger.info(f"Found USB device: {dev_info}")
        return dev_info

    @classmethod
    def initialize_usb(cls, drive: str) -> bool:
        """Creates the PIONEER/rekordbox directory structure on the drive.

        Raises NoStickToInitializeError when the drive or folder is not there (nothing is
        created then); any other failure goes to the caller as it is.
        """
        root = _stick_root(drive)
        if root is None:
            logger.warning("Initialize: nothing at %r, no library created", drive)
            raise NoStickToInitializeError(drive)

        rb_path = root / cls.PIONEER_MARKER / "rekordbox"
        rb_path.mkdir(parents=True, exist_ok=True)

        # NOTE: F: drive Pioneer reference does NOT have a `.PIONEER`
        # hidden folder nor a `DEVICE.PIONEER` marker file — both were
        # speculative workarounds we added based on a forum post.
        # Real Rekordbox-exported sticks just have:
        #   /PIONEER/{MYSETTING.DAT, MYSETTING2.DAT, DJMMYSETTING.DAT,
        #             DEVSETTING.DAT, djprofile.nxs, rekordbox/, Artwork/,
        #             USBANLZ/, extracted/}
        # /Contents/<Artist>/<Title>/<file>.m4a
        # We mirror that shape exactly — no extra .PIONEER nor DEVICE.PIONEER.

        # Same valid defaults the sync seeds. Zero-filled files used to land
        # here, and the sync's seeding skipped them as "already present".
        from . import usb_mysettings

        usb_mysettings.write_defaults(root)

        logger.info(f"Initialized Rekordbox library at {rb_path}")

        # Wait briefly so Windows recognizes the directory structure immediately
        time.sleep(1)

        return True


# --- USB Profile Management ---

PROFILES_FILE = Path("usb_profiles.json")


class UsbProfileManager:
    """Manages per-device sync profiles stored on disk."""

    @classmethod
    def _load_all(cls) -> dict:
        try:
            if PROFILES_FILE.exists():
                return json.loads(PROFILES_FILE.read_text(encoding="utf-8"))
        except Exception as e:
            logger.error(f"Failed to load USB profiles: {e}")
        return {"profiles": {}, "settings": {"auto_sync_on_startup": False}}

    @classmethod
    def _save_all(cls, data: dict):
        PROFILES_FILE.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")

    @classmethod
    def get_profiles(cls) -> list[dict]:
        # One scan serves the prune and the connection flag.
        try:
            devices = UsbDetector.scan()
        except Exception as exc:
            logger.warning("[Profiles] scan failed: %s", exc)
            devices = []
        # Auto-prune obvious dupes on every read so the UI never shows
        # the long zombie list users get after several stick reformats.
        try:
            removed = cls.prune_duplicates(devices)
            if removed:
                logger.info("[Profiles] auto-pruned %d duplicate(s)", removed)
        except Exception as exc:
            logger.warning("[Profiles] prune skipped: %s", exc)

        data = cls._load_all()
        profiles = list(data.get("profiles", {}).values())
        # Enrich with connection status
        connected = {d["device_id"] for d in devices}
        for p in profiles:
            p["connected"] = p["device_id"] in connected
        return profiles

    @classmethod
    def get_profile(cls, device_id: str) -> dict | None:
        return cls._load_all().get("profiles", {}).get(device_id)

    @classmethod
    def resolve_connected(cls, device_id: str) -> dict | None:
        """Stored profile with the drive and filesystem its stick has right now.

        Every action on a stick picked by its id goes through here: reset, sync, Sync All,
        sync preview, eject, play history and counts, settings read and write.
        Windows hands a free letter to the next stick, so the stored letter may belong to
        another one: only a fresh scan that finds this ``device_id`` makes a letter usable.
        A drive whose probe timed out is not in the scan and counts as absent. The
        filesystem has to be fresh too: UsbSyncEngine picks the path-length limit from it.

        A profile on a folder never shows up in a scan and is returned as stored.
        None for an unknown id; raises StickNotConnectedError for an absent stick,
        StickUnclearError when the stored drive hangs while another one has this id, and
        DuplicateStickIdError when two connected sticks have this id.
        """
        profile = cls.get_profile(device_id)
        if not profile:
            return None
        dev = UsbDetector.find_connected(device_id)
        label = profile.get("label") or device_id
        stored = profile.get("drive") or ""
        if dev and dev.get("drive"):
            if dev["drive"] != stored and UsbDetector.is_hanging(stored):
                logger.warning(
                    "[Profiles] %s (%s) found on %s, but its stored drive %s hangs: refused",
                    label,
                    device_id,
                    dev["drive"],
                    stored,
                )
                raise StickUnclearError(label, stored, dev["drive"])
            updates = {
                key: dev[key]
                for key in ("drive", "filesystem")
                if dev.get(key) and dev[key] != profile.get(key)
            }
            return cls.save_profile({"device_id": device_id, **updates}) if updates else profile
        if _is_folder_path(stored):
            return profile
        logger.warning(
            "[Profiles] %s (%s) not in the scan, stored drive %s left alone",
            label,
            device_id,
            stored,
        )
        raise StickNotConnectedError(label)

    @classmethod
    def keeps_stored_drive(cls, stored: dict, requested: str | None) -> bool:
        """True when a profile save must not move the stored profile to ``requested``.

        The UI sends the scanned drive along with every playlist or setting change. While
        the stored drive hangs, or two sticks have this id, that can be the drive of an
        image copy: once stored, `resolve_connected` could not tell it from the original.
        Scans only when the request brings another drive.
        """
        drive = stored.get("drive")
        if not drive or requested == drive:
            return False
        hits = [d for d in UsbDetector.scan() if d["device_id"] == stored["device_id"]]
        if len(hits) < 2 and not UsbDetector.is_hanging(drive):
            return False
        logger.warning(
            "[Profiles] %s: stored drive %s kept, %s may be a copy",
            stored["device_id"],
            drive,
            requested,
        )
        return True

    @classmethod
    def save_profile(cls, profile: dict) -> dict:
        data = cls._load_all()
        device_id = profile["device_id"]
        existing = data["profiles"].get(device_id, {})
        existing.update(profile)
        # Ensure required fields
        existing.setdefault("type", "Collection")
        existing.setdefault("sync_mode", "full")
        existing.setdefault("sync_playlists", [])
        existing.setdefault("auto_sync", False)
        existing.setdefault("last_sync", None)
        existing.setdefault("created_at", datetime.now().isoformat())
        data["profiles"][device_id] = existing
        cls._save_all(data)
        return existing

    @classmethod
    def delete_profile(cls, device_id: str) -> bool:
        data = cls._load_all()
        if device_id in data.get("profiles", {}):
            del data["profiles"][device_id]
            cls._save_all(data)
            return True
        return False

    @classmethod
    def prune_duplicates(cls, scan_results: list[dict] | None = None) -> int:
        """Collapse duplicate profiles + migrate to current device IDs.

        Windows assigns a NEW volume serial every time a stick is
        reformatted, and our `device_id = md5(serial or drive)[:12]`
        therefore generates a fresh id per format. Two failure modes:

        1. After a reformat the OLD profile (with its sync_playlists,
           last_sync, etc.) gets orphaned — it's not in the scan and the
           connected device has no profile yet. UI renders the old
           profile as "offline" and the connected stick as "no profile".

        2. Repeated reformats grow the profile list unbounded — each old
           serial leaves a zombie entry.

        Two-step policy:
          A. **Migrate** — for each currently-connected device whose
             device_id has no profile, find an existing profile with the
             same (drive, label) and re-key it to the connected id.
             That preserves sync_playlists / last_sync across reformats.
          B. **Prune** — for each (drive, label) group, keep the
             currently-connected profile (post-migrate that's the
             freshly re-keyed one) or fall back to the newest by
             last_sync. Delete the rest, inheriting playlists from the
             newest deleted sibling if the keeper had none.

        `scan_results` is a device list the caller already holds; None scans.

        Returns the number of profiles deleted.
        """
        data = cls._load_all()
        profiles = data.get("profiles", {})

        # Snapshot the live device list once
        if scan_results is None:
            try:
                scan_results = UsbDetector.scan()
            except Exception as e:
                logger.warning("[Profiles] scan failed during prune: %s", e)
                scan_results = []
        scanned_by_id = {d["device_id"]: d for d in scan_results}
        connected_ids = set(scanned_by_id.keys())

        # ── Step A: migrate each connected device with no matching profile
        # ── into the existing same-(drive,label) profile ───────────────
        migrated = 0
        for new_id, dev in list(scanned_by_id.items()):
            if new_id in profiles:
                continue  # device already has a profile — skip
            new_drive = dev.get("drive", "")
            new_label = dev.get("label", "")
            # Find existing profile that matches (drive, label) but has a
            # stale id. Prefer the most-recently-synced match.
            candidates = [
                did
                for did, p in profiles.items()
                if p.get("drive") == new_drive and p.get("label") == new_label
            ]
            if not candidates:
                continue
            old_id = max(
                candidates,
                key=lambda d: profiles[d].get("last_sync") or profiles[d].get("created_at") or "",
            )
            old_profile = profiles.pop(old_id)
            old_profile["device_id"] = new_id
            profiles[new_id] = old_profile
            migrated += 1
            logger.info(
                "[Profiles] migrated %s → %s (drive=%s label=%s, %d playlist(s) preserved)",
                old_id,
                new_id,
                new_drive,
                new_label,
                len(old_profile.get("sync_playlists") or []),
            )

        # Re-build groups after migration
        groups: dict[tuple, list[str]] = {}
        for did, p in profiles.items():
            key = (p.get("drive", ""), p.get("label", ""))
            groups.setdefault(key, []).append(did)

        def _ts(did: str) -> str:
            p = profiles[did]
            return p.get("last_sync") or p.get("created_at") or ""

        # ── Step B: prune non-canonical siblings ───────────────────────
        removed = 0
        for key, dids in groups.items():
            if len(dids) <= 1:
                continue

            connected_in_group = [d for d in dids if d in connected_ids]
            keep_id = connected_in_group[0] if connected_in_group else max(dids, key=_ts)

            # Inherit playlists if keeper has none
            keeper = profiles[keep_id]
            if not keeper.get("sync_playlists"):
                for d in sorted(dids, key=_ts, reverse=True):
                    if d == keep_id:
                        continue
                    if profiles[d].get("sync_playlists"):
                        keeper["sync_playlists"] = profiles[d]["sync_playlists"]
                        logger.info(
                            "[Profiles] inherited %d playlist(s) from %s into %s",
                            len(keeper["sync_playlists"]),
                            d,
                            keep_id,
                        )
                        break

            for stale_id in dids:
                if stale_id == keep_id:
                    continue
                del profiles[stale_id]
                removed += 1
            logger.info(
                "[Profiles] kept %s, pruned %d sibling(s) (drive=%s label=%s)",
                keep_id,
                len(dids) - 1,
                key[0],
                key[1],
            )

        if migrated or removed:
            data["profiles"] = profiles
            cls._save_all(data)
            logger.info("[Profiles] prune summary: migrated=%d removed=%d", migrated, removed)
        return removed

    @classmethod
    def get_settings(cls) -> dict:
        return cls._load_all().get("settings", {"auto_sync_on_startup": False})

    @classmethod
    def save_settings(cls, settings: dict):
        data = cls._load_all()
        data["settings"] = settings
        cls._save_all(data)

    @classmethod
    def get_usb_contents(cls, device_id: str) -> dict[str, list[dict]]:
        """Fetches tracks from both Library One (DeviceSQL) and Library Legacy (Legacy PDB/XML).

        Raises DuplicateStickIdError when two connected sticks have this id. Reads only, so
        the scan of the last seconds is enough: a fresh one opens every stick's database.
        """
        device = UsbDetector.only_hit(UsbDetector.scan(), device_id)
        if not device:
            return {
                "library_one": [],
                "library_legacy": [],
                "library_one_status": "not_found",
                "library_legacy_status": "not_found",
            }

        drive = Path(device["drive"])
        l1_path = drive / "PIONEER" / "rekordbox" / "exportLibrary.db"
        l_xml_path = drive / "PIONEER" / "rekordbox.xml"
        l_pdb_path = drive / "PIONEER" / "rekordbox" / "export.pdb"

        results = {"library_one": [], "library_legacy": []}
        statuses = {"library_one_status": "empty", "library_legacy_status": "empty"}

        # --- Library One (modern OneLibrary, SQLCipher-encrypted) ---
        # Plain sqlite3 cannot open SQLCipher; use rbox.OneLibrary instead.
        # Reader output also gathers playlist tree so the UI can show what
        # was actually written (mirrors the legacy XML view).
        legacy_one_playlists: list = []
        if l1_path.exists():
            onedb = None
            try:
                import rbox as _rbox

                onedb = _rbox.OneLibrary(str(l1_path))
                # Build artist + album lookup once so we don't N+1 each track
                artist_lookup = {a.id: a.name for a in onedb.get_artists() if a.name}
                album_lookup = {a.id: a.name for a in onedb.get_albums() if a.name}
                for c in onedb.get_contents():
                    artist_id = getattr(c, "artist_id", None)
                    album_id = getattr(c, "album_id", None)
                    results["library_one"].append(
                        {
                            "ID": str(c.id),
                            "Title": c.title or "",
                            "ArtistName": artist_lookup.get(artist_id, "") if artist_id else "",
                            "Album": album_lookup.get(album_id, "") if album_id else "",
                            "BPM": int(c.bpmx100 or 0),  # already × 100
                            "Duration": int(c.length or 0),
                            "FolderPath": str(Path(c.path or "").parent).replace("\\", "/"),
                            "FileNameL": Path(c.path or "").name,
                            "TotalTime": int(c.length or 0),
                        }
                    )
                # Walk playlist tree (ordered by parent → seq)
                pls_by_id = {p.id: p for p in onedb.get_playlists()}
                children_by_parent = {}
                for p in pls_by_id.values():
                    pid = getattr(p, "parent_id", 0) or 0
                    children_by_parent.setdefault(pid, []).append(p)

                def _walk_one(parent_id, parent_name):
                    for child in sorted(
                        children_by_parent.get(parent_id, []),
                        key=lambda x: getattr(x, "seq", 0) or 0,
                    ):
                        is_folder = getattr(child, "attribute", 0) == 1
                        track_keys = []
                        if not is_folder:
                            try:
                                contents = onedb.get_playlist_contents(int(child.id))
                                track_keys = [str(getattr(pc, "content_id", pc)) for pc in contents]
                            except Exception:
                                track_keys = []
                        legacy_one_playlists.append(
                            {
                                "name": child.name or "",
                                "type": "0" if is_folder else "1",
                                "parent": parent_name,
                                "track_keys": track_keys,
                            }
                        )
                        if is_folder:
                            _walk_one(child.id, child.name)

                _walk_one(0, "ROOT")
                statuses["library_one_status"] = "loaded"
                logger.info(
                    "Library One loaded for %s: %d tracks, %d playlists",
                    device_id,
                    len(results["library_one"]),
                    len(legacy_one_playlists),
                )
            except Exception as e:
                logger.warning(
                    f"Library One read failed for {device_id} (will fall back to size estimate): {e}"
                )
                statuses["library_one_status"] = "encrypted"
                try:
                    file_size = l1_path.stat().st_size
                    est_tracks = max(0, file_size // 50000)
                    results["library_one"].append(
                        {
                            "ID": "_status_encrypted",
                            "Title": f"Library One — ~{est_tracks} tracks (couldn't open: {type(e).__name__})",
                            "ArtistName": "rbox failed to open the DB on this stick",
                            "BPM": 0,
                            "Duration": 0,
                            "FolderPath": str(l1_path),
                            "FileNameL": "",
                            "_encrypted": True,
                        }
                    )
                except Exception:
                    pass
            finally:
                # `_walk_one` closes over the handle and itself, a reference cycle: left
                # alone, the handle lives until the cyclic GC runs on some other thread,
                # pyo3 refuses to drop an unsendable handle there, and exportLibrary.db
                # stays open: the next sync cannot replace it (WinError 32, PC test
                # 2026-12-16). Emptying the cell frees it here, on the opening thread.
                del onedb

        # --- Library Legacy: Try XML first, then PDB ---
        legacy_playlists = []  # [{name, type, parent, track_keys: [...]}]
        if l_xml_path.exists():
            try:
                tree = ET.parse(l_xml_path)
                root = tree.getroot()
                collection = root.find("COLLECTION")
                if collection is not None:
                    for track in collection.findall("TRACK"):
                        loc = track.get("Location", "")
                        path = loc.split("localhost/")[-1] if "localhost/" in loc else loc

                        results["library_legacy"].append(
                            {
                                "ID": track.get("TrackID"),
                                "Title": track.get("Name"),
                                "ArtistName": track.get("Artist"),
                                "Album": track.get("Album"),
                                "Genre": track.get("Genre"),
                                "Key": _stick_xml_key(track.get("Tonality")),
                                "FolderPath": str(Path(path).parent).replace("\\", "/"),
                                "FileNameL": Path(path).name,
                                "BPM": _stick_xml_bpm_x100(track.get("AverageBpm")),
                                "TotalTime": int(track.get("TotalTime") or 0),
                            }
                        )
                # Walk <PLAYLISTS> tree (Rekordbox-XML schema with optional ROOT wrapper)
                pls_root = root.find("PLAYLISTS")
                if pls_root is not None:
                    top_nodes = pls_root.findall("NODE")
                    walk_root = (
                        top_nodes[0]
                        if (len(top_nodes) == 1 and top_nodes[0].get("Type") == "0")
                        else pls_root
                    )

                    def _walk(n, parent):
                        for child in n.findall("NODE"):
                            ctype = child.get("Type", "1")
                            entry = {
                                "name": child.get("Name", ""),
                                "type": ctype,
                                "parent": parent,
                                "track_keys": [t.get("Key") for t in child.findall("TRACK")],
                            }
                            legacy_playlists.append(entry)
                            if ctype == "0":
                                _walk(child, entry["name"])

                    _walk(walk_root, "ROOT")
                statuses["library_legacy_status"] = "loaded"
                logger.info(
                    "Library Legacy (XML) loaded for %s: %d tracks, %d playlists",
                    device_id,
                    len(results["library_legacy"]),
                    len(legacy_playlists),
                )
            except Exception as e:
                logger.error(f"Error reading Library Legacy XML for {device_id}: {e}")
                statuses["library_legacy_status"] = "error_corrupt"
                # Req 17: Fallback by isolating corrupted XML so next sync starts fresh
                try:
                    l_xml_path.rename(l_xml_path.with_suffix(".xml.corrupt"))
                except OSError as e:
                    logger.warning(
                        "usb_manager: failed to isolate corrupt XML %s (%s)",
                        l_xml_path,
                        e,
                    )

        # Fallback: Try PDB if XML didn't yield results
        if not results["library_legacy"] and l_pdb_path.exists():
            try:
                # PDB is a binary format. We do a lightweight scan for track paths.
                pdb_size = l_pdb_path.stat().st_size
                est_tracks = max(0, pdb_size // 1000)  # very rough estimate
                results["library_legacy"].append(
                    {
                        "ID": "_status_pdb",
                        "Title": f"Legacy PDB Library — ~{est_tracks} tracks estimated",
                        "ArtistName": "Binary PDB export (not directly readable)",
                        "BPM": 0,
                        "Duration": 0,
                        "FolderPath": str(l_pdb_path),
                        "FileNameL": "",
                        "_pdb": True,
                    }
                )
                statuses["library_legacy_status"] = "pdb_detected"
                logger.info(f"Library Legacy (PDB) detected for {device_id}: {l_pdb_path}")
            except Exception as e:
                logger.error(f"Error reading PDB for {device_id}: {e}")

        # --- Helper: Transform to Tree ---
        def build_tree(tracks):
            tree = {"name": "root", "type": "folder", "children": []}
            for t in tracks:
                path_parts = t.get("FolderPath", "").strip("/").split("/")
                current = tree
                for part in path_parts:
                    if not part:
                        continue
                    found = next(
                        (
                            c
                            for c in current["children"]
                            if c["type"] == "folder" and c["name"] == part
                        ),
                        None,
                    )
                    if not found:
                        found = {"name": part, "type": "folder", "children": []}
                        current["children"].append(found)
                    current = found
                current["children"].append({**t, "type": "track"})
            return tree["children"]

        return {
            # Filesystem-tree views (legacy UI)
            "library_one": build_tree(results["library_one"]),
            "library_legacy": build_tree(results["library_legacy"]),
            # Flat track + playlist views — what the new UI consumes to render
            # the stick like a normal library (sidebar + track table) instead
            # of as a folder tree of audio paths.
            "library_one_flat": results["library_one"],
            "library_legacy_flat": results["library_legacy"],
            "library_legacy_playlists": legacy_playlists,
            "library_one_playlists": legacy_one_playlists,
            **statuses,
        }


# --- Smart Sync Engine ---


def _is_streaming_pseudo_path(path_str: str) -> bool:
    """True for `soundcloud:tracks:123` and friends — a URI, not a file.

    Windows drive letters (`C:/`, `C:\\`) must never match.
    """
    if ":" not in path_str[:12] or path_str[1:3] in (":\\", ":/"):
        return False
    return path_str.split(":", 1)[0].lower() in (
        "soundcloud",
        "spotify",
        "tidal",
        "beatport",
        "http",
        "https",
    )


def _stick_file_name(content: Any) -> str:
    """The name a master.db track's audio gets on the stick: the local file's own name.

    Same rule as the OneLibrary writer (``Path(path).name``). FileNameL can lag the path:
    4 of 4930 rows of a real library carry a "(1)" the file no longer has. Preferring it
    put a second copy on the stick for rekordbox.xml, and a case-only lag made the two
    relocation passes rename the file back and forth on every sync.
    """
    name = Path(getattr(content, "folder_path", "") or "").name
    return name or getattr(content, "file_name_l", "") or ""


# No track is this fast: a higher AverageBpm is the raw BPM x100 of an older sync.
_STICK_XML_MAX_BPM = 1000.0


def _stick_xml_bpm_x100(raw: str | None) -> int:
    """`AverageBpm` of a stick's rekordbox.xml as BPM x100, the unit of the contents view.

    Syncs before 2026-12-28 wrote the raw rbox value (already x100) in live mode;
    those files stay on the sticks until the next sync.
    """
    bpm = float(raw or 0)
    return round(bpm if bpm > _STICK_XML_MAX_BPM else bpm * 100)


def _stick_xml_key(raw: str | None) -> str:
    """`Tonality` of a stick's rekordbox.xml, blank where an older sync wrote the key's row id."""
    key = (raw or "").strip()
    return "" if key.isdigit() else key


# ``Colour`` of Rekordbox's XML format for the ColorID 1-8 (pink ... purple). Same table as
# `database._COLOURS` (a test compares them); this module loads app.database only where it
# needs the open library.
_XML_COLOURS = {
    1: "0xFF007F",
    2: "0xFF0000",
    3: "0xFFA500",
    4: "0xFFFF00",
    5: "0x00FF00",
    6: "0x25FDE9",
    7: "0x0000FF",
    8: "0x660099",
}


def _xml_colour_attr(color_id: Any) -> dict[str, str]:
    """`{"Colour": "0x..."}` for a TRACK element; empty for no colour or an unknown id."""
    try:
        colour = _XML_COLOURS.get(int(color_id or 0))
    except (TypeError, ValueError):
        return {}
    return {"Colour": colour} if colour else {}


class _NameLookup:
    """`id -> name` for one rbox entity table, fetched with ONE bulk query.

    Replaces a `get_<entity>_by_id()` round-trip per track. Returns `""` for
    a falsy or unknown id, matching `getattr(db.get_x_by_id(i), "name", "") or ""`.
    If the bulk getter raises (one bad row anywhere in the table), falls back
    to memoised per-id lookups so a single corrupt orphan row cannot blank
    every artist/album name of an export.
    """

    def __init__(self, db: Any, bulk: str, single: str) -> None:
        self._db = db
        self._single = single
        self._fallback = False
        self._names: dict[str, str] = {}
        try:
            self._names = {
                str(row.id): getattr(row, "name", "") or "" for row in getattr(db, bulk)()
            }
        except Exception as exc:
            logger.warning("usb_manager: bulk %s() failed, per-id fallback (%s)", bulk, exc)
            self._fallback = True

    def __call__(self, ident: Any) -> str:
        key = str(ident or "")
        if not key:
            return ""
        if key in self._names or not self._fallback:
            return self._names.get(key, "")
        try:
            name = getattr(getattr(self._db, self._single)(key), "name", "") or ""
        except Exception as exc:
            logger.debug("usb_manager: %s(%s) failed (%s)", self._single, key, exc)
            name = ""
        self._names[key] = name
        return name


def _with_ancestor_folders(playlists: dict[str, dict], selected: set[str]) -> dict[str, dict]:
    """The selected playlists plus the folders above them — the tree a playlist sync writes."""
    keep: set[str] = set()
    for pid in selected:
        seen: set[str] = set()
        while pid in playlists and pid not in seen:
            seen.add(pid)
            keep.add(pid)
            pid = str(playlists[pid].get("ParentID") or "")
    return {k: v for k, v in playlists.items() if k in keep}


#: The OneLibrary step ended without an error of its own (template missing).
_LIBRARY_UNCHECKED = (
    "the library on this stick could not be checked or backed up, so nothing was synced"
)


#: `code` of the events that refuse a playlist choice. Sync All reads it: such a stick is
#: left out, not failed.
_NO_CHOICE = "no_playlists_to_sync"


class _SyncReport:
    """What the writers of one sync said, for its one last event.

    `/api/usb/sync` and Sync All report the last event only, and the XML step comes last:
    without this a failed exportLibrary.db write was reported as success, and warnings,
    the play history note and skipped tracks of the OneLibrary step got lost.
    """

    XML_PREFIX = "Legacy: "
    #: Result fields the last event takes over from the writers' own final events.
    _FIELDS = (
        "copied",
        "already_on_stick",
        "skipped_missing",
        "skipped_streaming",
        "history",
        "not_on_stick",
    )

    def __init__(self) -> None:
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self._summary = ""
        self._fields: dict[str, Any] = {}

    def note(self, event: dict, prefix: str = "") -> None:
        """Remember one event of a writer. The first writer's summary is the one shown."""
        text = prefix + str(event.get("message", ""))
        stage = event.get("stage")
        if stage == "error":
            self.errors.append(text)
        elif stage == "warning":
            self.warnings.append(text)
        elif stage == "complete":
            self._summary = self._summary or text
        self._fields.update({key: event[key] for key in self._FIELDS if key in event})

    def _left_out(self) -> str:
        """Tracks whose audio did not come from this PC, from the XML step's counts.

        Empty when its own summary is the one shown: that one has the counts.
        """
        if self._summary.startswith(self.XML_PREFIX):
            return ""
        parts = [
            f"{self._fields[key]} {what}"
            for key, what in (
                ("skipped_missing", "missing on this PC"),
                ("skipped_streaming", "streaming"),
            )
            if self._fields.get(key)
        ]
        return f" — audio not copied: {', '.join(parts)}" if parts else ""

    def last_event(self, nothing_done: str) -> dict:
        """The last event of the sync. `nothing_done`: message when no writer ran."""
        if self.errors:
            message = "Sync incomplete — " + "; ".join(self.errors)
            return self._event("error", message, -1, errors=self.errors)
        # Only a warning (no template, skipped tracks): it is in `warnings`.
        summary = self._summary or ("Synced with warnings" if self.warnings else nothing_done)
        return self._event("complete", summary + self._left_out(), 100)

    def crashed(self, exc: Exception) -> dict:
        """The last event after an exception; what failed before it stays named."""
        self.errors.append(str(exc) or type(exc).__name__)
        return self._event("error", "; ".join(self.errors), -1, errors=self.errors)

    def _event(self, stage: str, message: str, progress: int, **more: Any) -> dict:
        return {
            **self._fields,
            "stage": stage,
            "message": message,
            "progress": progress,
            "warnings": self.warnings,
            **more,
        }


def _is_contents_path(stick_path: str | None) -> bool:
    """`/Contents/<...>/<file>` as a stick database names an audio file on the stick."""
    parts = [p for p in (stick_path or "").replace("\\", "/").split("/") if p]
    return len(parts) > 1 and parts[0].casefold() == "contents"


def _diff_name_key(track: dict) -> tuple[str, str]:
    """`(title, artist)` lower-cased — the fallback identity `calculate_diff` matches on.

    A missing value (USB `LEFT JOIN` miss → `None`) counts as empty. The old
    per-pair loop called `.lower()` on it and raised AttributeError.
    """

    def _norm(value: Any) -> str:
        return "" if value is None else str(value).lower()

    return (_norm(track.get("Title", "")), _norm(track.get("ArtistName", "")))


def _split_unchanged(
    local_tracks: dict[str, dict], usb_tracks: dict[str, dict]
) -> tuple[list[dict], list[dict]]:
    """Rows left on each side once equal `_hash` values are matched one-to-one.

    Several tracks can share a hash (MP3/AIFF copies of one title). n local and m
    stick rows with one hash are min(n, m) unchanged tracks; only the surplus is left.
    """
    on_stick = Counter(t["_hash"] for t in usb_tracks.values())
    in_library = Counter(t["_hash"] for t in local_tracks.values())

    def _surplus(tracks: dict[str, dict], other: Counter[str]) -> list[dict]:
        left = []
        for track in tracks.values():
            if other[track["_hash"]] > 0:
                other[track["_hash"]] -= 1
            else:
                left.append(track)
        return left

    return _surplus(local_tracks, on_stick), _surplus(usb_tracks, in_library)


def _match_updates(
    local_left: list[dict], usb_left: list[dict]
) -> tuple[list[dict], list[dict], list[dict]]:
    """Pair the leftover rows of `_split_unchanged`: `(to_add, to_update, to_remove)`.

    A local row takes the first stick row (stick order) of the same title + artist
    that no other local row has taken. A pair is one update and nothing else; rows
    without a partner are adds (local) or removals (stick). One index pass, no scan
    per track.
    """
    usb_by_name: dict[tuple[str, str], deque[int]] = {}
    for index, usb_track in enumerate(usb_left):
        usb_by_name.setdefault(_diff_name_key(usb_track), deque()).append(index)
    to_add: list[dict] = []
    to_update: list[dict] = []
    taken: set[int] = set()
    for track in local_left:
        candidates = usb_by_name.get(_diff_name_key(track))
        if candidates:
            index = candidates.popleft()
            taken.add(index)
            to_update.append({"local": track, "usb": usb_left[index]})
        else:
            to_add.append(track)
    to_remove = [t for index, t in enumerate(usb_left) if index not in taken]
    return to_add, to_update, to_remove


class UsbSyncEngine:
    """
    Smart sync engine that performs diff-based synchronization
    between the local Rekordbox master.db (via pyrekordbox) and USB exportLibrary.db.
    """

    def __init__(self, local_db_path: str, usb_drive: str, filesystem: str = ""):
        self.local_path = Path(local_db_path)
        self.usb_drive = usb_drive
        # Normalize bare drive letters ("E:") to drive root ("E:\") so that
        # Path("E:") / "PIONEER" doesn't produce relative "E:PIONEER" instead
        # of the expected absolute "E:\PIONEER".
        if len(usb_drive) == 2 and usb_drive[1] == ":":
            usb_drive = usb_drive + "\\"
        self.usb_root = Path(usb_drive)  # drive root, e.g. Path("E:\\")
        self.usb_pioneer = self.usb_root / "PIONEER"
        self.usb_rb = self.usb_pioneer / "rekordbox"
        self.usb_db_path = self.usb_rb / "exportLibrary.db"
        self.usb_anlz = self.usb_pioneer / "USBANLZ"
        # One spelling per case-folded Contents/ folder, shared by both writers of
        # this sync (Stenoz/STENOZ would otherwise flip between them).
        from .usb_metadata_sync import library_key
        from .usb_one_library import FolderNames, TrackNames

        self.folder_names = FolderNames(self.usb_root / "Contents")
        # One file per track where two ask for the same path (same artist, title and file
        # name), shared the same way. An XML library may come back with new track ids.
        self.track_names = TrackNames(
            self.usb_root / "Contents",
            library_id=library_key(self.local_path),
            stable_ids=self.local_path.suffix.lower() != ".xml",
        )
        # Metadata sync turns this off: rows are rewritten, no audio is copied, and a
        # track whose file is not on the stick yet is left out (counted here).
        self.copy_new_audio = True
        self.not_on_stick = 0
        # Track id -> reason, from the OneLibrary writer: tracks whose row on the stick
        # it left as the last sync wrote it. Their new values are not on the stick.
        self.rows_left: dict[str, str] = {}
        # The OneLibrary step ended before it knew whose library the stick holds, or
        # could not copy a foreign one (file in use, no space, a crash, no template).
        self.library_at_risk = False
        # Metadata sync modes (usb_metadata_sync): row values per track id the writers
        # take from the stick instead of the library, and ANLZ tags the stick keeps.
        self.metadata_overlay: dict[str, dict] = {}
        self.anlz_keep: dict[str, dict] = {}
        # Profile of the stick this engine writes to, set by the callers that sync one.
        # `check_stick` compares its id with the drive; None = no check.
        self.expected_stick: dict | None = None
        self._files_since_check = 0

        # Filesystem-aware path limit:
        # FAT32  → 260 chars total (Windows MAX_PATH), 240 conservative limit
        # exFAT  → 255 chars per filename component, no strict total limit
        # NTFS   → 255 chars per component, 32767 total (practically 260 without \\?\ prefix)
        # For Pioneer CDJ hardware compatibility: FAT32/exFAT recommended.
        # NTFS USB drives work for PC-to-PC sync but not all CDJ models.
        fs_upper = (filesystem or "").upper()
        if "NTFS" in fs_upper:
            self.path_limit = 255  # per-component limit; no strict total needed
            self.filesystem = "NTFS"
        elif "EXFAT" in fs_upper or "EX_FAT" in fs_upper:
            self.path_limit = 255
            self.filesystem = "exFAT"
        else:
            # FAT32 or unknown → conservative Windows MAX_PATH limit
            self.path_limit = 240
            self.filesystem = "FAT32"
            self.track_names.path_limit = self.path_limit
        logger.info(
            f"UsbSyncEngine: drive={usb_drive} filesystem={self.filesystem} path_limit={self.path_limit}"
        )

    def check_stick(self) -> None:
        """Raises StickSwappedError when the drive no longer holds the expected stick.

        Called before each step that writes: Windows gives the letter of a pulled stick
        to the next one, and the run would go on writing there. A folder used as a stick
        has no serial and is never asked.
        """
        stick = self.expected_stick
        if not stick or not stick.get("device_id") or _is_folder_path(self.usb_drive):
            return
        found = UsbDetector.read_device_id(str(self.usb_root))
        if found == stick["device_id"]:
            return
        logger.error(
            "usb_manager: sync stopped, %s holds %s instead of %s",
            self.usb_root,
            found or "nothing readable",
            stick["device_id"],
        )
        raise StickSwappedError(stick.get("label") or stick["device_id"])

    def _ensure_usb_structure(self):
        """Create PIONEER directory structure on USB if missing, and ensure DB integrity."""
        self.usb_rb.mkdir(parents=True, exist_ok=True)
        self.usb_anlz.mkdir(parents=True, exist_ok=True)
        (self.usb_pioneer / "Artwork").mkdir(exist_ok=True)
        # NOTE: DEVICE.PIONEER + .PIONEER hidden folder removed — F: drive
        # Pioneer reference does not have them. They were speculative
        # additions that never matched real Rekordbox-exported sticks.

        # Seed MYSETTING / MYSETTING2 / DJMMYSETTING with pyrekordbox factory
        # defaults if they're missing. The user can later overwrite these via
        # the USB Settings tab; this ensures every freshly-synced stick has
        # valid CDJ-readable settings out of the box.
        try:
            from . import usb_mysettings

            usb_mysettings.write_defaults(self.usb_root)
        except Exception as exc:
            logger.warning(f"[mysettings] default seed skipped: {exc}")

        # exportLibrary.db is left alone here. It is SQLCipher, so a plain sqlite3 open
        # always failed, and the failed connection kept the file locked on Windows: the
        # OneLibrary writer could then not replace it and every re-sync left the stick's
        # database stale. The writer rebuilds the file from the template, or writes into
        # it when it holds plays of tracks that stay (usb_history).

    def _not_connected_event(self, profile: dict) -> dict:
        """Last event of a sync whose drive or folder is gone; nothing was created there."""
        label = profile.get("label") or profile.get("device_id") or self.usb_drive
        logger.warning("Sync of %s: nothing at %r, nothing written", label, self.usb_drive)
        return {
            "stage": "error",
            "message": str(StickNotConnectedError(label)),
            "progress": -1,
            "warnings": [],
        }

    def _usb_library(self) -> tuple[dict[str, dict], dict[str, dict]]:
        """Tracks and playlists of the stick's exportLibrary.db: ({id: row}, {name: row}).

        Read through rbox (the file is SQLCipher) and released before returning, so a
        sync that follows can replace the file. Placeholder rows of the template count
        as empty slots, not tracks, and so does a row with neither a title nor a file in
        Contents. Playlists are keyed by name: the writer gives them new ids on the stick.
        """
        tracks: dict[str, dict] = {}
        playlists: dict[str, dict] = {}
        if not self.usb_db_path.exists():
            return tracks, playlists
        onedb = None
        try:
            import rbox

            onedb = rbox.OneLibrary(str(self.usb_db_path))
            artist_name_of = {a.id: a.name for a in onedb.get_artists() if a.name}
            for c in onedb.get_contents():
                title = c.title or ""
                if title.startswith("__placeholder_"):
                    continue
                if not title and not _is_contents_path(getattr(c, "path", None)):
                    continue
                tid = str(c.id)
                r: dict[str, Any] = {
                    "ID": tid,
                    "Title": title,
                    "ArtistName": artist_name_of.get(c.artist_id, "") if c.artist_id else "",
                    "Duration": int(c.length or 0),
                    "BPM": int(c.bpmx100 or 0),
                }
                r["_hash"] = self._track_hash(r)
                tracks[tid] = r
            for p in onedb.get_playlists():
                name = p.name or ""
                if name:
                    playlists[name] = {"ID": str(p.id), "Name": name}
        except Exception as e:
            logger.error("usb_manager: reading %s failed: %s", self.usb_db_path, e)
        finally:
            del onedb
        return tracks, playlists

    def _track_hash(self, row: dict) -> str:
        """Create a deterministic hash of track metadata for comparison.

        A missing value counts as empty / 0, as the stick stores it: a track without a
        length in master.db (NULL) would otherwise stay "to update" after every sync.
        """
        import hashlib

        key = (
            f"{row.get('Title') or ''}|{row.get('ArtistName') or ''}"
            f"|{row.get('Duration') or 0}|{row.get('BPM') or 0}"
        )
        # surrogatepass: a broken character in one title must not end the whole preview.
        return hashlib.md5(key.encode("utf-8", "surrogatepass")).hexdigest()

    def _library_tracks(self, source: "LibrarySource") -> dict[str, dict]:
        """The library's tracks with the values the OneLibrary writer puts on the stick."""
        tracks: dict[str, dict] = {}
        for t in source.iter_tracks():
            r: dict[str, Any] = {
                "ID": str(t["id"]),
                "Title": t.get("title") or "",
                "ArtistName": t.get("artist") or "",
                "Duration": int((t.get("duration_ms") or 0) / 1000),
                "BPM": round((t.get("bpm") or 0) * 100),
            }
            r["_hash"] = self._track_hash(r)
            tracks[r["ID"]] = r
        return tracks

    @staticmethod
    def _library_playlists(source: "LibrarySource") -> dict[str, dict]:
        """The playlists and folders the writer would put on the stick: no "Import", and
        nothing whose folders do not lead up to the root."""
        below: dict[str, list[dict]] = {}
        for p in source.iter_playlists():
            if not _is_excluded_playlist(p.get("name", "")):
                below.setdefault(str(p.get("parent_id")), []).append(p)
        playlists: dict[str, dict] = {}
        level = deque(["ROOT"])
        while level:
            parent = level.popleft()
            for p in below.pop(parent, []):
                pid = str(p["id"])
                playlists[pid] = {"ID": pid, "Name": p.get("name") or "", "ParentID": parent}
                level.append(pid)
        return playlists

    @staticmethod
    def _playlist_member_ids(source: "LibrarySource", playlist_ids: list[str]) -> set[str]:
        """Track ids in the given playlists — the set a playlist sync writes."""
        members: set[str] = set()
        for pid in playlist_ids:
            try:
                members.update(str(tid) for tid in source.get_playlist_track_ids(pid))
            except Exception as e:  # as in the writer: one bad playlist, not the whole sync
                logger.warning("usb_manager: playlist %s unreadable for the diff: %s", pid, e)
        return members

    def calculate_diff(self, playlist_ids: list[str] | None = None) -> dict:
        """What a sync would change on the stick.

        Reads the library through the same `LibrarySource` as the writer, so the numbers
        hold for a live and for an XML library.
        With `playlist_ids` the local side is what a playlist sync writes: the tracks
        of those playlists and the playlists themselves. After a sync the stick's
        database holds just these, so stick tracks outside that set count as removals.
        """
        from .database import db as global_db
        from .library_source import from_db

        source = from_db(global_db)
        local_tracks = self._library_tracks(source)
        local_pl = self._library_playlists(source)
        if playlist_ids:
            members = self._playlist_member_ids(source, playlist_ids)
            local_tracks = {tid: t for tid, t in local_tracks.items() if tid in members}
            local_pl = _with_ancestor_folders(local_pl, {str(p) for p in playlist_ids})
        usb_tracks, usb_pl = self._usb_library()

        # Every track counts once: add + update + unchanged is the local total,
        # remove + update + unchanged the stick's.
        local_left, usb_left = _split_unchanged(local_tracks, usb_tracks)
        to_add, to_update, to_remove = _match_updates(local_left, usb_left)

        local_names = {v.get("Name", "") for v in local_pl.values()}
        pl_to_add = [v for v in local_pl.values() if v.get("Name", "") not in usb_pl]
        pl_to_remove = [v for name, v in usb_pl.items() if name not in local_names]

        return {
            "tracks": {
                "to_add": len(to_add),
                "to_remove": len(to_remove),
                "to_update": len(to_update),
                "unchanged": len(local_tracks) - len(local_left),
            },
            "playlists": {
                "to_add": len(pl_to_add),
                "to_remove": len(pl_to_remove),
                "local_total": len(local_pl),
                "usb_total": len(usb_pl),
            },
            "total_local": len(local_tracks),
            "total_usb": len(usb_tracks),
        }

    def sync_collection(
        self, profile: dict, library_types: list[str] | None = None
    ) -> Generator[dict, None, None]:
        if library_types is None:
            library_types = ["library_one", "library_legacy"]
        yield {"stage": "preparing", "message": "Preparing full sync...", "progress": 0}
        if _stick_root(self.usb_drive) is None:
            yield self._not_connected_event(profile)
            return
        report = _SyncReport()

        try:
            self.check_stick()
            with locked_sync(Path(profile["drive"])):
                self.check_stick()
                self._ensure_usb_structure()
                before = self._reset_metadata_baseline() if self.copy_new_audio else None
                if "library_one" in library_types:
                    yield {
                        "stage": "info",
                        "message": "Writing OneLibrary (exportLibrary.db) — CDJ-3000 native format…",
                        "progress": 10,
                    }
                    for event in self._sync_library_one(profile):
                        report.note(event)
                        yield event

                # Without a backup the stick's own library stays the only one: the XML step
                # would replace rekordbox.xml and move the audio its database names.
                self.check_stick()
                if self.library_at_risk:
                    logger.warning("usb_manager: XML step left out, stick library not checked")
                    if not report.errors:
                        report.errors.append(_LIBRARY_UNCHECKED)
                elif "library_legacy" in library_types or profile.get("sync_mirrored"):
                    yield {
                        "stage": "info",
                        "message": "Writing Legacy XML (rekordbox.xml)…",
                        "progress": 60,
                    }
                    for event in self._sync_library_legacy(profile):
                        report.note(event, prefix=report.XML_PREFIX)
                        yield {
                            "stage": event.get("stage", "sync"),
                            "message": f"Legacy: {event.get('message', '')}",
                            "progress": 60 + int(event.get("progress", 0) * 0.4),
                        }
                if before is not None and not report.errors:
                    self.check_stick()
                    self._seed_metadata_baseline(profile, library_types, before)

            last = report.last_event("Nothing synced — enable library_one or library_legacy")
            self._note_last_sync(profile, report)
            yield last

        except Exception as e:
            logger.error(f"Collection sync failed: {e}")
            yield report.crashed(e)

    def _sync_library_one(
        self, profile: dict, playlist_ids: list[str] | None = None
    ) -> Generator[dict, None, None]:
        """Sync via rbox.OneLibrary → exportLibrary.db + ANLZ + audio copy.

        The OneLibrary writer reuses our `_get_safe_dest_path` resolver so
        audio files land in the SAME directory as the legacy XML writer.
        Without this both writers (when both library types are selected)
        would copy each track twice — once to <usb>/Contents and once to
        <usb>/PIONEER/Contents.

        When `playlist_ids` is set, only tracks reachable through those
        playlists are written — both into exportLibrary.db AND the mirrored
        export.pdb. Playlist tree on USB is also pruned to only the
        selected playlists (plus the folder ancestors needed to reach them).
        """
        self.rows_left = {}
        self.library_at_risk = False
        writer: Any = None
        from .usb_saved_plays import close_rebuilt, keep_uncounted_plays

        pdb_before: str | None = None
        try:
            from .database import db as global_db
            from .library_source import from_db
            from .usb_metadata_sync import library_key
            from .usb_one_library import OneLibraryUsbWriter

            # The writer empties the history of export.pdb.
            before = yield from keep_uncounted_plays(profile["drive"])
            pdb_before = before.pdb

            # Any: OverlaySource is a duck-typed LibrarySource (delegates via __getattr__).
            source: Any = from_db(global_db)
            if self.metadata_overlay:
                from .usb_metadata_sync import OverlaySource

                source = OverlaySource(source, self.metadata_overlay)
            writer = OneLibraryUsbWriter(
                profile["drive"],
                dest_resolver=self._raw_dest_path,
                folder_names=self.folder_names,
                library_id=library_key(self.local_path),
                track_names=self.track_names,
            )
            writer.anlz_keep = self.anlz_keep
            writer.check_stick = self.check_stick
            writer.stick_not_opened = before.not_opened
            # `usb_write_legacy_pdb` (default True) controls whether the
            # legacy export.pdb / exportExt.pdb files are written alongside
            # the modern OneLibrary DB. The PDB writer was previously
            # default-OFF because its empty_candidate field shared a single
            # blank page across all 20 tables, which Rekordbox 7 flagged
            # as "Device library is corrupted". As of the per-table blank
            # fix in usb_pdb.PdbBuilder.build(), the structural invariants
            # match the F: drive reference and the PDB is safe again.
            # Users can still toggle off via settings if they hit a
            # regression.
            settings = UsbProfileManager.get_settings() or {}
            write_pdb = bool(settings.get("usb_write_legacy_pdb", True))
            for event in writer.sync(
                source,
                audio_copy=True,
                copy_anlz=True,
                playlist_filter=playlist_ids or None,
                write_pdb=write_pdb,
                copy_new_audio=self.copy_new_audio,
            ):
                self.rows_left = event.get("rows_left") or self.rows_left
                # The writer reports before each of its steps, and asks before each track.
                self.check_stick()
                yield event
        except StickSwappedError:
            raise
        except Exception as e:
            logger.error(f"OneLibrary sync failed: {e}", exc_info=True)
            yield {"stage": "error", "message": f"OneLibrary: {e}", "progress": -1}
        finally:
            if pdb_before is not None:
                close_rebuilt(profile["drive"], pdb_before)
            safe = writer is not None and writer.library_safe
            self.library_at_risk = not safe and self._stick_has_library()

    def _stick_has_library(self) -> bool:
        """A device database lies on the stick. One that cannot be looked at counts."""
        for name in ("exportLibrary.db", "export.pdb"):
            try:
                if (self.usb_rb / name).stat().st_size:
                    return True
            except FileNotFoundError:
                continue
            except OSError as exc:
                logger.warning("usb_manager: %s on the stick not readable: %s", name, exc)
                return True
        return False

    @staticmethod
    def _holds_tracks(playlist_ids: list[str]) -> bool:
        """One of the playlists has a track of the library, asked where the OneLibrary
        writer asks (`playlist_filter`): master.db alone knows no intelligent lists."""
        from .database import db as global_db
        from .library_source import from_db

        source = from_db(global_db)
        wanted: set[str] = set()
        for pid in playlist_ids:
            try:
                wanted.update(str(tid) for tid in source.get_playlist_track_ids(pid))
            except Exception as exc:  # as in the writer: one bad list does not stop the rest
                logger.warning("usb_manager: playlist %s not readable: %s", pid, exc)
        return bool(wanted) and any(str(t.get("id")) in wanted for t in source.iter_tracks())

    @staticmethod
    def _note_last_sync(
        profile: dict, report: _SyncReport, chosen_before: list[str] | None = None
    ) -> None:
        """Save when the stick was synced; a sync that failed or wrote nothing is none.

        Only what changed: a sync takes minutes, the user may have edited the profile (or
        deleted it) meanwhile. The choice of a caller that did not save it (the route) is
        saved too, as long as the stored one is still `chosen_before`.
        """
        if report.errors or not report._summary:
            return
        profile["last_sync"] = datetime.now().isoformat()
        stored = UsbProfileManager.get_profile(profile["device_id"])
        if stored is None:
            return
        changes = {"device_id": profile["device_id"], "last_sync": profile["last_sync"]}
        if chosen_before is not None and (stored.get("sync_playlists") or []) == chosen_before:
            changes["sync_playlists"] = profile["sync_playlists"]
        UsbProfileManager.save_profile(changes)

    def sync_playlists(
        self,
        profile: dict,
        playlist_ids: list[str],
        library_types: list[str] | None = None,
    ) -> Generator[dict, None, None]:
        """Sync the tracks of `playlist_ids`. A choice without a track is refused before
        anything is written: further down an empty list means the whole library."""
        # An id saved as a number, or twice.
        playlist_ids = list(dict.fromkeys(str(pid) for pid in playlist_ids or []))
        if library_types is None:
            library_types = ["library_one", "library_legacy"]
        if profile.get("sync_mirrored"):
            library_types = list(set([*library_types, "library_one", "library_legacy"]))
            logger.info(f"Mirrored sync enabled. Syncing both formats for {profile.get('drive')}")

        yield {"stage": "preparing", "message": "Preparing playlist sync...", "progress": 0}
        if _stick_root(self.usb_drive) is None:
            yield self._not_connected_event(profile)
            return
        if not playlist_ids or not self._holds_tracks(playlist_ids):
            text = (
                "The selected playlists hold no tracks any more"
                if playlist_ids
                else "No playlists selected"
            )
            logger.warning("usb_manager: %s not synced: %s", profile.get("drive"), text)
            yield {"stage": "error", "message": text, "progress": -1, "code": _NO_CHOICE}
            return
        report = _SyncReport()

        try:
            self.check_stick()
            # The metadata baseline below reads the choice from here. Not saved yet.
            stored_choice = profile.get("sync_playlists") or []
            profile["sync_playlists"] = playlist_ids

            with locked_sync(Path(profile["drive"])):
                self.check_stick()
                self._ensure_usb_structure()
                before = self._reset_metadata_baseline() if self.copy_new_audio else None
                if "library_one" in library_types:
                    yield {
                        "stage": "info",
                        "message": "Writing OneLibrary playlist export…",
                        "progress": 10,
                    }
                    for event in self._sync_library_one(profile, playlist_ids):
                        report.note(event)
                        yield event

                # Without a backup the stick's own library stays the only one: the XML step
                # would replace rekordbox.xml and move the audio its database names.
                self.check_stick()
                if self.library_at_risk:
                    logger.warning("usb_manager: XML step left out, stick library not checked")
                    if not report.errors:
                        report.errors.append(_LIBRARY_UNCHECKED)
                elif "library_legacy" in library_types or profile.get("sync_mirrored"):
                    yield {
                        "stage": "info",
                        "message": "Starting Legacy XML Playlist Sync...",
                        "progress": 60,
                    }
                    for event in self._sync_library_legacy(profile, playlist_ids):
                        report.note(event, prefix=report.XML_PREFIX)
                        yield {
                            "stage": event.get("stage", "sync"),
                            "message": f"Legacy: {event.get('message', '')}",
                            "progress": 20 + int(event.get("progress", 0) * 0.8),
                        }
                if before is not None and not report.errors:
                    self.check_stick()
                    self._seed_metadata_baseline(profile, library_types, before)

            last = report.last_event(
                "Playlist Sync finished (No compatible libraries — enable Legacy XML)"
            )
            self._note_last_sync(profile, report, stored_choice)
            yield last

        except Exception as e:
            logger.error(f"Playlist sync failed: {e}")
            yield report.crashed(e)

    def _clean_filename(self, name: str) -> str:
        """Req 20: Enforce UTF-8 and remove invalid OS characters.

        Windows silently strips trailing dots and spaces when creating directories
        or files. That means mkdir("foo ..") actually creates "foo", and any
        subsequent write to "foo ..\\file" fails with ENOENT. We must strip them
        here so the path we *request* matches the path Windows actually creates.
        Same for leading dots/spaces (hidden / trim artifacts) and reserved names.
        """
        import string
        import unicodedata

        name = str(name or "Unknown")
        valid_chars = f"-_.() {string.ascii_letters}{string.digits}"
        cleaned = "".join(
            c for c in name if c in valid_chars or (unicodedata.category(c)[0] not in "C")
        )
        for char in ["/", "\\", ":", "*", "?", '"', "<", ">", "|"]:
            cleaned = cleaned.replace(char, "_")
        # Strip leading/trailing dots and whitespace — Windows silently drops
        # them and that mismatches the path we later try to write to.
        cleaned = cleaned.strip(" .")
        # Avoid Windows reserved device names (CON, PRN, AUX, NUL, COM1-9, LPT1-9)
        reserved = {
            "CON",
            "PRN",
            "AUX",
            "NUL",
            *(f"COM{i}" for i in range(1, 10)),
            *(f"LPT{i}" for i in range(1, 10)),
        }
        if cleaned.upper() in reserved:
            cleaned = f"_{cleaned}"
        return cleaned or "Unknown"

    def _folder_name(self, name: str) -> str:
        """An artist or title folder: `_clean_filename`, at most 40 characters.

        The cut can land behind a dot, and Windows cannot create `foo . .` (WinError 3),
        so the end is stripped once more.
        """
        cut = self._clean_filename(name)[:40].strip()
        return re.sub(r"[\s.]+\Z", "", cut) or self._clean_filename("")

    def _get_safe_dest_path(
        self, artist: str, title: str, filename: str, track_id: Any = None
    ) -> Path:
        """Destination of a track on the stick, folders in this stick's one spelling.

        Case-only variants of an artist or title folder (Stenoz / STENOZ) resolve
        to one name, so every path written into exportLibrary.db and rekordbox.xml
        matches the case on disk (`usb_one_library.FolderNames`).
        """
        return self.folder_names.apply(self._track_dest(track_id, artist, title, filename))

    def _track_dest(self, track_id: Any, artist: str, title: str, filename: str) -> Path:
        """`_raw_dest_path`, or the track's own name where another track asks for that path."""
        return self.track_names.dest(track_id, self._raw_dest_path(artist, title, filename))

    def settle_track_names(
        self, library: Iterable[dict], planned: Collection[str] | None = None
    ) -> None:
        """`TrackNames.settle` for LibrarySource track dicts, the whole library at once."""
        self.track_names.settle(
            (
                (
                    t.get("id"),
                    t["path"],
                    self._raw_dest_path(
                        t.get("artist") or "", t.get("title") or "", Path(t["path"]).name
                    ),
                )
                for t in library
                if t.get("path")
            ),
            planned,
        )

    def _raw_dest_path(self, artist: str, title: str, filename: str) -> Path:
        """
        Build a safe destination path for a track on the USB drive. It says nothing about
        the track: two of the same artist, title and file name get one path
        (`_track_dest` tells them apart).

        Path limits per filesystem (self.filesystem / self.path_limit):
          FAT32  → 240 chars total (conservative Windows MAX_PATH)
          exFAT  → 255 chars per component (no strict total limit)
          NTFS   → 255 chars per component (no strict total limit on modern Windows)

        Pioneer-canonical layout (matches what Rekordbox itself produces):
            <USB>/Contents/<Artist>/<Title>/<file>
        Note: NOT under PIONEER/ and segment 2 is the TRACK TITLE, not the
        album — verified against a real Rekordbox-exported stick. The earlier
        `PIONEER/Contents/<Artist>/<Album>/` layout was non-standard and
        mismatched the paths stored inside exportLibrary.db, which made
        Rekordbox treat tracks as missing on insert.
        """
        contents_dir = self.usb_root / "Contents"
        artist_clean = self._folder_name(artist)
        title_clean = self._folder_name(title)
        file_clean = self._clean_filename(filename)

        dest = contents_dir / artist_clean / title_clean / file_clean

        # Only truncate total path length for FAT32 where MAX_PATH is a hard limit.
        # On NTFS/exFAT the per-component limit (255) is already enforced by _clean_filename.
        if self.filesystem == "FAT32" and len(str(dest)) > self.path_limit:
            excess = len(str(dest)) - self.path_limit
            stem = dest.stem
            ext = dest.suffix
            if len(stem) > excess:
                dest = contents_dir / artist_clean / title_clean / (stem[:-excess] + ext)
            else:
                # Path too deep — flatten to contents root with hash-based name
                dest = contents_dir / f"track_{hashlib.md5(filename.encode()).hexdigest()[:8]}{ext}"
            logger.debug(f"FAT32 path truncated to {len(str(dest))} chars: {dest.name}")

        return dest

    def _relocate_planned(
        self, planned: list[tuple[Path | None, Path]], left_out: list[str]
    ) -> Generator[dict, None, None]:
        """Run the relocation pass over `(local source, USB destination)` pairs.

        `left_out`: stick paths of tracks outside this sync (`TrackNames.files_left_out`).

        Yields one progress event only when something actually happened — the
        counts come from the pass itself, never from an assumption.
        """
        from .usb_history import kept_audio
        from .usb_one_library import relocate_audio_files

        if not planned:
            return
        # `planned` carries raw destinations: settle the folder spellings over the
        # whole plan first, then move what is already on the stick.
        # Audio a library backup on the stick needs stays where it is.
        self.folder_names.hold(kept_audio(self.usb_root))
        self.folder_names.settle(d for _, d in planned)
        planned = [(s, self.folder_names.apply(d)) for s, d in planned]
        report = relocate_audio_files(
            self.usb_root,
            planned,
            contents_dir=self.usb_root / "Contents",
            names=self.folder_names,
            left_out=left_out,
        )
        if any(report[k] for k in ("relocated", "copied", "collisions", "errors")):
            yield {
                "stage": "relocate",
                "message": (
                    f"Moved {report['relocated']} file(s) in place "
                    f"({report['copied']} copied, {report['collisions']} collision(s), "
                    f"{report['errors']} error(s))"
                ),
                "progress": 1,
                "report": report,
            }

    def _relocate_before_copy(
        self, tracks: list[dict], library: list[dict] | None = None
    ) -> Generator[dict, None, None]:
        """Relocation pass for the LibrarySource track dicts (XML-mode legacy sync).

        `library`: all tracks of the library, when `tracks` is only a part of them.
        """
        planned: list[tuple[Path | None, Path]] = []
        for t in tracks:
            raw = t.get("path") or ""
            if not raw:
                continue
            local = Path(raw)
            try:
                if not local.exists():
                    continue
            except OSError:
                continue
            planned.append(
                (
                    local,
                    self._track_dest(
                        t.get("id"), t.get("artist", "") or "", t.get("title", "") or "", local.name
                    ),
                )
            )
        left_out = self.track_names.files_left_out(
            (t.get("id") for t in library or tracks), (t.get("id") for t in tracks)
        )
        yield from self._relocate_planned(planned, left_out)

    def _copy_into_stick(self, src: Path, dest: Path) -> bool:
        """Copy one audio file to the stick; False when an equal-size copy was already there.

        With `copy_new_audio` off (metadata sync) nothing is copied: the file on the
        stick stays as it is.
        """
        if not self.copy_new_audio:
            return False
        if self._files_since_check % _CHECK_STICK_EVERY_FILES == 0:
            self.check_stick()
        self._files_since_check += 1
        copied = True
        for event in self._copy_file_stream(src, dest):
            if event.get("stage") == "copy_skip":
                copied = False
        return copied

    def _copy_file_stream(self, src: Path, dest: Path) -> Generator[dict, None, None]:
        """Req 18 & 19: Chunk-based streaming & Deduplication."""
        dest.parent.mkdir(parents=True, exist_ok=True)

        # Req 18: Deduplication -> check if exists and size matches
        if dest.exists() and src.exists() and dest.stat().st_size == src.stat().st_size:
            yield {"stage": "copy_skip", "message": f"Deduplicated (already exists): {dest.name}"}
            return

        # Req 16: Check Disk Full proactively (use drive root for disk_usage)
        try:
            _, _, free = shutil.disk_usage(str(self.usb_root))
            if src.stat().st_size > free:
                raise OSError(errno.ENOSPC, "No space left on USB device")
        except Exception as e:
            if "No space left" in str(e):
                raise

        # Req 19: Chunk-based streaming
        total_size = src.stat().st_size
        copied = 0
        chunk_size = 1024 * 1024 * 4  # 4MB chunks

        # Req 14 & 15: Disconnect safety -> write to .tmp, then atomic rename
        tmp_dest = dest.with_suffix(dest.suffix + ".tmp")

        try:
            with open(src, "rb") as fsrc, open(tmp_dest, "wb") as fdst:
                while True:
                    buf = fsrc.read(chunk_size)
                    if not buf:
                        break
                    fdst.write(buf)
                    copied += len(buf)
                    yield {
                        "stage": "copying",
                        "message": f"Copying {dest.name}",
                        "copied": copied,
                        "total": total_size,
                    }

            # Atomic rename if completed successfully
            tmp_dest.replace(dest)
        except Exception as e:
            # Cleanup temp file on failure
            if tmp_dest.exists():
                try:
                    tmp_dest.unlink()
                except OSError as cleanup_err:
                    logger.warning(
                        "usb_manager: temp cleanup of %s failed (%s)",
                        tmp_dest,
                        cleanup_err,
                    )
            raise e

    @staticmethod
    def _xml_safe(value: str) -> str:
        """Strip characters illegal in XML 1.0 attribute values.

        XML 1.0 only allows: #x9 | #xA | #xD | [#x20-#xD7FF] | [#xE000-#xFFFD]
        Track names from Rekordbox can contain ASCII control characters (e.g.
        \\x13 = DC3) which cause xml.etree.ElementTree to write values that it
        then refuses to parse — producing a RecordBox XML that Rekordbox itself
        cannot read. U+FFFE, U+FFFF and lone surrogates do the same.
        """
        # Remove everything below 0x20 except tab (0x09), LF (0x0A), CR (0x0D)
        return re.sub(
            r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F\ud800-\udfff\ufffe\uffff]", "", str(value or "")
        )

    def _sync_library_legacy(
        self, profile: dict, playlist_ids: list[str] | None = None
    ) -> Generator[dict, None, None]:
        """Legacy Sync (Library Legacy): Exports library and audio to USB."""
        yield {
            "stage": "lib_legacy",
            "message": "Starting Library Legacy (XML & Audio) sync...",
            "progress": 0,
        }
        try:
            import xml.etree.ElementTree as ET

            target = self.usb_pioneer / "rekordbox.xml"

            # Mode-agnostic source: when the active library is a Standalone-XML
            # we cannot open it as SQLCipher-encrypted master.db. Fall back to
            # the in-memory LibrarySource which iterates xml_db.tracks.
            is_xml_source = str(self.local_path).lower().endswith(".xml")
            if is_xml_source:
                logger.info("[USB-Legacy] XML-mode source detected — using LibrarySource path")
                yield from self._sync_library_legacy_from_xml(playlist_ids, target)
                return

            # We use the local master.db to generate a clean XML
            import rbox

            from .xml_generator import xml_rating

            db = rbox.MasterDb(str(self.local_path))

            # Simple XML generation
            root = ET.Element("DJ_PLAYLISTS", Version="1.0.0")

            # Filter tracks if playlist_ids provided.
            #
            # Historical bug: rbox.MasterDb has NO get_playlist() method (it's
            # get_playlist_by_id) and NO get_playlist_content() method (it's
            # get_playlist_contents — plural). Both raised AttributeError and were
            # swallowed by `except: pass`, leaving target_track_ids empty. The
            # subsequent filter then fell through to "copy all tracks", which in
            # practice silently skipped everything (SoundCloud streams, unresolved
            # paths) and reported success with zero files copied.
            target_track_ids = set()
            if playlist_ids:
                for pl_id in playlist_ids:
                    try:
                        # get_playlist_contents accepts a string ID and yields
                        # DjmdContent objects — extract .id from each.
                        count = 0
                        for content in db.get_playlist_contents(str(pl_id)):
                            target_track_ids.add(str(content.id))
                            count += 1
                        logger.info(f"Playlist {pl_id}: resolved {count} tracks for USB sync")
                    except Exception as e:
                        logger.warning(
                            f"Failed to resolve playlist {pl_id}: {type(e).__name__}: {e}"
                        )

                # If the user asked for specific playlists but none resolved,
                # abort instead of silently copying the entire library.
                if not target_track_ids:
                    yield {
                        "stage": "error",
                        "message": "No tracks found in selected playlists (check playlist IDs)",
                        "progress": -1,
                    }
                    return

            contents = list(db.get_contents())
            tracks_to_export = [
                t for t in contents if not target_track_ids or str(t.id) in target_track_ids
            ]
            logger.info(
                f"USB sync: {len(tracks_to_export)} tracks to process (filter={'playlists' if target_track_ids else 'full library'})"
            )

            collection = ET.SubElement(root, "COLLECTION", Entries=str(len(tracks_to_export)))

            # One bulk query per table instead of two by-id queries per track.
            artist_name_of = _NameLookup(db, "get_artists", "get_artist_by_id")
            album_name_of = _NameLookup(db, "get_albums", "get_album_by_id")
            key_name_of = _NameLookup(db, "get_keys", "get_key_by_id")
            genre_name_of = _NameLookup(db, "get_genres", "get_genre_by_id")

            self.track_names.settle(
                (
                    (
                        t.id,
                        t.folder_path,
                        self._raw_dest_path(
                            artist_name_of(getattr(t, "artist_id", None)),
                            getattr(t, "title", "") or "",
                            _stick_file_name(t),
                        ),
                    )
                    for t in contents
                    if getattr(t, "folder_path", "")
                ),
                planned={str(t.id) for t in tracks_to_export},
            )

            # An artist merge only changes where a track belongs. Move what is
            # already on the stick before the copy loop calls it missing.
            relocation_plan: list[tuple[Path | None, Path]] = []
            for t in tracks_to_export:
                raw_path = getattr(t, "folder_path", "") or ""
                if _is_streaming_pseudo_path(raw_path):
                    continue
                try:
                    local_candidate = Path(raw_path).resolve(strict=False)
                except (OSError, ValueError):
                    local_candidate = Path(raw_path)
                try:
                    if not local_candidate.exists():
                        continue
                except OSError:
                    continue
                relocation_plan.append(
                    (
                        local_candidate,
                        self._track_dest(
                            t.id,
                            artist_name_of(getattr(t, "artist_id", None)),
                            getattr(t, "title", "") or "",
                            _stick_file_name(t),
                        ),
                    )
                )
            left_out = self.track_names.files_left_out(
                (t.id for t in contents), (t.id for t in tracks_to_export)
            )
            yield from self._relocate_planned(relocation_plan, left_out)

            skipped_streaming = 0
            skipped_missing = 0
            copied_ok = 0
            already_on_stick = 0

            for i, t in enumerate(tracks_to_export):
                artist_name = artist_name_of(getattr(t, "artist_id", None))
                album_name = album_name_of(getattr(t, "album_id", None))
                title = getattr(t, "title", "") or ""

                # rbox's DjmdContent.folder_path is actually the FULL FILE PATH
                # (not a folder), e.g. '<user_dir>/Music/.../MTHN - Beginning.m4a'.
                # The old code did `folder_path + '/' + file_name_l` which doubled
                # the filename ('/MTHN - Beginning.m4a/MTHN - Beginning.m4a') and
                # silently failed for every single track — reporting "sync complete"
                # with zero files copied. See debug survey: 3322/3322 local tracks
                # have folder_path as a full file path, 0 have it as a real folder.
                local_path_str = getattr(t, "folder_path", "") or ""
                local_file = _stick_file_name(t)

                # Skip streaming-service pseudo-tracks (SoundCloud, Spotify, etc.)
                # — they store a URI scheme in folder_path instead of a real path.
                if (
                    ":" in local_path_str[:12]
                    and local_path_str[1:3] != ":\\"
                    and local_path_str[1:3] != ":/"
                ):
                    # Matches soundcloud:tracks:123, spotify:track:abc, etc.
                    # but NOT Windows drive letters like "C:/" or "C:\"
                    if local_path_str.split(":", 1)[0].lower() in (
                        "soundcloud",
                        "spotify",
                        "tidal",
                        "beatport",
                        "http",
                        "https",
                    ):
                        skipped_streaming += 1
                        continue

                # Req 30: Resolve symlinks to avoid infinite loops and get absolute real paths
                try:
                    local_path = Path(local_path_str).resolve(strict=False)
                except Exception:
                    local_path = Path(local_path_str)

                usb_dest_path = None
                if local_path.exists():
                    # Path is keyed on title (Pioneer-canonical), but we still
                    # surface album_name to the XML <Album> attribute below.
                    usb_dest_path = self._get_safe_dest_path(artist_name, title, local_file, t.id)
                    if not self.copy_new_audio and not usb_dest_path.exists():
                        self.not_on_stick += 1
                        continue
                    try:
                        # Copy the file to USB with chunk streaming progress
                        if self._copy_into_stick(local_path, usb_dest_path):
                            copied_ok += 1
                        else:
                            already_on_stick += 1
                    except OSError as e:
                        logger.error(f"Copy failed for {local_file}: {e}")

                        err_code = getattr(e, "winerror", None) or getattr(e, "errno", None)

                        # Req 16: ENOSPC / Disk Full (Win: 112, 39, Unix: 28)
                        if err_code in (112, 39, 28) or "No space left" in str(e):
                            raise Exception("Device is full (ENOSPC). Sync aborted.")

                        # Req 22: Disconnect detection — ENOENT (errno 2) alone is
                        # ambiguous: it fires for illegal filenames (Windows strips
                        # trailing dots/spaces), missing sources, etc. A real USB
                        # disconnect means the drive ROOT no longer exists. Probe
                        # that before aborting the entire batch over one bad file.
                        disconnect_codes = (
                            21,
                            31,
                            1167,
                            3,
                        )  # Win: dev not ready / disk removed / not accessible
                        drive_gone = False
                        try:
                            drive_gone = not self.usb_root.exists()
                        except Exception:
                            drive_gone = True
                        if err_code in disconnect_codes or drive_gone:
                            raise Exception("USB Drive disconnected or inaccessible. Sync aborted.")

                        # Req 25: OS File Locks
                        if isinstance(e, PermissionError) or err_code in (5, 32):
                            logger.warning(
                                f"PermissionError: file '{local_file}' may be locked by Rekordbox. Skipping without aborting batch."
                            )
                            continue

                        # ENOENT / ENOTDIR / invalid-name paths — skip the bad
                        # track, keep syncing the rest. Previous behavior treated
                        # ENOENT as disconnect and killed the whole batch.
                        logger.warning(
                            f"Skipping '{local_file}' after OSError (err={err_code}): {e}"
                        )
                        continue
                else:
                    skipped_missing += 1
                    logger.warning(f"Audio file missing locally, skipping copy: {local_path}")

                # XML Location -> URL Encode
                import urllib.parse

                if usb_dest_path:
                    # Build absolute path string: Path("E:\\PIONEER\\...") → "E:/PIONEER/..."
                    # Use resolve() to guarantee an absolute path (drive letter + backslash root)
                    # before stringifying, so "E:PIONEER" never appears in the URL.
                    abs_dest = usb_dest_path.resolve()
                    loc_val = f"file://localhost/{abs_dest!s}".replace("\\", "/")
                else:
                    loc_val = f"file://localhost/{local_path_str}".replace("\\", "/")

                # Percent-encode everything except already-safe URL chars.
                # safe=":/." keeps drive letters, slashes, and dots unencoded.
                loc_val = urllib.parse.quote(loc_val, safe=":/./-_~")

                # _xml_safe strips ASCII control characters (e.g. \x13 DC3) that
                # some Rekordbox track names contain — they make ElementTree write
                # invalid XML that nothing (including Rekordbox) can re-parse.
                over = self.metadata_overlay.get(str(t.id), {})
                # rbox `bpm` is BPM x100, AverageBpm is plain BPM, and so is the overlay
                # (a beat grid kept on the stick).
                bpm = over["bpm"] if "bpm" in over else (getattr(t, "bpm", 0) or 0) / 100
                # Stars 0-5 on both sides; the XML format counts 51 per star.
                rating = xml_rating(over.get("rating", getattr(t, "rating", 0))) or 0
                ET.SubElement(
                    collection,
                    "TRACK",
                    TrackID=str(t.id),
                    Name=self._xml_safe(getattr(t, "title", "") or ""),
                    Artist=self._xml_safe(artist_name),
                    Album=self._xml_safe(album_name),
                    TotalTime=str(int(getattr(t, "length", 0) or 0)),
                    AverageBpm=f"{float(bpm or 0):.2f}",
                    Tonality=self._xml_safe(key_name_of(getattr(t, "key_id", None))),
                    Genre=self._xml_safe(genre_name_of(getattr(t, "genre_id", None))),
                    Rating=str(rating),
                    Comments=self._xml_safe(over.get("comment", getattr(t, "commnt", "") or "")),
                    Location=loc_val,
                    **_xml_colour_attr(over.get("color_id", getattr(t, "color_id", 0))),
                )
                if i % 10 == 0:
                    yield {
                        "stage": "lib_legacy",
                        "message": f"Copying & Exporting: {i}/{len(tracks_to_export)}",
                        "progress": int((i / max(len(tracks_to_export), 1)) * 90),
                    }

            # Also export the Playlists if provided.
            # Same rbox method-name fix as above (get_playlist_by_id + get_playlist_contents).
            # System playlists like "Import" are filtered out — they're local
            # working-memory buckets and would just clutter the CDJ menu.
            if playlist_ids:
                node_pl = ET.SubElement(root, "PLAYLISTS")
                for pl_id in playlist_ids:
                    try:
                        pl = db.get_playlist_by_id(str(pl_id))
                        if not pl:
                            continue
                        pl_name = getattr(pl, "name", "") or ""
                        if _is_excluded_playlist(pl_name):
                            logger.info(f"[USB-Legacy] Skipping excluded playlist '{pl_name}'")
                            continue
                        pl_elem = ET.SubElement(
                            node_pl, "NODE", Name=self._xml_safe(pl_name), Type="1"
                        )
                        for content in db.get_playlist_contents(str(pl_id)):
                            ET.SubElement(pl_elem, "TRACK", Key=str(content.id))
                    except Exception as e:
                        logger.warning(
                            f"Failed to export playlist {pl_id} to XML: {type(e).__name__}: {e}"
                        )

            self.check_stick()
            # Remove stale .corrupt leftover from a previous failed sync before
            # writing the new file — otherwise the reader sees the old bad file.
            corrupt_path = target.with_suffix(".xml.corrupt")
            if corrupt_path.exists():
                try:
                    corrupt_path.unlink()
                    logger.info(f"Removed stale corrupt XML: {corrupt_path}")
                except Exception as e:
                    logger.warning(f"Could not remove corrupt XML: {e}")

            tree = ET.ElementTree(root)
            with open(target, "wb") as f:
                tree.write(f, encoding="UTF-8", xml_declaration=True)

            # Req 22: UI-state mismatch -> Give OS buffers 1.5s to flush before declaring 100% complete
            yield {
                "stage": "flushing",
                "message": "Flushing OS file buffers to USB, please wait...",
                "progress": 99,
            }
            time.sleep(1.5)

            summary = (
                f"{copied_ok} copied, {already_on_stick} already on the stick, "
                f"{skipped_missing} missing locally, {skipped_streaming} streaming (skipped)"
            )
            logger.info(f"Legacy sync finished: {summary}")
            yield {
                "stage": "complete",
                "message": f"Synced: {summary}",
                "progress": 100,
                "copied": copied_ok,
                "already_on_stick": already_on_stick,
                "skipped_missing": skipped_missing,
                "skipped_streaming": skipped_streaming,
            }
        except StickSwappedError:
            raise
        except Exception as e:
            logger.error(f"Library Legacy sync failed: {e}")
            yield {"stage": "error", "message": f"Library Legacy sync failed: {e}", "progress": -1}

    def _sync_library_legacy_from_xml(
        self,
        playlist_ids: list[str],
        target: Path,
    ) -> Generator[dict, None, None]:
        """Legacy XML sync sourced from RekordboxXMLDB (Standalone mode).
        Mirrors _sync_library_legacy's master.db path but pulls everything
        through LibrarySource so the operation works without rbox.MasterDb.
        """
        import urllib.parse
        import xml.etree.ElementTree as ET

        from .database import db as global_db
        from .library_source import from_db
        from .xml_generator import xml_rating

        source = from_db(global_db)
        all_tracks = list(source.iter_tracks())

        # Filter by selected playlists
        target_track_ids: set = set()
        if playlist_ids:
            for pid in playlist_ids:
                target_track_ids.update(source.get_playlist_track_ids(pid))
            if not target_track_ids:
                yield {
                    "stage": "error",
                    "message": "No tracks in selected playlists",
                    "progress": -1,
                }
                return

        tracks_to_export = [
            t for t in all_tracks if not target_track_ids or t["id"] in target_track_ids
        ]
        logger.info(f"[USB-Legacy-XML] {len(tracks_to_export)} tracks to process")

        self.settle_track_names(all_tracks, planned={str(t["id"]) for t in tracks_to_export})

        # An artist merge changes only the destination path of an already
        # exported track. Move those first, so the copy loop below sees them
        # in place instead of re-copying gigabytes of unchanged audio.
        yield from self._relocate_before_copy(tracks_to_export, all_tracks)

        root = ET.Element("DJ_PLAYLISTS", Version="1.0.0")
        collection = ET.SubElement(root, "COLLECTION", Entries=str(len(tracks_to_export)))

        skipped_missing = 0
        skipped_streaming = 0
        copied_ok = 0
        already_on_stick = 0

        for i, t in enumerate(tracks_to_export):
            local_path_str = t.get("path") or ""
            if not local_path_str:
                skipped_missing += 1
                continue

            # Skip streaming pseudo-paths
            if ":" in local_path_str[:12] and local_path_str[1:3] not in (":\\", ":/"):
                if local_path_str.split(":", 1)[0].lower() in (
                    "soundcloud",
                    "spotify",
                    "tidal",
                    "beatport",
                    "http",
                    "https",
                ):
                    skipped_streaming += 1
                    continue

            try:
                local_path = Path(local_path_str).resolve(strict=False)
            except Exception:
                local_path = Path(local_path_str)
            local_file = local_path.name

            usb_dest_path = None
            if local_path.exists():
                # Pioneer-canonical layout: <USB>/Contents/<Artist>/<Title>/<file>
                usb_dest_path = self._get_safe_dest_path(
                    t.get("artist", ""), t.get("title", ""), local_file, t["id"]
                )
                if not self.copy_new_audio and not usb_dest_path.exists():
                    self.not_on_stick += 1
                    continue
                try:
                    if self._copy_into_stick(local_path, usb_dest_path):
                        copied_ok += 1
                    else:
                        already_on_stick += 1
                except OSError as e:
                    logger.warning(f"[USB-Legacy-XML] Copy failed for {local_file}: {e}")
                    err_code = getattr(e, "winerror", None) or getattr(e, "errno", None)
                    if err_code in (112, 39, 28) or "No space left" in str(e):
                        raise Exception("Device is full (ENOSPC). Sync aborted.")
                    if (err_code in (21, 31, 1167, 3)) or not self.usb_root.exists():
                        raise Exception("USB Drive disconnected. Sync aborted.")
                    continue
            else:
                skipped_missing += 1
                logger.warning(f"[USB-Legacy-XML] Missing locally: {local_path}")

            if usb_dest_path:
                abs_dest = usb_dest_path.resolve()
                loc_val = f"file://localhost/{abs_dest!s}".replace("\\", "/")
            else:
                loc_val = f"file://localhost/{local_path_str}".replace("\\", "/")
            loc_val = urllib.parse.quote(loc_val, safe=":/./-_~")

            ET.SubElement(
                collection,
                "TRACK",
                TrackID=str(t["id"]),
                Name=self._xml_safe(t.get("title", "")),
                Artist=self._xml_safe(t.get("artist", "")),
                Album=self._xml_safe(t.get("album", "")),
                TotalTime=str(int((t.get("duration_ms", 0) or 0) / 1000)),
                AverageBpm=f"{float(t.get('bpm', 0) or 0):.2f}",
                Tonality=self._xml_safe(t.get("key", "")),
                Genre=self._xml_safe(t.get("genre", "")),
                Label=self._xml_safe(t.get("label", "")),
                Rating=str(xml_rating(t.get("rating")) or 0),
                Comments=self._xml_safe(t.get("comment", "")),
                Location=loc_val,
                **_xml_colour_attr(t.get("color_id")),
            )
            if i % 10 == 0:
                yield {
                    "stage": "lib_legacy",
                    "message": f"Copying {i}/{len(tracks_to_export)}",
                    "progress": int((i / max(len(tracks_to_export), 1)) * 90),
                }

        # Playlist tree — filter out excluded playlists ("Import" etc.)
        all_playlists = [
            pl for pl in source.iter_playlists() if not _is_excluded_playlist(pl.get("name", ""))
        ]
        excluded_count = len(list(source.iter_playlists())) - len(all_playlists)
        if excluded_count:
            logger.info(
                f"[USB-Legacy-XML] Excluded {excluded_count} system playlist(s) from USB export"
            )

        playlists_root = ET.SubElement(root, "PLAYLISTS")
        playlists_root_node = ET.SubElement(
            playlists_root, "NODE", Name="ROOT", Type="0", Count=str(len(all_playlists))
        )
        for pl in all_playlists:
            if playlist_ids and str(pl["id"]) not in playlist_ids:
                continue
            node = ET.SubElement(
                playlists_root_node,
                "NODE",
                Name=self._xml_safe(pl.get("name", "")),
                Type=pl.get("type", "1"),
            )
            if pl.get("type") in ("1", "4"):
                node.set("Entries", str(len(pl.get("track_ids", []))))
                for tid in pl.get("track_ids", []):
                    ET.SubElement(node, "TRACK", Key=str(tid))

        # Atomic write
        self.check_stick()
        corrupt_path = target.with_suffix(".xml.corrupt")
        if corrupt_path.exists():
            try:
                corrupt_path.unlink()
            except OSError as e:
                logger.debug(
                    "usb_manager: failed to remove stale corrupt file %s (%s)",
                    corrupt_path,
                    e,
                )
        tree = ET.ElementTree(root)
        with open(target, "wb") as f:
            tree.write(f, encoding="UTF-8", xml_declaration=True)

        yield {"stage": "flushing", "message": "Flushing OS buffers…", "progress": 99}
        time.sleep(1.0)

        summary = (
            f"{copied_ok} copied, {already_on_stick} already on the stick, "
            f"{skipped_missing} missing, {skipped_streaming} streaming (skipped)"
        )
        logger.info(f"[USB-Legacy-XML] complete: {summary}")
        yield {
            "stage": "complete",
            "message": f"Synced (XML): {summary}",
            "progress": 100,
            "copied": copied_ok,
            "already_on_stick": already_on_stick,
            "skipped_missing": skipped_missing,
            "skipped_streaming": skipped_streaming,
        }

    def sync_metadata(
        self,
        profile: dict,
        library_types: list[str] | None = None,
        options: Any = None,
    ) -> Generator[dict, None, None]:
        """Metadata-only sync, no audio copied: modes, direction and categories.

        `options` is a `usb_metadata_sync.SyncOptions`; None = PC is Main with every
        category (rewrite exportLibrary.db, export.pdb and rekordbox.xml from the
        library). Covers the tracks of the stick's last sync (`sync_playlists`, else the
        whole collection) whose files are on the stick; the rest are counted, left out.
        `warnings` of the last event holds those of the stick writers.
        """
        from .usb_metadata_sync import MetadataSync, SyncOptions

        types = library_types or ["library_one", "library_legacy"]
        sync = MetadataSync(self, profile, options or SyncOptions())
        try:
            self.check_stick()
            for event in sync.run(types):
                if event.get("stage") in ("complete", "error"):
                    event = {**event, "warnings": sync.writer_warnings}
                yield event
        except StickSwappedError as e:
            yield {
                "stage": "error",
                "message": str(e),
                "progress": -1,
                "warnings": sync.writer_warnings,
            }

    def _reset_metadata_baseline(self) -> "WriteStart":
        """A normal sync rewrites every row from the library: the old metadata-sync
        baseline goes before the writers run. Returns the stick files' state and the
        library as the writers start, so the seed after them knows which files this
        sync wrote and does not take an edit made meanwhile as written."""
        from .database import db
        from .library_source import from_db
        from .usb_metadata_sync import BASELINE_NAME, WriteStart

        try:
            (self.usb_pioneer / BASELINE_NAME).unlink(missing_ok=True)
        except OSError as e:
            logger.warning("usb_manager: metadata baseline not removed (%s)", e)
        return WriteStart.take(self.usb_pioneer, lambda: from_db(db).iter_tracks())

    def _seed_metadata_baseline(
        self, profile: dict, library_types: list[str], before: "WriteStart"
    ) -> None:
        """Both sides hold the library's values now: record them as the metadata-sync
        baseline, so the next smart sync tells a later change on either side from an
        old value (without one it could not, PR #141 review)."""
        from .usb_metadata_sync import MetadataSync, SyncOptions

        try:
            sync = MetadataSync(self, profile, SyncOptions())
            sync.library_types = list(library_types)
            sync.seed(before)
        except Exception as e:  # rbox / file system: no common base type
            logger.warning("usb_manager: metadata baseline not recorded (%s)", e)

    def _remap_paths(self, profile: dict):
        """Update FolderPath in USB DB to use the USB drive letter."""
        pass


# --- USB Actions ---


class UsbActions:
    """High-level USB operations."""

    @staticmethod
    def eject(drive: str) -> dict:
        """Safely eject a USB drive on Windows with timeout/verification (Req 23)."""
        drive_letter = _drive_letter(drive)
        if drive_letter is None:
            return {"status": "error", "message": "Invalid drive."}
        try:
            # Use PowerShell to eject
            ps_cmd = (
                f"(New-Object -COM Shell.Application)"
                f".NameSpace(17).ParseName('{drive_letter}:').InvokeVerb('Eject')"
            )
            logger.info("ps eject start: drive=%s:", drive_letter)
            _t0 = time.monotonic()
            result = subprocess.run(
                ["powershell", "-Command", ps_cmd], capture_output=True, text=True, timeout=10
            )
            _elapsed = time.monotonic() - _t0
            logger.info(
                "ps eject done: drive=%s: rc=%s elapsed=%.2fs",
                drive_letter,
                result.returncode,
                _elapsed,
            )

            # Polling loop: Wait up to 5s for the OS to unmount it
            ejected = False
            for _ in range(10):
                if not Path(f"{drive_letter}:\\").exists():
                    ejected = True
                    break
                time.sleep(0.5)

            if ejected or result.returncode == 0:
                logger.info(f"Drive {drive_letter}: ejected safely")
                return {
                    "status": "success",
                    "message": f"Drive {drive_letter}: ejected safely. It is now safe to remove.",
                }
            else:
                return {
                    "status": "error",
                    "message": result.stderr or "Drive is busy and could not be ejected cleanly.",
                }
        except Exception as e:
            return {"status": "error", "message": f"Eject command failed: {e}"}

    @staticmethod
    def set_label(drive: str, new_label: str) -> dict:
        """Sets the volume label for a drive."""
        try:
            drive_root = f"{drive.rstrip(os.sep)}{os.sep}"  # Ensure X:\ format
            if not _windll.kernel32.SetVolumeLabelW(drive_root, new_label):
                error = _get_last_error()
                return {"status": "error", "message": f"Failed to rename (Error {error})"}
            return {"status": "success", "message": f"Renamed to {new_label}"}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    @staticmethod
    def format_drive(drive: str, label: str = "CDJ", filesystem: str = "FAT32") -> dict:
        """
        Wipe and re-format a USB drive, then re-create the Pioneer skeleton.

        DESTRUCTIVE — all existing data on the drive is lost. Callers must
        gate this behind explicit double-confirmation in the UI; this method
        does not prompt.

        Supported filesystems: FAT32 (CDJ-2000NXS2 + CDJ-3000), exFAT (CDJ-3000
        only — needed for files >4GB).

        Platform support:
          * Windows: PowerShell `Format-Volume`
          * Linux:   `mkfs.vfat` / `mkfs.exfat` (drive must be a block device)
          * macOS:   `diskutil eraseDisk`
        """
        import platform
        import subprocess as sp

        # Defence in depth: the route gates this too, but format_drive is a
        # public static method and nothing stopped a direct call from wiping
        # the system volume.
        refusal = refuse_reason_for_format(drive)
        if refusal:
            logger.error("format_drive refused: drive=%s reason=%s", drive, refusal)
            return {"status": "error", "message": refusal}

        fs = (filesystem or "FAT32").upper()
        if fs not in ("FAT32", "EXFAT"):
            return {"status": "error", "message": f"Unsupported filesystem: {fs}"}

        # Sanitise label — most filesystems impose limits.
        safe_label = "".join(c for c in (label or "CDJ") if c.isalnum() or c in " _-")[:11] or "CDJ"

        system = platform.system()
        try:
            if system == "Windows":
                drive_letter = _drive_letter(drive)
                if drive_letter is None:
                    return {"status": "error", "message": "Invalid drive."}
                ps_fs = "FAT32" if fs == "FAT32" else "exFAT"
                # -Confirm:$false suppresses interactive prompt; -Force overrides
                # the "drive contains data" guard.
                cmd = (
                    f"Format-Volume -DriveLetter {drive_letter} -FileSystem {ps_fs} "
                    f"-NewFileSystemLabel '{safe_label}' -Confirm:$false -Force"
                )
                proc = sp.run(
                    ["powershell", "-NoProfile", "-Command", cmd],
                    capture_output=True,
                    text=True,
                    timeout=600,
                )
                if proc.returncode != 0:
                    return {
                        "status": "error",
                        "message": (proc.stderr or proc.stdout or "Format failed").strip(),
                    }

                # Re-create PIONEER skeleton (settings DATs).
                drive_root = f"{drive_letter}:\\"
                formatted = f"Drive {drive_letter}: formatted as {ps_fs} '{safe_label}'"
                try:
                    UsbDetector.initialize_usb(drive_root)
                except Exception as exc:  # the wipe is done: no failure after it may hide that
                    logger.error("format_drive: no Pioneer folders on %s: %s", drive_root, exc)
                    reason = str(getattr(exc, "strerror", None) or exc or type(exc).__name__)
                    return {
                        "status": "success",
                        "prepared": False,
                        "message": f"{formatted}, but the Pioneer folders could not be created: "
                        f"{reason.rstrip('.')}. Use Initialize.",
                    }
                return {
                    "status": "success",
                    "prepared": True,
                    "message": f"{formatted} and CDJ-prepared.",
                }

            elif system == "Linux":
                # On Linux `drive` must be a block device path (e.g. /dev/sdb1).
                if not drive or not drive.startswith("/dev/"):
                    return {
                        "status": "error",
                        "message": "Linux: pass a block device path like /dev/sdb1.",
                    }
                tool = "mkfs.vfat" if fs == "FAT32" else "mkfs.exfat"
                args = (
                    [tool, "-F", "32", "-n", safe_label, drive]
                    if fs == "FAT32"
                    else [tool, "-n", safe_label, drive]
                )
                proc = sp.run(args, capture_output=True, text=True, timeout=600)
                if proc.returncode != 0:
                    return {"status": "error", "message": (proc.stderr or proc.stdout).strip()}
                return {
                    "status": "success",
                    "message": f"Formatted {drive} as {fs}. Mount it, then run /api/usb/initialize.",
                }

            elif system == "Darwin":
                # macOS: drive should be a disk identifier like disk2 or /dev/disk2.
                ident = drive.replace("/dev/", "")
                fs_arg = "MS-DOS" if fs == "FAT32" else "ExFAT"
                proc = sp.run(
                    ["diskutil", "eraseDisk", fs_arg, safe_label, ident],
                    capture_output=True,
                    text=True,
                    timeout=600,
                )
                if proc.returncode != 0:
                    return {"status": "error", "message": (proc.stderr or proc.stdout).strip()}
                return {
                    "status": "success",
                    "message": f"Erased {ident} as {fs_arg} '{safe_label}'.",
                }
            else:
                return {"status": "error", "message": f"Unsupported platform: {system}"}
        except sp.TimeoutExpired:
            return {
                "status": "error",
                "message": "Format command timed out (>10 min). Drive may be unhealthy.",
            }
        except FileNotFoundError as exc:
            return {"status": "error", "message": f"Format tool not found: {exc}"}
        except Exception as exc:
            logger.error("format_drive failed: %s", exc, exc_info=True)
            return {"status": "error", "message": str(exc)}

    @staticmethod
    def reset(profile: dict) -> dict:
        """Delete the Rekordbox data in PIONEER and rebuild the empty structure.

        Stays: the library backups of earlier syncs (`PIONEER/.lms-backup-*`) and all
        audio. Refused while a sync runs on the stick.
        """
        from .usb_history import BACKUP_PREFIX

        root = _stick_root(profile.get("drive", ""))
        pioneer_path = root / "PIONEER" if root else None
        if root is None or pioneer_path is None or not pioneer_path.exists():
            return {"status": "error", "message": "No PIONEER folder found"}

        try:
            with locked_sync(root):
                # Backup the existing DB just in case
                db_path = pioneer_path / "rekordbox" / "exportLibrary.db"
                if db_path.exists():
                    backup = root / f"exportLibrary_reset_backup_{int(time.time())}.db"
                    shutil.copy2(db_path, backup)

                for entry in sorted(pioneer_path.iterdir()):
                    if entry.name.startswith(BACKUP_PREFIX):
                        continue
                    try:
                        if entry.is_dir() and not entry.is_symlink():
                            shutil.rmtree(entry)
                        else:
                            entry.unlink()
                    except OSError as exc:
                        logger.error("usb_manager: reset stopped at %s: %s", entry, exc)
                        return {
                            "status": "error",
                            "message": (
                                f"Reset not finished: PIONEER/{entry.name} could not be deleted "
                                f"({exc.strerror or exc}). Some Rekordbox data may already be "
                                f"gone. Close programs that use the stick, then reset again."
                            ),
                        }

                # Recreate structure
                for name in ("rekordbox", "USBANLZ", "Artwork"):
                    (pioneer_path / name).mkdir(parents=True, exist_ok=True)

                # Reset profile
                profile["last_sync"] = None
                profile["track_count"] = 0
                UsbProfileManager.save_profile(profile)

            return {"status": "success", "message": "USB reset complete. Run sync to repopulate."}
        except StickLockedError as e:
            return {"status": "error", "message": f"{e} Nothing was deleted."}
        except Exception as e:
            logger.error("usb_manager: reset failed: %s", e)
            return {"status": "error", "message": str(e)}

    @staticmethod
    def _sync_each(local_db_path: str) -> Generator[dict, None, None]:
        """The events of `update_all` before it adds up what failed."""
        UsbDetector.scan()
        profiles = UsbProfileManager.get_profiles()
        connected_profiles = [p for p in profiles if p.get("connected")]

        if not connected_profiles:
            yield {
                "stage": "complete",
                "message": "No connected USB devices with profiles found",
                "progress": 100,
            }
            return

        total = len(connected_profiles)
        for i, profile in enumerate(connected_profiles):
            base_progress = int((i / total) * 100)
            # Never empty: `update_all` tells the sticks apart by it.
            name = profile.get("label") or profile["device_id"]
            yield {
                "stage": "device",
                "message": f"Syncing {name}...",
                "progress": base_progress,
                "device": name,
            }

            # The stored letter may belong to another stick by now, also since the scan
            # above: an earlier device of this loop can take minutes.
            try:
                live = UsbProfileManager.resolve_connected(profile["device_id"])
                if live is None:
                    raise LookupError("The profile was deleted. Nothing was changed.")
            except (StickNotConnectedError, DuplicateStickIdError, LookupError) as e:
                yield {
                    "stage": "error",
                    "message": f"{profile.get('label') or profile['device_id']}: {e}",
                    "progress": base_progress,
                }
                continue
            profile = live
            engine = UsbSyncEngine(local_db_path, profile["drive"], profile.get("filesystem", ""))
            engine.expected_stick = profile
            sync_mode = profile.get("sync_mode", "full")
            # Always sync both formats — Rekordbox auto-detect (library_one)
            # AND legacy XML (library_legacy) — regardless of saved profile.
            library_types = sorted(
                set((profile.get("library_types") or []) + ["library_one", "library_legacy"])
            )

            try:
                # "full" is the default every profile was saved with, nobody chose it: like
                # "Sync Now", only the ticked playlists are written.
                if sync_mode in ("full", "playlists_only"):
                    pl_ids = profile.get("sync_playlists") or []
                    for event in engine.sync_playlists(profile, pl_ids, library_types):
                        if event.get("code") == _NO_CHOICE:
                            reason = event["message"]
                            yield {
                                "stage": "skipped",
                                "message": f"{name}: {reason}",
                                "progress": base_progress,
                                "device": name,
                                "warnings": [reason[0].lower() + reason[1:]],
                            }
                            continue
                        scaled = base_progress + int(event.get("progress", 0) / total)
                        yield {**event, "progress": min(scaled, 99), "device": name}
                elif sync_mode == "metadata_only":
                    for event in engine.sync_metadata(profile):
                        scaled = base_progress + int(event.get("progress", 0) / total)
                        yield {**event, "progress": min(scaled, 99), "device": name}
            except Exception as e:
                logger.exception("Sync All: %s failed", name)
                yield {
                    "stage": "error",
                    "message": str(e) or type(e).__name__,
                    "progress": base_progress,
                    "device": name,
                }

        yield {
            "stage": "complete",
            "message": f"All {total} devices synced",
            "progress": 100,
            "devices": total,
        }

    @staticmethod
    def update_all(local_db_path: str) -> Generator[dict, None, None]:
        """Sync all connected USB devices according to their profiles.

        The last event is an error when any stick failed: an event of stage "error", an
        exception, or a stick for which nothing ran (unknown sync mode). `warnings` holds
        those of all sticks, each with its label. A stick without a playlist to sync is
        left out and named there; it is an error only when that goes for every stick.
        """
        runs: list[dict[str, Any]] = []
        warnings: list[str] = []
        for event in UsbActions._sync_each(local_db_path):
            stage, device = event.get("stage"), event.get("device")
            if stage == "device":
                started = {"device": device, "started": event.get("message")}
                runs.append({**started, "reason": "", "ran": False})
            elif "devices" in event:
                yield UsbActions._sync_all_result(event, runs, warnings)
                return
            elif runs and (device == runs[-1]["device"] if device else not runs[-1]["ran"]):
                runs[-1]["ran"] = True
                if stage == "error":
                    # The last one: a sync ends on an event that names all its errors.
                    runs[-1]["reason"] = UsbActions._failure(event)
                elif stage == "skipped":
                    runs[-1]["skipped"] = True
            elif stage == "error":  # refused before its sync started
                runs.append({"device": device, "reason": UsbActions._failure(event), "ran": True})
            for text in event.get("warnings") or []:
                line = f"{device or 'USB'}: {text}"
                if line not in warnings:  # a failed metadata sync ends on two errors with them
                    warnings.append(line)
            yield event

    @staticmethod
    def _failure(event: dict) -> str:
        label = f"{event['device']}: " if event.get("device") else ""
        return f"{label}{event.get('message')}"

    @staticmethod
    def _sync_all_result(event: dict, runs: list[dict[str, Any]], warnings: list[str]) -> dict:
        """`event` (all synced, or how many of them), or the error that names the sticks
        that failed and why. Also an error: no stick had a playlist to sync."""
        failed = [
            run["reason"] or f"{run['started']} nothing was synced"
            for run in runs
            if run["reason"] or not run["ran"]
        ]
        skipped = sum(1 for run in runs if run.get("skipped"))
        if not failed and skipped == len(runs):
            return {
                "stage": "error",
                "message": f"Nothing was synced — {'; '.join(warnings)}",
                "progress": -1,
                "devices": event["devices"],
                "errors": warnings,
                "warnings": [],  # they are the message
            }
        if not failed and skipped:
            text = f"{event['devices'] - skipped} of {event['devices']} devices synced"
            return {**event, "message": text, "warnings": warnings}
        if not failed:
            return {**event, "warnings": warnings}
        return {
            "stage": "error",
            "message": f"{len(failed)} of {event['devices']} devices failed: {'; '.join(failed)}",
            "progress": -1,
            "devices": event["devices"],
            "errors": failed,
            "warnings": warnings,
        }
