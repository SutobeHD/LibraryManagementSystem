"""Is this file the same recording as that track? By name; the length is checked apart.

``app/external_track_match.py`` scores names for finding a track online, where a near
miss is still a hit. Here a near miss would put the radio edit in the place of the
extended mix, so its parts (normalising, version tag, fuzzy score) are used with stricter
rules: the version must be the same one, numbers and words like "live" or "part" must
agree, and a title or artist that is only similar is reported as a doubt.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from difflib import SequenceMatcher

from app.external_track_match import (
    FUZZY_MATCH_THRESHOLD,
    fuzzy_match_with_score,
    normalize_title,
    parse_version_tag,
)

#: Title and artist ratio from which a name counts as similar (typo, other spelling).
SIMILAR_TITLE = 0.9
SIMILAR_ARTIST = 0.85

DOUBT_TITLE = "similar_title"
DOUBT_ARTIST = "similar_artist"
DOUBT_NO_ARTIST = "no_artist"

_DASH = r"[-–—]"  # noqa: RUF001 - en/em dashes are real separators
_DASH_RE = re.compile(rf"\s{_DASH}\s")
_GROUP_RE = re.compile(r"\(([^()\[\]]*)\)|\[([^()\[\]]*)\]")
_FEAT_TAIL_RE = re.compile(r"\s(?P<credit>(?:feat|ft|featuring)\b\.?\s.*)$", re.IGNORECASE)
_CREDIT_RE = re.compile(r"^(?:feat|ft|featuring|with|w|prod|produced)\b", re.IGNORECASE)
_YEAR_RE = re.compile(r"^(?:19|20)\d{2}$")
#: "Title Extended Mix" without brackets, as in many file names.
_BARE_VERSION_RE = re.compile(
    r"\s(?P<v>(?:original|extended|radio|club|dub|instrumental)\s+(?:mix|edit|version))\s*$",
    re.IGNORECASE,
)
_ARTIST_SPLIT_RE = re.compile(
    r"[,;/&+]|\s(?:feat|ft|featuring|vs|x|and|und|with|pres|presents)\b\.?(?=\s)", re.IGNORECASE
)
_PURE = frozenset({"original", "extended", "radio", "club", "dub", "instrumental", "vip"})
#: Groups that say nothing about the recording.
_NOISE = frozenset(
    {
        "original",
        "original mix",
        "original version",
        "free",
        "free download",
        "free dl",
        "download",
        "out now",
        "premiere",
        "hq",
        "hd",
        "lossless",
        "official",
        "official audio",
        "official video",
        "official music video",
        "master",
        "final",
        "final master",
    }
)
#: Words that make another recording of the same title.
_MARKERS = frozenset(
    [
        "mix",
        "remix",
        "rmx",
        "edit",
        "reedit",
        "version",
        "dub",
        "vip",
        "bootleg",
        "rework",
        "refix",
        "flip",
        "mashup",
        "live",
        "acoustic",
        "acapella",
        "acappella",
        "instrumental",
        "instrumentals",
        "vocal",
        "vocals",
        "extended",
        "radio",
        "club",
        "remaster",
        "remastered",
        "part",
        "pt",
        "vol",
        "volume",
        "chapter",
        "reprise",
        "intro",
        "outro",
        "interlude",
        "demo",
        "cover",
        "karaoke",
        "unplugged",
        "session",
        "tool",
        "beatless",
        "ambient",
        "stripped",
        "slowed",
        "reverb",
        "nightcore",
        "clean",
        "dirty",
        "explicit",
        "short",
        "long",
        "alternate",
        "continuous",
        "mixed",
        "cut",
        "take",
    ]
)


@dataclass(frozen=True)
class Name:
    """Artist + title of one recording, taken apart for comparing."""

    title: str
    artist: str
    words: tuple[str, ...]
    numbers: tuple[str, ...]
    markers: frozenset[str]
    versions: frozenset[tuple[str, ...]]
    artists: frozenset[str]

    @property
    def blocking_key(self) -> tuple[object, ...]:
        """Two names differing here are never the same recording."""
        return (self.numbers, self.markers, self.versions)


@dataclass(frozen=True)
class Match:
    score: float
    doubts: tuple[str, ...]


def _clean(text: str) -> str:
    return " ".join(normalize_title(text.replace("_", " ")).split())


def _version(group: str, square: bool) -> tuple[str, ...] | None:
    """Comparable form of one bracket group / dash part; None when it says nothing."""
    text = _clean(group)
    if not text or text in _NOISE or _YEAR_RE.match(text):
        return None
    tag = parse_version_tag(f"x ({' '.join(group.split())})")
    if tag is None:
        # "[Drumcode]", "[DC123]": the label, not the recording.
        if square and not _MARKERS.intersection(text.split()):
            return None
        return ("text", text)
    remixer = _clean(tag.remixer or "")
    extra = sorted({m.lower() for m in tag.modifiers} - {"mix", "remix", tag.label})
    if remixer in _PURE:  # "(Radio Edit)" parses as an edit by "Radio"
        if tag.label == "edit":
            return None if remixer == "original" else (remixer,)
        extra, remixer = sorted({*extra, remixer}), ""
    return (tag.label, *([f"by {remixer}"] if remixer else []), *extra)


def _split_artist(title: str) -> tuple[str, str]:
    """("Artist", "Title") of "Artist - Title"; ("", title) when the tail is a version."""
    parts = _DASH_RE.split(title, maxsplit=1)
    if len(parts) == 2 and all(p.strip() for p in parts):
        tail = _clean(parts[1])
        if tail not in _NOISE and parse_version_tag(f"x ({parts[1].strip()})") is None:
            return parts[0].strip(), parts[1].strip()
    return "", title


def _artists(text: str) -> frozenset[str]:
    names = (_clean(n).removeprefix("the ") for n in _ARTIST_SPLIT_RE.split(f" {text} "))
    return frozenset(n for n in names if n and n not in {"unknown artist", "various artists"})


def parse(title: str, artist: str) -> Name:
    title = " ".join(title.replace("_", " ").split())
    artist = " ".join(artist.replace("_", " ").split())
    if artist.rstrip(".").isdigit():  # "01 - Artist - Title.wav" without tags
        artist = ""
    if not artist:
        artist, title = _split_artist(title)
    else:
        head = _DASH_RE.split(title, maxsplit=1)
        if len(head) == 2 and _clean(head[0]) == _clean(artist):
            title = head[1].strip()

    versions: set[tuple[str, ...]] = set()
    credited: list[str] = []

    def cut_version(text: str) -> str:
        """``text`` without a version in plain words at its end, which is noted."""
        bare = _BARE_VERSION_RE.search(text)
        if bare is None:
            return text
        add(bare.group("v"), False)
        return text[: bare.start()]

    def add(group: str, square: bool) -> None:
        if _CREDIT_RE.match(_clean(group)):
            # Who takes part says nothing, but "feat. Bo Instrumental" names a version too.
            credited.extend(_clean(cut_version(group)).split())
            return
        v = _version(group, square)
        if v is not None:
            versions.add(v)

    prev, text = None, title
    while prev != text:  # innermost brackets first
        prev = text
        for m in _GROUP_RE.finditer(text):
            add(m.group(1) if m.group(1) is not None else m.group(2), m.group(1) is None)
        text = _GROUP_RE.sub(" ", text)
    core, *tails = _DASH_RE.split(f"{text.strip()} ")
    for tail in tails:
        add(tail, False)
    feat = _FEAT_TAIL_RE.search(core)
    if feat:
        add(feat.group("credit"), False)
        core = core[: feat.start()]
    core = cut_version(core)
    words = tuple(_clean(core).split())
    telling = (*words, *credited)
    return Name(
        title=" ".join(core.split()) or title,
        artist=artist,
        words=words,
        numbers=tuple(sorted(w for w in telling if any(c.isdigit() for c in w))),
        markers=frozenset(_MARKERS.intersection(telling)),
        versions=frozenset(versions),
        artists=_artists(artist),
    )


def _similar(a: str, b: str, ratio: float) -> bool:
    m = SequenceMatcher(None, a, b, autojunk=False)
    return m.real_quick_ratio() >= ratio and m.quick_ratio() >= ratio and m.ratio() >= ratio


def _any_similar(xs: Iterable[str], ys: Iterable[str]) -> bool:
    ys = list(ys)
    return any(_similar(x, y, SIMILAR_ARTIST) or _leads(x, y) for x in xs for y in ys)


def _leads(a: str, b: str) -> bool:
    """One name starts with the other, word by word: "Alpha" and "Alpha Bo Cy".

    A FLAC with one ARTIST tag per artist: Rekordbox writes them as one name with spaces,
    ``read_tags`` reads the first.
    """
    return f"{a} ".startswith(f"{b} ") or f"{b} ".startswith(f"{a} ")


def match(track: Name, file: Name) -> Match | None:
    """The match of two names, or None when they name different recordings."""
    if track.blocking_key != file.blocking_key or not track.words or not file.words:
        return None
    doubts: list[str] = []
    a, b = "".join(track.words), "".join(file.words)
    if a != b:
        if not _similar(a, b, SIMILAR_TITLE):
            return None
        doubts.append(DOUBT_TITLE)
    if not track.artists or not file.artists:
        if doubts:
            return None
        doubts.append(DOUBT_NO_ARTIST)
    elif not track.artists & file.artists:
        if not _any_similar(track.artists, file.artists):
            return None
        doubts.append(DOUBT_ARTIST)
    hit, score = fuzzy_match_with_score(
        file.title,
        file.artist,
        {"track": {"Title": track.title, "Artist": track.artist}},
        threshold=0.0 if DOUBT_NO_ARTIST in doubts else FUZZY_MATCH_THRESHOLD,
    )
    return None if hit is None else Match(score, tuple(doubts))
