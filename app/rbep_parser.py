"""
RBEP Parser — Parses Rekordbox Editor Project (.rbep) files.
These are XML files created by Rekordbox's Edit mode containing non-destructive
edits: volume envelopes, BPM maps, hot cues, memory cues, active censors,
and beat grid data.
"""

import logging
import os
import threading
import xml.etree.ElementTree as ET
from pathlib import Path

from platformdirs import user_data_dir

logger = logging.getLogger(__name__)

_APP_DIRNAME = "MusicLibraryManager"
_PROJECT_SUFFIX = ".rbep"
# Read-only: the code-tree folder the DAW saved to before (dev checkouts). Never written.
LEGACY_PRJ_DIR = Path(__file__).resolve().parent.parent / "archive" / "data" / "prj"

# Characters Windows refuses in a file name, the path separators among them.
_BAD_NAME_CHARS = frozenset('<>:"/\\|?*')
_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"} | {f"{dev}{n}" for dev in ("COM", "LPT") for n in range(1, 10)}
)
# Keeps <APPDATA path>/edit-projects/<name>.rbep.tmp under Windows' 260-char MAX_PATH.
_MAX_NAME_LEN = 150
# One save at a time: a first save's taken-check and its write, and the shared temp name.
_save_lock = threading.Lock()


def projects_dir() -> Path:
    """%APPDATA%/MusicLibraryManager/edit-projects: where the DAW saves and lists projects.

    Not the code tree: the installed sidecar is a PyInstaller onefile, its code tree a temp
    dir unpacked on every start and deleted on exit, so a project saved there was gone after
    the next restart. Without APPDATA: the platformdirs user-data dir.
    """
    app_data = os.environ.get("APPDATA")
    base = (
        Path(app_data) / _APP_DIRNAME
        if app_data
        else Path(user_data_dir(_APP_DIRNAME, appauthor=False))
    )
    return base / "edit-projects"


def _project_dirs(prj_dir: str | Path | None) -> list[Path]:
    """Folders projects are read from: the given one, else the project folder + the legacy one."""
    if prj_dir:
        return [Path(prj_dir)]
    return [projects_dir(), LEGACY_PRJ_DIR]


def project_path(name: str, directory: str | Path | None = None) -> Path:
    """``<directory>/<name>.rbep``; ValueError unless that file lies directly in ``directory``."""
    folder = Path(directory or projects_dir()).resolve()
    try:
        path = (folder / f"{name}{_PROJECT_SUFFIX}").resolve()
    except (OSError, ValueError) as e:  # e.g. an embedded NUL
        raise ValueError(f"Invalid project name: {name!r}") from e
    if not name or path.parent != folder:
        raise ValueError(f"Invalid project name: {name!r}")
    return path


def _check_new_name(name: str) -> None:
    """ValueError unless a save may create ``<name>.rbep``: one portable file name."""
    if (
        not name.strip()
        or len(name) > _MAX_NAME_LEN
        or any(c in _BAD_NAME_CHARS or ord(c) < 32 for c in name)
        or name.split(".")[0].strip().upper() in _RESERVED_NAMES
    ):
        raise ValueError(f"Invalid project name: {name!r}")


def find_project(name: str, prj_dir: str | Path | None = None) -> Path | None:
    """The .rbep file of a listed project: project folder first, then the legacy folder."""
    for directory in _project_dirs(prj_dir):
        try:
            path = project_path(name, directory)
        except ValueError:
            return None
        if path.is_file():
            return path
    return None


def save_project(name: str, content: str, overwrite: bool = False) -> Path:
    """Write ``<name>.rbep`` into the project folder, the text exactly as sent.

    ``overwrite=False`` (a project's first save) raises FileExistsError when a listed
    project has that name, one in the legacy folder included (the new file would hide
    it): a new edit never replaces another project. ValueError for a name a new file
    may not have.
    """
    path = project_path(name)
    with _save_lock:
        existing = find_project(name)
        if existing is None:
            _check_new_name(name)
        elif not overwrite:
            raise FileExistsError(str(existing))
        path.parent.mkdir(parents=True, exist_ok=True)
        # Temp file + replace: a failed write never leaves a project half written.
        # newline="": text mode on Windows turned every CRLF of a .rbep into CR CR LF.
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(content, encoding="utf-8", newline="")
        os.replace(tmp, path)
    logger.info("rbep: saved project %s (%d chars, overwrite=%s)", path, len(content), overwrite)
    return path


class RbepProject:
    """Represents a parsed .rbep project file."""

    def __init__(self, filepath: str):
        self.filepath = Path(filepath)
        self.name = self.filepath.stem
        self.tracks: list[dict] = []
        # Set before _parse so a ParseError (corrupt .rbep) leaves a usable
        # object: _parse's except branch never reaches the info block, and
        # to_dict() would otherwise AttributeError on self.app/self.version.
        self.app = ""
        self.version = "1"
        self._parse()

    def _parse(self):
        """Parse the .rbep XML file into structured data."""
        try:
            tree = ET.parse(str(self.filepath))
            root = tree.getroot()

            # Parse info
            info = root.find("info")
            self.app = info.findtext("app", "") if info is not None else ""
            self.version = info.findtext("version", "1") if info is not None else "1"

            # Parse tracks
            tracks_el = root.find("tracks")
            if tracks_el is not None:
                for track_el in tracks_el.findall("track"):
                    track = self._parse_track(track_el)
                    if track:
                        self.tracks.append(track)

        except ET.ParseError as e:
            logger.error(f"Failed to parse RBEP file {self.filepath}: {e}")
        except Exception as e:
            logger.error(f"Error reading RBEP file {self.filepath}: {e}")

    def _parse_track(self, track_el) -> dict | None:
        """Parse a single <track> element."""
        track_id = track_el.get("trackid", "")
        song_el = track_el.find("song")
        if song_el is None:
            return None

        track = {
            "trackId": track_id,
            "songId": song_el.get("id", ""),
            "uuid": song_el.get("uuid", ""),
            "title": song_el.findtext("title", ""),
            "artist": song_el.findtext("artist", ""),
            "album": song_el.findtext("album", ""),
            "filepath": "",
            "edit": None,
            "beatGrid": [],
        }

        # Parse filepath — in real Rekordbox .rbep files, <filepath> sits directly
        # under <song> (no intermediate <data> wrapper). Fall back to the legacy
        # nested layout for backwards compatibility with older fixture files.
        fp_el = song_el.find("filepath")
        if fp_el is None:
            data_el = song_el.find("data")
            if data_el is not None:
                fp_el = data_el.find("filepath")
        if fp_el is not None and fp_el.text:
            track["filepath"] = fp_el.text.strip()

        # Parse edit data — <edit> is a direct child of <track> in real .rbep files.
        # The legacy/test layout placed it under <song>; check both for compatibility.
        # Use explicit `is None` — an empty <edit/> element is falsy in ElementTree
        # (no children), so `a or b` would wrongly drop a present-but-empty edit.
        edit_el = track_el.find("edit")
        if edit_el is None:
            edit_el = song_el.find("edit")
        if edit_el is not None:
            track["edit"] = self._parse_edit(edit_el)

        # Parse position sections — under <edit><position><data><section .../> in real
        # .rbep files. These describe the edited timeline (start/end in beats vs.
        # songstart/songend in source-song beats). Collect ALL sections, not just one.
        position_sections: list[dict] = []
        if edit_el is not None:
            pos_el = edit_el.find("position")
            if pos_el is not None:
                data_el = pos_el.find("data")
                if data_el is not None:
                    for sec in data_el.findall("section"):
                        try:
                            position_sections.append(
                                {
                                    "start": float(sec.get("start", 0) or 0),
                                    "end": float(sec.get("end", 0) or 0),
                                    "songStart": float(sec.get("songstart", 0) or 0),
                                    "songEnd": float(sec.get("songend", 0) or 0),
                                }
                            )
                        except (TypeError, ValueError) as exc:
                            logger.warning(
                                "rbep: bad position section attrs %r: %s",
                                sec.attrib,
                                exc,
                            )
        # Legacy fallback: <position> directly under <song> with a single <section>
        if not position_sections:
            legacy_pos = song_el.find("position")
            if legacy_pos is not None:
                # `a or b` is unsafe: a childless <section> is falsy in ElementTree
                # and would be discarded for the data/section fallback (None).
                section = legacy_pos.find("section")
                if section is None:
                    section = legacy_pos.find("data/section")
                if section is not None:
                    try:
                        position_sections.append(
                            {
                                "start": float(section.get("start", 0) or 0),
                                "end": float(section.get("end", 0) or 0),
                                "songStart": float(section.get("songstart", 0) or 0),
                                "songEnd": float(section.get("songend", 0) or 0),
                            }
                        )
                    except (TypeError, ValueError) as exc:
                        logger.warning("rbep: bad legacy position section: %s", exc)
        track["positions"] = position_sections
        # Convenience: total edited timeline end (in beats — convert to seconds via songgrid BPM)
        if position_sections:
            track["editEndBeats"] = max(s["end"] for s in position_sections)

        # Parse beat grid
        songgrid_el = track_el.find("songgrid")
        if songgrid_el is not None:
            track["beatGrid"] = self._parse_songgrid(songgrid_el)
            track["bpm"] = float(songgrid_el.get("bpm", 0))
            track["gridLength"] = int(songgrid_el.get("length", 0))

        return track

    def _parse_edit(self, edit_el) -> dict:
        """Parse <edit> element containing volume, BPM, hotcue, memorycue, activecensor data."""
        edit: dict[str, list] = {
            "volume": [],
            "bpm": [],
            "hotcues": [],
            "memoryCues": [],
            "activeCensors": [],
        }

        # Volume envelope
        vol_el = edit_el.find("volume")
        if vol_el is not None:
            data_el = vol_el.find("data")
            if data_el is not None:
                for sec in data_el.findall("section"):
                    edit["volume"].append(
                        {
                            "start": float(sec.get("start", 0)),
                            "end": float(sec.get("end", 0)),
                            "vol": float(sec.get("vol", 1.0)),
                        }
                    )

        # BPM map
        bpm_el = edit_el.find("bpm")
        if bpm_el is not None:
            data_el = bpm_el.find("data")
            if data_el is not None:
                for sec in data_el.findall("section"):
                    edit["bpm"].append(
                        {
                            "start": float(sec.get("start", 0)),
                            "end": float(sec.get("end", 0)),
                            "bpm": float(sec.get("bpm", 0)),
                        }
                    )

        # Hot cues
        hc_el = edit_el.find("prepared/hotcue")
        if hc_el is not None:
            data_el = hc_el.find("data")
            if data_el is not None:
                for cue in data_el.findall("cue"):
                    edit["hotcues"].append(
                        {
                            "index": int(cue.get("index", 0)),
                            "name": cue.get("name", ""),
                            "position": float(cue.get("position", 0)),
                            "color": cue.get("color", ""),
                        }
                    )

        # Memory cues
        mc_el = edit_el.find("prepared/memorycue")
        if mc_el is not None:
            data_el = mc_el.find("data")
            if data_el is not None:
                for cue in data_el.findall("cue"):
                    edit["memoryCues"].append(
                        {
                            "index": int(cue.get("index", 0)),
                            "name": cue.get("name", ""),
                            "position": float(cue.get("position", 0)),
                        }
                    )

        # Active censors
        ac_el = edit_el.find("prepared/activecensor")
        if ac_el is not None:
            data_el = ac_el.find("data")
            if data_el is not None:
                for sec in data_el.findall("section"):
                    edit["activeCensors"].append(
                        {
                            "start": float(sec.get("start", 0)),
                            "end": float(sec.get("end", 0)),
                        }
                    )

        return edit

    def _parse_songgrid(self, songgrid_el) -> list[dict]:
        """Parse <songgrid> element containing beat positions."""
        beats = []
        orggrid = songgrid_el.find("orggrid")
        if orggrid is not None:
            data_el = orggrid.find("data")
            if data_el is not None:
                for beat in data_el.findall("beat"):
                    beats.append(
                        {
                            "index": int(beat.get("index", 0)),
                            "bpm": float(beat.get("bpm", 0)),
                            "position": float(beat.get("position", 0)),
                        }
                    )
        return beats

    def to_dict(self) -> dict:
        """Convert the project to a JSON-serializable dict."""
        return {
            "name": self.name,
            "filepath": str(self.filepath),
            "app": self.app,
            "version": self.version,
            "tracks": self.tracks,
        }


def list_projects(prj_dir: str | None = None) -> list[dict]:
    """All .rbep projects; a name in the project folder hides the same name in the legacy one."""
    projects: list[dict] = []
    seen: set[str] = set()
    for directory in _project_dirs(prj_dir):
        if not directory.is_dir():
            continue
        names: set[str] = set()
        for f in sorted(directory.glob(f"*{_PROJECT_SUFFIX}")):
            if f.stem.casefold() in seen:
                continue
            try:
                stat = f.stat()
            except OSError as e:
                logger.warning("rbep: cannot stat %s: %s", f, e)
                continue
            names.add(f.stem.casefold())
            projects.append(
                {
                    "name": f.stem,
                    "filename": f.name,
                    "size": stat.st_size,
                    "modified": stat.st_mtime,
                }
            )
        seen |= names
    return projects


def parse_project(name: str, prj_dir: str | None = None) -> dict | None:
    """Parse a listed .rbep project by name (with or without the .rbep extension)."""
    if name.lower().endswith(_PROJECT_SUFFIX):
        name = name[: -len(_PROJECT_SUFFIX)]
    filepath = find_project(name, prj_dir)
    if filepath is None:
        return None
    return RbepProject(str(filepath)).to_dict()
