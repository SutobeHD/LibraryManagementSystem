---
slug: xml-cleaner-clean-copy
title: XML Cleaner - defect report, fix preview, clean copy next to the original
owner: claude
created: 2026-12-19
last_updated: 2026-12-19
tags: [rekordbox, xml, library, cleanup, utilities]
related: []
supersedes: []
superseded_by: []
---

# XML Cleaner - defect report, fix preview, clean copy next to the original

> Caveman+. Light research-first: goal decided by the user in chat, no plan stages. Only sections that carry facts.

## Lifecycle

- 2026-12-19 — `implement/inprogress_` — created directly in inprogress_; approved in chat by the user 2026-12-17; built on `feat/xml-cleaner-clean-copy`

## Original Idea (verbatim — never edit)

Question dialog in chat, 2026-12-17.

Question: "XML-Cleaner: Heute laedt der Tab die Rekordbox-XML nur als Library. Doppelte TrackIDs, Zwillinge und fehlende Dateien bleiben drin, Artist-/Label-Ordner gibt es nicht. Welches Ziel soll er haben?"

Answer: "Saeubern (Empfohlen): Bericht der Defekte, Vorschau, dann eine saubere Kopie schreiben. Das Original bleibt. Artist-Ordner baut schon der Artist Hub."

## Prior Art

- Registry `xml-cleaner` (`docs/features/rekordbox.toml`): PC test 2026-11-28/29, loader bugs fixed in PR #120 (live 409, upload parsed first, backup of the old file, 5 min UI timeout). Cleaning never existed.
- `XMLProcessor.process` in `app/services.py` (removed since): old cleaner, no caller. Rewrote titles (dropped "(Original Mix)"), tagged blank artists `!!SERVICE!!`, built Artist/Label folders. Not reused.
- `app/duplicate_scan.py` + `app/audio_fingerprint.py`: audio match with per-file cache, cancel, `exact` / `encode` / `partial`. Reused for "same audio".
- `app/xml_generator.py` `location_for_path`, `is_streaming_path`: path quoting + streaming URIs. Reused.
- `app/quality_audit/` = package with own `APIRouter`. Layout reused.

## Problem

- Tab "XML Cleaner" only loads a file as the XML library; its defects stay in. Loading a file over the library from a tab called cleaner = wrong promise.
- Defects hurt: same TrackID twice -> one track silently lost (18 of 19 loaded); `BitRate="320.0"` -> whole file unloadable; control character -> Rekordbox rejects the file.

## Findings

### 2026-12-19 — real exports on the PC (7 files, Rekordbox 6.0.0 - 7.3.0 + other tools, read as copies)
- Rekordbox wraps start tags over several lines, CRLF; attributes the app does not know (`Size`, `Grouping`, `Colour`, `Mix`) -> a rewrite from the app's track dict loses them.
- Streaming tracks sit in COLLECTION as `file://localhost/soundcloud:tracks:…` / `spotify:track:…` (91 of 3211): no file, never "missing". 5 of them have no title and no file name to take one from.
- Rekordbox writes `#` `,` `(` `)` raw, encodes space + non-ASCII -> raw `#` = fine; raw space / non-ASCII / stray `%` / no `file://localhost/` = broken (the app's own XML library writes raw non-ASCII).
- `COLLECTION Entries` can be wrong (5022 for 253 tracks); folder `Count` wrong in files of other tools (3-6 per file).
- Same track twice in one playlist: 9 times, always directly behind each other.
- `Comments` start with a blank on purpose (`/* tag */` style, 71 rows) -> never trim comments.
- Tracks on drives that are not connected (F:, 8 rows) look like missing files.

### 2026-12-19 — speed
- expat pass with byte offsets + SHA-256 over 228 MB / 3.86 M `TEMPO`: 5.3 s, memory flat. `ET.parse` route: 36-38 s.

## Recommendation

- Work on the **bytes**, not on a rebuilt tree: one streaming expat pass records byte ranges of every track, playlist node and entry. Clean copy = original bytes with edits spliced in. Untouched parts stay byte-identical.
- Report -> preview -> pick per defect (and per row) -> copy `<name>-clean.xml` next to the original, never over an existing file -> copy is scanned again, fixed kinds must be 0 -> original hashed before and after.
- Path first (desktop dialog or typed path): copy lands next to the original. Dropped / browser upload carries no folder -> copy goes to the app's export folder, UI says so.
- Loader moves to its own page (XML mode -> Import) and route `/api/xml/import`; the cleaner never loads anything.
- Nothing in here deletes audio files or touches the library.

### Defects

| Kind | Found | Fix | Default |
|---|---|---|---|
| `illegal_char` | control characters, broken UTF-8 | dropped / re-decoded | always |
| `duplicate_id` | TrackID used by several tracks | later ones get a free ID, playlists stay with the first | on |
| `bad_id` | TrackID missing / no number | free ID | on |
| `twin_file` | same file listed twice | one entry stays, gets cues + empty fields + playlist entries of the others | on |
| `twin_audio` | other file, same audio (fingerprint) | one entry stays, playlists follow | off |
| `missing_file` | file gone or no path | track + its playlist entries leave the copy | on; off when most files are gone (moved folder, other PC) |
| `bad_path` | path Rekordbox cannot read | re-encoded | on |
| `bad_number` | number fields without a number, rating 1-5 | corrected / dropped | on |
| `blank_title` | empty title | file name | on |
| `padded_text` | blanks around / double blanks | trimmed, comments untouched | on |
| `dead_entry` | playlist entry without a track | removed | on |
| `repeated_entry` | same track again in one playlist | later ones removed | off |
| `empty_playlist` | playlist without entries | removed | off |
| `wrong_count` | Entries / Count do not match | corrected | on |
| `no_artist`, `offline_file` | no artist; drive not connected, other computer, network share | listed only | - |

## Implementation Plan

### Files touched
- new `app/xml_cleaner/` (`source.py` index, `defects.py` report, `writer.py` copy, `service.py` jobs, `routes.py`)
- edit `app/xml_upload.py` (streaming check), `app/main.py` (router, loader route renamed)
- edit `frontend/src/components/XmlCleanView.jsx` (cleaner), new `XmlImportView.jsx` (loader), `main.jsx`, `shared/viewMenus.js`
- new tests `tests/test_xml_cleaner_*.py`, frontend node tests

### Risks
- Wrong splice = broken XML -> copy is parsed again before it gets its name; failure deletes it.
- Original changes between scan and write -> size checked before, SHA-256 after the write; different = copy deleted, "scan again".
- XML from somebody else names `//server/share` files -> looking would send the Windows login there; network shares are never contacted.
- Whole drive offline -> own bucket, never removed.

## Task Queue

- [x] T1 streaming index (`source.py`), repair of illegal characters, truncated file refused
- [x] T2 defect report (`defects.py`)
- [x] T3 clean copy + check (`writer.py`)
- [x] T4 jobs with progress + cancel, routes
- [x] T5 loader on its own route and page
- [x] T6 cleaner UI
- [ ] T7 PC proof (real exports, defect file, whole library), registry, docs: done 2026-12-19. Open: UI check in the browser and in the desktop window

## Implementation Log

### 2026-12-19
- T1-T6 as planned. Extra module `audio_twins.py`: only plausible pairs are compared (same size, same artist + title, same file name), 565 of 4910 files; a full fingerprint run would take hours.
- Copy is read back and compared value by value with the plan (every attribute, beat grid and cue count, every playlist entry); any difference deletes it.
- Merging same-file twins: hot cue slot taken -> cue point becomes a memory cue (max 10); twin that stays shares its TrackID with another track -> gets its own, else moved playlist entries would point at the stranger.
- Merging same-audio twins: no cue points move, encoders shift the start. Default = entry with cue points, then lossless, then bitrate.
- Fuzz, 16000 random libraries with random picks: 0 broken copies; one find fixed (two spellings of a path in a `KeyType="1"` playlist).
