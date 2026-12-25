"""Byte-exact index of a Rekordbox library XML, read in one streaming pass.

``read_index`` records where every track, playlist node and playlist entry starts and
ends in the file. The writer splices its edits into those bytes, so everything it does
not touch stays as Rekordbox wrote it: wrapped tags, line ends, and the attributes this
app does not know. No tree is built: a whole-library export (265 MB, one ``TEMPO`` per
beat) is indexed in about 6 s and a few MB of memory, where ``ET.parse`` needed 36 s.

``open_source`` adds the repair of files expat rejects for characters XML does not allow
(control characters from broken tags, raw ``&``, bytes that are no UTF-8): the repaired
text goes to a work file, the original is never written.

Offsets are UTF-8 byte offsets. ``raw_end`` is what expat reports at the end of an
element: the offset of ``</NAME``, or the byte after ``/>``. ``element_end`` resolves it.
"""

from __future__ import annotations

import codecs
import hashlib
import re
import xml.parsers.expat as expat
from collections.abc import Callable
from dataclasses import dataclass, field
from math import isfinite
from pathlib import Path
from typing import Any, Protocol

CHUNK_BYTES = 1 << 20
#: expat counts bytes in a C ``long``: 32 bit on Windows.
MAX_XML_BYTES = 2**31 - 1

ProgressFn = Callable[[int, int], None]


class XmlSourceError(ValueError):
    """The file cannot be cleaned; the message is for the user. Nothing was written."""


class Cancelled(Exception):
    """The user stopped the job."""


class Malformed(XmlSourceError):
    """Not well-formed. ``repairable`` = a character problem ``repair`` may fix."""

    def __init__(self, message: str, *, repairable: bool) -> None:
        super().__init__(message)
        self.repairable = repairable


class Buffer(Protocol):
    """What the byte helpers need from ``bytes`` / ``mmap``."""

    def find(self, sub: bytes, start: int = ...) -> int: ...

    def __getitem__(self, key: Any) -> Any: ...


@dataclass(slots=True)
class Cue:
    """One ``POSITION_MARK`` whose numbers are readable."""

    start: int
    raw_end: int
    type: str
    num: str
    pos: float


@dataclass(slots=True)
class Track:
    """One ``COLLECTION/TRACK``. ``attrs`` keeps the file's order."""

    index: int
    start: int
    raw_end: int
    attrs: dict[str, str]
    tempos: int = 0
    tempo_start: int = -1
    cues: list[Cue] = field(default_factory=list)
    #: (start, raw_end, what) of children with a number no reader can parse.
    bad_children: list[tuple[int, int, str]] = field(default_factory=list)


@dataclass(slots=True)
class Entry:
    """One playlist entry (``NODE/TRACK``)."""

    key: str
    start: int
    raw_end: int = -1


@dataclass(slots=True)
class Node:
    """One ``PLAYLISTS//NODE``: folder (Type 0), playlist (1) or smart playlist (4)."""

    index: int
    parent: int
    start: int
    raw_end: int
    attrs: dict[str, str]
    children: list[int] = field(default_factory=list)
    entries: list[Entry] = field(default_factory=list)

    @property
    def is_folder(self) -> bool:
        return self.attrs.get("Type") == "0"

    @property
    def keyed_by_location(self) -> bool:
        """``KeyType="1"``: entries name the file instead of the TrackID."""
        return self.attrs.get("KeyType") == "1"


@dataclass(slots=True)
class Collection:
    start: int
    entries: str | None
    tracks: int = 0


@dataclass(slots=True)
class XmlIndex:
    path: Path
    size: int
    sha256: str
    product: str
    collections: list[Collection]
    tracks: list[Track]
    nodes: list[Node]


@dataclass(frozen=True, slots=True)
class Repairs:
    """Characters changed to make the file readable at all."""

    control_chars: int = 0
    ampersands: int = 0
    bad_bytes: int = 0
    encoding: str | None = None

    @property
    def total(self) -> int:
        return self.control_chars + self.ampersands + self.bad_bytes


@dataclass(frozen=True, slots=True)
class Source:
    """``original`` = the user's file, ``index.path`` = the file the offsets belong to."""

    original: Path
    original_sha256: str
    index: XmlIndex
    repairs: Repairs


# ── bytes ─────────────────────────────────────────────────────────────────────

_START_TAG = re.compile(rb"<[^\s/>]+(?:[^>\"']|\"[^\"]*\"|'[^']*')*>")


def tag_end(buf: Buffer, start: int) -> int:
    """Offset after the ``>`` of the start tag at ``start`` (``>`` inside quotes is text)."""
    m = _START_TAG.match(buf, start)  # type: ignore[call-overload]
    if m is None:
        raise XmlSourceError(f"No tag at byte {start}.")
    return int(m.end())


def is_self_closing(buf: Buffer, end: int) -> bool:
    return bytes(buf[end - 2 : end]) == b"/>"


def element_end(buf: Buffer, start: int, raw_end: int) -> int:
    """Offset after the whole element at ``start``."""
    end = tag_end(buf, start)
    if is_self_closing(buf, end):
        return end
    return buf.find(b">", raw_end) + 1


# ── index ─────────────────────────────────────────────────────────────────────

_TRUNCATED = frozenset(
    expat.errors.codes[e]
    for e in (expat.errors.XML_ERROR_NO_ELEMENTS, expat.errors.XML_ERROR_UNCLOSED_TOKEN)
)
_TRAILING = expat.errors.codes[expat.errors.XML_ERROR_JUNK_AFTER_DOC_ELEMENT]
_REPAIRABLE = frozenset(
    expat.errors.codes[e]
    for e in (
        expat.errors.XML_ERROR_INVALID_TOKEN,
        expat.errors.XML_ERROR_BAD_CHAR_REF,
        expat.errors.XML_ERROR_UNDEFINED_ENTITY,
        expat.errors.XML_ERROR_PARTIAL_CHAR,
        expat.errors.XML_ERROR_INCORRECT_ENCODING,
    )
)


def _explain(e: expat.ExpatError) -> Malformed:
    if e.code in _TRUNCATED:
        return Malformed(
            f"The file stops in the middle (line {e.lineno}), part of it is missing. "
            "Export it again.",
            repairable=False,
        )
    if e.code == _TRAILING:
        return Malformed(
            f"More text follows after the end of the library (line {e.lineno}). "
            "Two exports in one file cannot be read.",
            repairable=False,
        )
    return Malformed(
        f"Not a readable XML file: {expat.errors.messages.get(e.code, 'error')} "
        f"at line {e.lineno}, column {e.offset + 1}.",
        repairable=e.code in _REPAIRABLE,
    )


def _finite(value: str) -> float:
    number = float(value)
    if not isfinite(number):
        raise ValueError(value)
    return number


def _tempo_problem(attrs: list[str]) -> str | None:
    """Name of the first ``TEMPO`` number that cannot be read, else None."""
    values = dict(zip(attrs[::2], attrs[1::2], strict=True))
    for name, cast in (("Inizio", _finite), ("Bpm", _finite), ("Battito", int)):
        if name in values:
            try:
                cast(values[name])
            except ValueError:
                return f'{name}="{values[name]}"'
    return None


def _mark_problem(values: dict[str, str]) -> str | None:
    """Name of the first ``POSITION_MARK`` number that cannot be read, else None."""
    checks: tuple[tuple[str, Callable[[str], Any]], ...] = (
        ("Start", _finite),
        ("End", _finite),
        ("Num", int),
        ("Red", int),
        ("Green", int),
        ("Blue", int),
    )
    for name, cast in checks:
        raw = values.get(name)
        if raw is None or (not raw and name not in ("Start", "Num")):
            continue
        try:
            cast(raw)
        except ValueError:
            return f'{name}="{raw}"'
    return None


class _Indexer:
    """expat handlers. ``TEMPO`` comes first everywhere: 4 million of them in one file."""

    def __init__(self, parser: Any) -> None:
        self.parser = parser
        self.stack: list[str] = []
        self.product = ""
        self.collections: list[Collection] = []
        self.tracks: list[Track] = []
        self.nodes: list[Node] = []
        self._track: Track | None = None
        self._open_nodes: list[Node] = []
        self._bad: tuple[int, str] | None = None
        self._cue: Cue | None = None

    def start(self, name: str, attrs: list[str]) -> None:
        track = self._track
        if name == "TEMPO":
            if track is None:
                return
            track.tempos += 1
            try:
                # Rekordbox ends on Battito, this app's own library file on Metro.
                if attrs[0] == "Inizio" and attrs[2] == "Bpm" and len(attrs) == 8:
                    int(attrs[5] if attrs[4] == "Battito" else attrs[7])
                    if isfinite(float(attrs[1])) and isfinite(float(attrs[3])):
                        if track.tempo_start < 0:
                            track.tempo_start = self.parser.CurrentByteIndex
                        return
            except (ValueError, IndexError):
                pass
            at = self.parser.CurrentByteIndex
            if track.tempo_start < 0:
                track.tempo_start = at
            problem = _tempo_problem(attrs)
            if problem:
                self._bad = (at, f"beat grid {problem}")
            return
        if name == "POSITION_MARK":
            if track is None:
                return
            values = dict(zip(attrs[::2], attrs[1::2], strict=True))
            at = self.parser.CurrentByteIndex
            problem = _mark_problem(values)
            if problem:
                self._bad = (at, f"cue point {problem}")
                return
            self._cue = Cue(
                start=at,
                raw_end=-1,
                type=values.get("Type", "0"),
                num=values.get("Num", "-1"),
                pos=float(values.get("Start") or 0),
            )
            return

        stack = self.stack
        parent = stack[-1] if stack else ""
        stack.append(name)
        depth = len(stack)
        if name == "TRACK":
            if parent == "COLLECTION" and depth == 3:
                self._track = Track(
                    index=len(self.tracks),
                    start=self.parser.CurrentByteIndex,
                    raw_end=-1,
                    attrs=dict(zip(attrs[::2], attrs[1::2], strict=True)),
                )
                self.tracks.append(self._track)
                self.collections[-1].tracks += 1
            elif parent == "NODE" and self._open_nodes:
                values = dict(zip(attrs[::2], attrs[1::2], strict=True))
                self._open_nodes[-1].entries.append(
                    Entry(key=values.get("Key", ""), start=self.parser.CurrentByteIndex)
                )
        elif name == "NODE" and parent in ("PLAYLISTS", "NODE"):
            above = self._open_nodes[-1].index if parent == "NODE" and self._open_nodes else -1
            node = Node(
                index=len(self.nodes),
                parent=above,
                start=self.parser.CurrentByteIndex,
                raw_end=-1,
                attrs=dict(zip(attrs[::2], attrs[1::2], strict=True)),
            )
            self.nodes.append(node)
            self._open_nodes.append(node)
            if above >= 0:
                self.nodes[above].children.append(node.index)
        elif name == "COLLECTION" and depth == 2:
            values = dict(zip(attrs[::2], attrs[1::2], strict=True))
            self.collections.append(
                Collection(start=self.parser.CurrentByteIndex, entries=values.get("Entries"))
            )
        elif name == "PRODUCT" and depth == 2:
            values = dict(zip(attrs[::2], attrs[1::2], strict=True))
            self.product = f"{values.get('Name', '')} {values.get('Version', '')}".strip()
        elif depth == 1 and name != "DJ_PLAYLISTS":
            raise XmlSourceError(
                f"Not a Rekordbox library XML: it starts with <{name[:40]}>, not <DJ_PLAYLISTS>."
            )

    def end(self, name: str) -> None:
        if name == "TEMPO" or name == "POSITION_MARK":
            track = self._track
            if track is None:
                return
            if self._bad is not None:
                at, what = self._bad
                track.bad_children.append((at, self.parser.CurrentByteIndex, what))
                self._bad = None
            elif name == "POSITION_MARK" and self._cue is not None:
                self._cue.raw_end = self.parser.CurrentByteIndex
                track.cues.append(self._cue)
                self._cue = None
            return
        stack = self.stack
        stack.pop()
        if name == "TRACK" and stack:
            if stack[-1] == "COLLECTION" and self._track is not None:
                self._track.raw_end = self.parser.CurrentByteIndex
                self._track = None
            elif stack[-1] == "NODE" and self._open_nodes:
                self._open_nodes[-1].entries[-1].raw_end = self.parser.CurrentByteIndex
        elif name == "NODE" and self._open_nodes:
            self._open_nodes.pop().raw_end = self.parser.CurrentByteIndex

    def doctype(self, *_args: Any) -> None:
        raise XmlSourceError("The file has a DOCTYPE. Rekordbox never writes one; not read.")


def read_index(
    path: Path,
    progress: ProgressFn = lambda _done, _total: None,
    cancelled: Callable[[], bool] = lambda: False,
) -> XmlIndex:
    """Index ``path`` (UTF-8). Raises ``XmlSourceError`` when it is no complete library XML."""
    try:
        size = path.stat().st_size
    except OSError as e:
        raise XmlSourceError(f"The file cannot be opened: {e.strerror or e}.") from e
    if size == 0:
        raise XmlSourceError("The file is empty.")
    if size > MAX_XML_BYTES:
        raise XmlSourceError("The file is larger than 2 GB, more than the cleaner can read.")

    parser = expat.ParserCreate()
    parser.ordered_attributes = True
    indexer = _Indexer(parser)
    parser.StartElementHandler = indexer.start
    parser.EndElementHandler = indexer.end
    parser.StartDoctypeDeclHandler = indexer.doctype
    digest = hashlib.sha256()
    done = 0
    try:
        with open(path, "rb") as f:
            while chunk := f.read(CHUNK_BYTES):
                if cancelled():
                    raise Cancelled
                digest.update(chunk)
                parser.Parse(chunk, False)
                done += len(chunk)
                progress(done, size)
            parser.Parse(b"", True)
    except expat.ExpatError as e:
        raise _explain(e) from e
    except OSError as e:
        raise XmlSourceError(f"The file cannot be read: {e.strerror or e}.") from e
    if not indexer.collections:
        raise XmlSourceError("Not a Rekordbox library XML: it has no COLLECTION.")
    return XmlIndex(
        path=path,
        size=done,
        sha256=digest.hexdigest(),
        product=indexer.product,
        collections=indexer.collections,
        tracks=indexer.tracks,
        nodes=indexer.nodes,
    )


# ── repair ────────────────────────────────────────────────────────────────────

_DECLARED = re.compile(
    rb"""(?:\xef\xbb\xbf)?<\?xml[^>]*?\bencoding\s*=\s*["']([A-Za-z0-9._-]+)["']"""
)
_DECLARATION = re.compile(r"\A\ufeff?<\?xml[^>]*\?>")
_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_CHAR_REF = re.compile(r"&#(?:x([0-9A-Fa-f]{1,8})|([0-9]{1,10}));")
_RAW_AMP = re.compile(r"&(?!(?:amp|lt|gt|quot|apos|#[0-9]{1,10}|#x[0-9A-Fa-f]{1,8});)")
_ESCAPED_BYTE = re.compile(r"[\udc80-\udcff]")
#: Longest reference the patterns above look for; a chunk never ends inside one.
_REF_MAX = 14


def _encoding_of(head: bytes) -> tuple[str, bool]:
    """Codec of the file's bytes + whether its XML declaration says something else than UTF-8."""
    if head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16", True
    if head[:2] == b"<\x00":
        return "utf-16-le", True
    if head[:2] == b"\x00<":
        return "utf-16-be", True
    m = _DECLARED.match(head)
    if m is None:
        return "utf-8", False
    name = m.group(1).decode("ascii")
    try:
        canonical = codecs.lookup(name).name
    except LookupError as e:
        raise XmlSourceError(f"Unknown text encoding in the file: {name}.") from e
    if canonical in ("utf-8", "ascii"):
        return "utf-8", False
    # A declared UTF-16 that got this far is 8-bit text with a wrong label.
    return ("utf-8" if "16" in canonical else canonical), True


def _legal(code: int) -> bool:
    """XML 1.0 ``Char``."""
    return (
        code in (0x9, 0xA, 0xD)
        or 0x20 <= code <= 0xD7FF
        or 0xE000 <= code <= 0xFFFD
        or 0x10000 <= code <= 0x10FFFF
    )


def repair(
    src: Path,
    dst: Path,
    progress: ProgressFn = lambda _done, _total: None,
    cancelled: Callable[[], bool] = lambda: False,
) -> Repairs:
    """Write ``src`` as clean UTF-8 text to ``dst``, dropping what XML cannot carry."""
    size = src.stat().st_size
    with open(src, "rb") as f:
        encoding, relabel = _encoding_of(f.read(1024))
    errors = "surrogateescape" if encoding == "utf-8" else "replace"
    decoder = codecs.getincrementaldecoder(encoding)(errors=errors)
    control = amps = bad = 0

    def _byte(m: re.Match[str]) -> str:
        nonlocal bad
        bad += 1
        # Old tools wrote Windows text into a file they called UTF-8.
        return bytes([ord(m.group()) - 0xDC00]).decode("cp1252", errors="replace")

    def _ref(m: re.Match[str]) -> str:
        nonlocal control
        if _legal(int(m.group(1), 16) if m.group(1) else int(m.group(2))):
            return m.group()
        control += 1
        return ""

    first = True
    done = 0
    tail = ""
    with open(src, "rb") as f, open(dst, "wb") as out:
        while True:
            if cancelled():
                raise Cancelled
            chunk = f.read(CHUNK_BYTES)
            text = tail + decoder.decode(chunk, final=not chunk)
            tail = ""
            if chunk:
                cut = text.rfind("&", max(0, len(text) - _REF_MAX))
                if cut >= 0:
                    text, tail = text[:cut], text[cut:]
            if first and text:
                if relabel:
                    text = _DECLARATION.sub('<?xml version="1.0" encoding="UTF-8"?>', text, count=1)
                first = False
            text = _ESCAPED_BYTE.sub(_byte, text)
            text, n = _ILLEGAL.subn("", text)
            control += n
            text = _CHAR_REF.sub(_ref, text)
            text, n = _RAW_AMP.subn("&amp;", text)
            amps += n
            out.write(text.encode("utf-8"))
            done += len(chunk)
            progress(done, size)
            if not chunk:
                break
    return Repairs(control, amps, bad, None if encoding == "utf-8" else encoding)


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def open_source(
    original: Path,
    work_file: Path,
    progress: ProgressFn = lambda _done, _total: None,
    cancelled: Callable[[], bool] = lambda: False,
) -> Source:
    """Index ``original``; a file XML rejects for its characters is repaired into ``work_file``.

    ``work_file`` is written only when a repair is needed. Raises ``XmlSourceError`` for
    anything that is not a complete Rekordbox library XML.
    """
    try:
        with open(original, "rb") as f:
            _codec, relabel = _encoding_of(f.read(1024))
    except OSError as e:
        raise XmlSourceError(f"The file cannot be opened: {e.strerror or e}.") from e
    if not relabel:
        try:
            index = read_index(original, progress, cancelled)
            return Source(original, index.sha256, index, Repairs())
        except Malformed as e:
            if not e.repairable:
                raise
    repairs = repair(original, work_file, progress, cancelled)
    # An error left after the repair names the right line: the repair keeps every line end.
    index = read_index(work_file, progress, cancelled)
    return Source(original, file_sha256(original), index, repairs)
