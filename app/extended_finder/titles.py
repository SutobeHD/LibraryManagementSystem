"""Reads a track title + artist field into the parts the finder compares.

``external_track_match.extract_title_stem`` groups generously: it cuts every tail
bracket and everything behind the first `` - ``, so ``Artist - Song`` becomes ``artist``.
For "is this the same recording, only longer" that is too coarse. This module sorts each
bracket and dash part into one of: version length (extended / radio / original), who made
the remix or edit, another performance or speed (live, sped up, instrumental ...), noise
(free download, premiere, catalogue number) or a real part of the title.

Pure functions, no I/O.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Literal

from app import external_track_match as etm

LengthKind = Literal["long", "original", "short"]

#: Letters NFD does not split into base letter + accent.
_LETTERS = str.maketrans(
    {"ß": "ss", "ẞ": "ss", "ø": "o", "Ø": "o", "æ": "ae", "Æ": "ae", "œ": "oe", "Œ": "oe"}
    | {"ł": "l", "Ł": "l", "đ": "d", "Đ": "d", "ı": "i", "ð": "d", "þ": "th", "&": " and "}  # noqa: RUF001
)
_SEPARATORS_RE = re.compile(r"[/\\|_.,;:+\-–—]+")  # noqa: RUF001 - real title separators
_TRANSCRIBED_UMLAUT_RE = re.compile(r"([aou])e")

_GROUP_RE = re.compile(r"[(\[{]([^()\[\]{}]*)[)\]}]")
_DASH_RE = re.compile(r"\s+[-–—|]\s+|\s+[–—]|[–—]\s+")  # noqa: RUF001
_PREMIERE_RE = re.compile(r"^\W*(?:[\w&.']+\s+){0,3}?premi[eè]re\s*[:|\-–—]*\s*", re.IGNORECASE)  # noqa: RUF001
_FEAT_TAIL_RE = re.compile(r"\s(?:feat\.?|ft\.?|featuring)\s.*$", re.IGNORECASE)
_FEAT_RE = re.compile(r"^(?:feat|ft|featuring|with|prod|produced)\b")
_NAME_SPLIT_RE = re.compile(
    r"\s*[,;/|&+]\s*|\s+(?:x|vs\.?|versus|feat\.?|ft\.?|featuring|and|und|b2b|pres\.?|presents)\s+",
    re.IGNORECASE,
)
#: Version words without brackets at the end of a title ("Song Extended Mix").
_PLAIN_TAIL_RE = re.compile(
    r"\s((?:extended|radio|club|original|long|short|full|12\"|live)\s+"
    r"(?:mix|edit|version|remix|cut)|sped\s*up|slowed(?:\s*(?:\+|and|&)?\s*reverb)?|nightcore)\s*$",
    re.IGNORECASE,
)

_ALTERED_RE = re.compile(
    r"\b(?:nightcore|daycore|sped ?up|speed ?up|slowed|reverb|pitched|8d|bass ?boosted"
    r"|chopped|\d{2,3} ?bpm|\d+ ?hours?|loop)\b"
)
_LIVE_RE = re.compile(
    r"^live$|^live (?:at|from|in|on|version|set|edit|mix|session|act|recording|\d)"
    r"|\blive (?:version|set|session|recording|edit|mix)$|\blive$|\bboiler room\b"
)
_PREVIEW_RE = re.compile(r"\b(?:preview|snippet|teaser|cut from|clip)\b")
#: A whole part that says nothing about the recording.
_NOISE_RE = re.compile(
    r"^(?:free|hq|hd|4k"
    r"|explicit|clean|unreleased|master(?:ed)?|(?:\d{4} )?remaster(?:ed)?(?: \d{4})?"
    r"|(?:\d{4} )?(?:digital )?remaster(?:ed)?(?: version)?|video|audio|lyrics?|\d{1,2}|\d{4})$"
)
#: Release noise outside brackets behind the title ("Song (Extended Mix) *FREE DL*").
#: "Out now" needs a gap or a sign in front, "Get Out Now" is a title.
_NOISE_TAIL_RE = re.compile(
    r"(?<=\w)(?:\W+free\W*(?:dl|d/l|downloads?)|(?:\s*[^\w\s]\W*|\s{2,})out\s+now"
    r"|\W+official\s+(?:music\s+|lyrics?\s+)?(?:video|audio|visuali[sz]er))\W*$",
    re.IGNORECASE,
)

_LONG_WORDS = frozenset({"extended", "ext", "xtended", "long", "full", "maxi", "12", "club"})
_SHORT_WORDS = frozenset({"radio", "short", "single", "clean", "intro", "video", "cut"})
_NEUTRAL_WORDS = frozenset({"original", "album", "main", "the", "by", "my", "a", "free", "dl"})
#: "mix / edit / version" only name a length when no person stands in front of them.
_PLAIN_KINDS = frozenset({"mix", "edit", "version", "cut", "length", "inch"})
_REMIX_KINDS = frozenset(
    {"remix", "rmx", "bootleg", "rework", "flip", "refix", "mashup", "remake", "cover", "reedit"}
    | {"redo", "interpretation", "reprise", "demo", "rebuild", "refit", "rerub"}
)
#: Remix words that may close a note in the artist field ("RYX Schranz Rework").
_REMIX_NOTE_KINDS = frozenset({"remix", "rmx", "bootleg", "rework", "refix"})
#: Another variant of the work, never "the same only longer".
_VARIANT_KINDS = {
    "instrumental": "instrumental",
    "acapella": "acapella",
    "acappella": "acapella",
    "dub": "dub",
    "vip": "vip",
    "mashup": "mashup",
    "acoustic": "acoustic",
    "cover": "cover",
    "demo": "demo",
}
_BARE_LENGTH = frozenset({"extended", "original", "radio", "club"})
#: One of these in only one of two titles = not the same recording, brackets or not.
VERSION_WORDS = _PLAIN_KINDS | _REMIX_KINDS | frozenset(_VARIANT_KINDS)
VERSION_WORDS |= {"live", "remixed", "sped", "slowed", "nightcore", "daycore", "reverb", "pitched"}
VERSION_WORDS |= {"snippet", "preview", "teaser"}

_YEAR_RE = re.compile(r"(?:19|20)\d{2}")
#: Release words that may share a part with a real note ("Kobalt Remix FREE DL"). What
#: follows "out now on" is a label, unless a version word is in it.
_NOISE_WORDS_RE = re.compile(
    r"\bout now (?:on|via|at)(?: (?!(?:" + "|".join(sorted(VERSION_WORDS)) + r")\b)\S+)+$"
    r"|\b(?:free ?(?:dl|d l|downloads?)|out now|official|premiere)\b"
)
#: With one of these a part is noise when it holds no version note.
_NOISE_PART_RE = re.compile(r"^out now\b|\b(?:free ?(?:dl|d l|downloads?)|official|premiere)\b")
#: Words of a dash part that name no song ("Nova - Extended Mix", "Nova - Live").
_NOTE_WORDS = VERSION_WORDS | _LONG_WORDS | _SHORT_WORDS | _NEUTRAL_WORDS | {"official", "audio"}
#: "NVR012", "Drumcode 123". A part, volume or version number is none: it names the song.
_CATALOGUE_RE = re.compile(
    r"^(?!(?:parts?|pt|vol|volume|chapter|chap|episode|ep|no|nr|number|act|scene|side|disc|disk|cd"
    r"|day|night|track|take|session|level|phase|stage|round|book|step|movement|season|opus|op|"
    + "|".join(sorted(VERSION_WORDS))
    + r") ?\d)[a-z]{2,}[a-z0-9]*? ?\d{2,4}[a-z]?$"
)
#: Words that say what an edit sounds like, not who made it.
STYLE_WORDS = frozenset(
    {"techno", "trance", "schranz", "hardtechno", "hard", "house", "rave", "hardgroove", "groove"}
    | {"hardstyle", "hardcore", "gabber", "acid", "tech", "dance", "psy", "dnb", "drum", "bass"}
    | {"melodic", "peak", "time", "afterhour", "festival", "dj", "hoodtrap", "bounce", "deep"}
)
_NOT_A_NAME = STYLE_WORDS | {"free", "free dl", "free download", "premiere", "hard techno", "va"}
_NOT_A_NAME |= {"various artists", "various", "unknown", "unknown artist", "1", "official"}


def fold(text: str) -> str:
    """Comparison spelling: no case, accents, umlaut transcription or punctuation."""
    spaced = _SEPARATORS_RE.sub(" ", text.translate(_LETTERS))
    plain = etm.normalize_title(spaced)
    return " ".join(_TRANSCRIBED_UMLAUT_RE.sub(r"\1", plain).split())


@dataclass(frozen=True)
class Reading:
    """One way to read the fields: these artists, this title."""

    names: frozenset[str]
    stem: str

    @property
    def bag(self) -> frozenset[str]:
        return frozenset(self.stem.split())


@dataclass(frozen=True)
class TitleParts:
    """What a title says about the recording."""

    readings: tuple[Reading, ...]
    #: Who made the remix / edit (folded words), empty for the original.
    remixer: frozenset[str] = frozenset()
    #: True for a remix / edit by someone, also without a name ("(Remix)").
    derived: bool = False
    length_kind: LengthKind | None = None
    #: live / altered / preview / instrumental / dub / vip ...
    variants: frozenset[str] = frozenset()

    @property
    def names(self) -> frozenset[str]:
        return frozenset().union(*(r.names for r in self.readings))

    @property
    def unnamed_edit(self) -> bool:
        """A remix / edit whose maker the title does not name ("(Trance Edit)")."""
        return self.derived and all(w in STYLE_WORDS or w.isdigit() for w in self.remixer)


@dataclass
class _Parts:
    remixer: set[str]
    variants: set[str]
    derived: bool = False
    length_kind: LengthKind | None = None


def split_names(text: str, parts: _Parts | None = None) -> frozenset[str]:
    """Artist field → folded names, without release noise ("FREE DL", "Premiere:").

    With ``parts``, version notes among the names are read into it instead.
    """
    names = set()
    for raw in _NAME_SPLIT_RE.split(_PREMIERE_RE.sub("", _GROUP_RE.sub(" ", text))):
        name = _without_noise(fold(raw))
        if parts is not None and _version_in_artist(name, parts):
            continue
        if name and name not in _NOT_A_NAME:
            names.add(name)
    return frozenset(names)


def _version_in_artist(name: str, parts: _Parts) -> bool:
    """Library tags carry version notes as an "artist" ("Funk Tribu, Extended Mix")."""
    words = name.split()
    if not words:
        return False
    has_length = any(w in _LONG_WORDS or w in _SHORT_WORDS or w == "original" for w in words)
    is_note = (len(words) > 1 and words[-1] in _REMIX_NOTE_KINDS) or (
        words[-1] in {"mix", "edit", "version"} and has_length
    )
    return (is_note or words == ["extended"]) and _take_version(words, parts)


def _without_noise(folded: str) -> str:
    return " ".join(_NOISE_WORDS_RE.sub(" ", folded).split())


def _take_version(words: list[str], parts: _Parts, *, anywhere: bool = False) -> bool:
    """Read ``words`` as a version note. False when they are not one.

    A version word counts at the start or end only, with ``anywhere`` also in between.
    """
    year = words[-1] if len(words) > 1 and _YEAR_RE.fullmatch(words[-1]) else None
    words = words[:-1] if year else words
    if words[:1] == ["re"] and words[1:2] == ["edit"]:
        words = ["reedit", *words[2:]]
    words = ["reedit" if w == "re" and "edit" in words else w for w in words]
    kinds = {w for w in words if w in _PLAIN_KINDS | _REMIX_KINDS or w in _VARIANT_KINDS}
    at_edge = (
        anywhere
        or bool(kinds & {words[0], words[-1]})
        or (len(words) > 1 and words[-1].isdigit() and words[-2] in kinds)
    )
    if not (kinds and at_edge) and not (len(words) == 1 and words[0] in _BARE_LENGTH):
        return False

    lengths = [w for w in words if w in _LONG_WORDS or w in _SHORT_WORDS]
    rest = [
        w
        for w in words
        if w not in kinds and w not in _LONG_WORDS | _SHORT_WORDS and w not in _NEUTRAL_WORDS
    ]
    for word in kinds:
        if word in _VARIANT_KINDS:
            parts.variants.add(_VARIANT_KINDS[word])
    if any(w in _LONG_WORDS for w in lengths):
        parts.length_kind = "long"
    elif lengths or (words == ["edit"]):
        parts.length_kind = "short"
    elif "original" in words and not rest:
        parts.length_kind = parts.length_kind or "original"
    if rest or kinds & _REMIX_KINDS:
        parts.derived = True
        # The year only tells two remixes apart, "Extended Mix 2024" is no remix.
        parts.remixer.update(rest, [year] if year else [])
    return True


def _is_live(folded: str, words: str, noisy: bool) -> bool:
    """A live note. Next to release noise "live" may stand anywhere ("Official Live Video")."""
    if _LIVE_RE.search(folded) or _LIVE_RE.search(words):
        return True
    return noisy and "live" in words.split()


def _take(text: str, parts: _Parts, *, dash: bool = False) -> bool:
    """Sort one bracket / dash part. False = it belongs to the title.

    With ``dash``, words next to release noise are kept: they can be the song name.
    """
    folded = fold(text)
    if not folded or _FEAT_RE.match(folded):
        return True
    words = _without_noise(folded)
    noisy = _NOISE_PART_RE.search(folded) is not None
    for variant, found in (
        ("altered", _ALTERED_RE.search(folded)),
        ("live", _is_live(folded, words, noisy)),
        ("preview", _PREVIEW_RE.search(folded)),
    ):
        if found:
            parts.variants.add(variant)
            return True
    if not words or _NOISE_RE.match(words):
        return True
    if _take_version(words.split(), parts, anywhere=noisy):
        return True
    return (noisy and not dash) or bool(_CATALOGUE_RE.match(words))


def _is_title(segments: list[str], artist: str) -> bool:
    """ "Nova - Song Live" or "Nova - Studio 54" by Nova: the last part names the song.

    False when it is nothing but a note ("Nova - Extended Mix", "Nova - feat. Mira").
    """
    if len(segments) != 2 or not split_names(segments[0]) & split_names(artist or ""):
        return False
    words = _without_noise(fold(segments[1])).split()
    return bool(set(words) - _NOTE_WORDS) and words[0] not in {"feat", "ft", "featuring"}


@lru_cache(maxsize=65536)
def parse(title: str, artist: str = "") -> TitleParts:
    """Read one title. ``artist`` is the artist tag, or the uploader for a SoundCloud hit."""
    parts = _Parts(remixer=set(), variants=set())
    text = _PREMIERE_RE.sub("", title or "") or (title or "")

    while True:
        group = _GROUP_RE.search(text)
        if group is None:
            break
        inner = group.group(1)
        kept = "" if _take(inner, parts) else inner.replace(" - ", " ")
        text = f"{text[: group.start()]} {kept} {text[group.end() :]}"

    segments = [s for s in _DASH_RE.split(text) if s and s.strip()]
    names_song = False
    while segments:
        # Before the part is sorted: "Nova - Song FREE DL" must not lose the song name.
        segments[-1] = _NOISE_TAIL_RE.sub("", segments[-1])
        names_song = _is_title(segments, artist)
        if len(segments) == 1 or names_song or not _take(segments[-1], parts, dash=True):
            break
        segments.pop()
    if segments:
        tail = _PLAIN_TAIL_RE.search(segments[-1])
        if tail and _take(tail.group(1), parts):
            segments[-1] = segments[-1][: tail.start()]
        if names_song:
            # Only reads the notes in it ("Nova - Song Live"), the name stays.
            _take(segments[-1], parts, dash=True)
        segments[-1] = _FEAT_TAIL_RE.sub("", segments[-1])

    names = split_names(artist or "", parts)
    whole = Reading(names, fold(" ".join(segments)) or fold(title or ""))
    readings: tuple[Reading, ...] = (whole,)
    if len(segments) > 1:
        left = split_names(segments[0])
        right = fold(" ".join(segments[1:]))
        if left and right:
            split = Reading(left | names if left & names else left, right)
            readings = (split,) if left & names or not names else (whole, split)
    return TitleParts(
        readings=readings,
        remixer=frozenset(parts.remixer),
        derived=parts.derived,
        length_kind=parts.length_kind,
        variants=frozenset(parts.variants),
    )


def artist_of(track: Mapping[str, Any]) -> str:
    """Artist tag of a library track; without one, the artist its file name gives.

    Only "Artist - Title" and "Title - Artist" count, where one side is the title tag.
    """
    artist = str(track.get("Artist") or "")
    title = str(track.get("Title") or "")
    if artist.strip() or not title.strip():
        return artist
    name = re.split(r"[\\/]", str(track.get("path") or ""))[-1].rpartition(".")[0]
    left, dash, right = name.partition(" - ")
    if not dash:
        return ""
    wanted = parse(title).readings[-1].stem
    for side, other in ((right, left), (left, right)):
        if parse(side).readings[-1].stem == wanted:
            return other.strip()
    return ""


def read(track: Mapping[str, Any]) -> TitleParts:
    """``parse`` for a library track."""
    return parse(str(track.get("Title") or ""), artist_of(track))


def names_agree(a: Iterable[str], b: Iterable[str]) -> bool:
    """One artist in common, also when a tag glues several names ("Nova Mira Kobalt")."""
    left, right = set(a), set(b)
    return bool(left & right) or any(
        " " in inner and f" {inner} " in f" {outer} "
        for x in left
        for y in right
        for inner, outer in ((x, y), (y, x))
    )


def name_words(names: Iterable[str]) -> frozenset[str]:
    """All single words of the given names."""
    return frozenset(word for name in names for word in name.split())
