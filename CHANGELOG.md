# Changelog

## [Unreleased]

- DJ-Edit DAW (.rbep projects):
  - Fixed: Save always failed with "Request failed with status code 403" — the DAW
    wrote into a folder the backend does not allow. Projects now go to
    `%APPDATA%/MusicLibraryManager/edit-projects`, the folder the DAW's browser lists.
    A project's first save never replaces another one: a second edit of the same track
    (both are named "<Title> (Edit)") asks for a name and offers "<Title> (Edit 2)".
    A picked `.rbep` is saved there as a copy, never over the original. On Windows
    every saved line also ended in CR CR LF; the file is now written exactly as the
    DAW produced it.
  - Fixed: saving a project opened from a Rekordbox `.rbep` failed with "Cannot read
    properties of undefined (reading 'toFixed')". Past that, the save wrote the edit
    grid over the song grid and dropped the edit grid, put the left half of a split
    and a duplicated region at the beat they came from, rounded a 1/16 split to one
    decimal and ignored a grid shift. 15 real edit projects (14 written by Rekordbox, one
    by RBEditorPro) now save back with identical sections, song grid, edit grid and volume.
  - Fixed: re-saving a Rekordbox `.rbep` dropped the hot cues Rekordbox keeps in it, its
    quantize setting and palettes. Untouched, all 14 projects Rekordbox wrote now save
    back byte for byte (number format, `&#223;`-style names, line endings). A new
    project's song grid length is the song length, not the beat count.
  - Fixed: an MP3/FLAC export from the DAW added the edit to the library as an untitled
    track with the path `exports/<name>` — in live mode a Rekordbox row that points at
    nothing. The row now carries the edit's name and the full path.
  - Fixed: the 16-bar markers Auto-Cue adds were saved as "Memory"; their names ("16 Bar 1",
    …) now go into the `.rbep` and come back when it is opened.
  - Fixed: after cutting a library track the export dialog still showed the length of the
    whole track (5:47 for a 5:18 edit); it now shows the length of the edit it renders.
  - Fixed: a click on a project in the DAW browser's Projects tab opened the file picker
    instead of the project; it now opens the project from the project folder, always as last
    saved (the browser never reuses an older copy of the file).
- Duplicate finder:
  - New: finds the same recording in another format or bitrate (an MP3 or AAC made
    from the AIFF, a 128k re-encode) and trimmed copies or edits, not only identical
    files. Each group says how it matched (exact copy, other encode, possible
    trimmed/edit) with a confidence, and the list filters by that.
  - Safer merge: a possible match (an edit, an extended mix, a mashup, a DJ
    recording that contains the track) is never ticked for removal by default:
    each track has its own "Remove" tick. Every merge first lists the tracks it
    removes, with match class, length and offset, and asks.
  - Faster: fingerprints are kept per file, so a rescan only reads new or changed
    files: the whole library in 7 s instead of 81 s (the first scan takes ~3.5 min).
  - New: a running scan shows its phase and can be cancelled; fingerprints finished
    so far are kept. Leaving the page no longer loses the scan: coming back shows its
    progress or its result.
  - Fixed: "Auto (best quality)" kept the copy with the highest bitrate in the
    library, so a lossy AAC (listed as 1536 kbps) beat the FLAC it was made from.
    It now keeps the scan's best copy: of the files at full length (within 2 s of
    the longest) that have a copy, and those copies, the lossless one, then the
    one with the higher real bitrate. When two different recordings there both
    have copies, the recording with a lossless file counts first, then the one
    with the longest file. A short lossless clip of a song no longer beats the
    whole song, and another edit of almost the same length no longer becomes the
    KEEP over the original that has copies, unless the edit has a copy of its own
    and wins by those two rules (lossless first, then length).
  - Fixed: when ffmpeg hung before it even started (seen with an app-store ffmpeg),
    the scan froze, Cancel did nothing and every new scan was refused until a
    restart. Cancel now always ends the scan, and a file stuck for 90 s stops the
    scan with a message that points to the ffmpeg path setting.
- Quality A-D (new tab in Utilities):
  - Every file track gets an honest tier - A lossless, B club-ready, C emergency
    only, D unplayable: the worse of what its format claims (codec, bitrate, the
    lossy original the format converter left beside it) and what the audio really
    holds (measured spectrum cutoff). Defects (missing, undecodable, truncated, mono,
    below 44.1 kHz) are D.
  - A background scan measures the spectrum, about 0.4 s per track; stop it any
    time, the next start resumes. Results live in the app's own `quality_audit.db`,
    never in Rekordbox, and the scan only reads your files. When ffmpeg/ffprobe
    itself cannot run, or a decode hangs on a stalled disk or network share, the
    file is not marked defective; the next scan measures it again. Stop works
    even while a decode hangs.
  - Flags: Converted (a lossless file holding lossy audio), Inflated (the format
    claims more than the spectrum carries), Check (borderline - look at the
    spectrogram), plus Upsampled, Clipped and Defect. Only a hard encoder edge in
    the spectrum lowers a tier; audio that just rolls off gently gets Check
    instead (your rule of 2026-11-08). Each track shows its spectrogram with the
    tier lines, and you can set its tier yourself. Your tier stays when the app
    writes tags into the file; the track then says the file changed since.
  - Re-format plan: every C/D track with the reason and "upgrade source". It is
    a list only; nothing is swapped.
- Utilities and playlists:
  - New: Smart Rename and Batch Comment have their own Utilities tabs (both were
    built but could not be opened). Rename works on the whole library or one
    playlist, shows every new name first and skips streaming tracks and names
    that would be empty or too long. After a run the Library list and an open
    artist page show the new file names and comments right away, so renamed
    tracks still play.
  - New: the Tag button in the playlist sidebar header builds the label playlists
    (Auto Playlists › By Label) again and reports new / updated / unchanged /
    failed in one message. A second run changes nothing.
- Name Fixer (new, Utilities → Name Fixer):
  - Finds broken artist/title names: a track number in front of the title
    ("01 - Intro"), the artist repeated in the title, a catalogue number at the end
    ("[TNT014]"), HTML entities ("&amp;"), curly quotes and long dashes, and an
    artist in brackets when the artist field is empty (offered, never ticked by
    default: check each one). "feat." in a title is only shown. A 5042-track
    library is scanned in well under a second (97 findings); the report can be
    saved as CSV.
  - Nothing is written until you click Apply. Findings are ticked per track and
    grouped by rule; more than 50 tracks need "I reviewed all N tracks" first. A
    track changed since the scan, in the app or in Rekordbox, is skipped whole:
    neither its title nor its artist is changed. File tags follow Settings
    ("write tags to files").
  - Every change is journalled. History reverts a run: the old title and artist go
    back into the library (a track that had no artist has none again). A re-tagged
    file comes back byte for byte if the app had not written to it before the run;
    otherwise the old title and artist are written back into its tags. A field
    changed since the run, in the app or in Rekordbox, is kept. A change the
    library did not take back stays in History for another try. An artist the fix
    created stays in the library, unused.
- Format converter:
  - Fixed: rolling a batch back copied the whole library database snapshot over
    the open database. The copy failed on a locked file and every following read
    failed until the app was restarted, and it threw away every library change
    made after the batch. Rollback now undoes only the batch, track by track:
    each converted track points at its original file again, the original is
    renamed back and the converted file is deleted. Changes made after the
    batch stay, and the app keeps running. The snapshot stays in the backup
    folder as a manual emergency backup (see its README.txt). Running the
    rollback again only finishes what an earlier run left; a file that has
    taken a converted file's name since is never deleted. If Rekordbox starts
    during a rollback, it stops and says how many tracks it did not touch.
  - Fixed: an MP3 or AAC track (.m4a or .mp4) converted to FLAC became a
    24-bit file. It is 16-bit now, like lossy to AIFF/WAV; 24-bit sources stay
    24-bit.
  - Fixed: a converted file that came out shorter than the source (cut off)
    replaced the original. Each new file is now decoded and compared with the
    source first; on a mismatch the track fails and the original stays.
  - Fixed: a batch in which every track was skipped still wrote a database
    snapshot and an empty rollback entry.
- Backend restart (desktop app):
  - Fixed: Settings > Network > "Restart Backend Service" broke the desktop app.
    The backend restarted itself with a new session key the app never got, so
    every later action failed, and it kept running after the app closed. The app
    now stops the backend and starts a new one itself (about 10 s), takes over
    the new key and reloads the library.
  - New: when the backend stops unexpectedly, a message says so and offers
    "Restart backend".
  - Fixed: the remembered library mode was sometimes ignored at start and the
    app stayed on "Select Mode": it asked for the setting before the backend
    was listening. It now waits for the backend first. A mode you pick on
    "Select Mode" while it waits is kept.
- Playlists and the USB stick:
  - Faster: opening a playlist no longer stalls the app. Playlist, smart-playlist,
    artist, label and album track lists leave out the beat grids (the editors load
    those per track): the 2579-track list "Kein Genre" went from 78 MB in 8.8 s,
    with every other request waiting, to 2 MB in 40 ms.
  - Fixed: a track whose Rekordbox file name differed from its file (case, or a
    stale "(1)") was renamed back and forth on the stick by every sync, or put on
    it twice; both export passes now name it after the file itself.
- SoundCloud download format:
  - New: Settings → Export → Format Defaults picks the format every SoundCloud
    download is saved in: AIFF (default for new installs), ALAC, FLAC, WAV, MP3 or
    Original. A stored "auto" keeps working as Original, so nothing changes for an
    existing setup. Lossy streams stay lossy inside a lossless file (the note under
    the dropdown says so); MP3 is 320 kbps CBR from lossless sources and keeps a
    lossy source's own bitrate; lossy sources become 16-bit FLAC/ALAC, not 24-bit.
  - New: each download card in the Download Manager shows what happened to the
    format ("AAC → AIFF"), red when the conversion failed and the file stayed as
    served.
  - Fixed: the old AIFF conversion dropped the source file's own tags and could
    overwrite another download of the same name.
  - Fixed: a download whose library import failed (e.g. Rekordbox running) said
    "Completed" and was skipped as a duplicate from then on, so it never reached the
    library. It now says "Import Failed", and downloading it again imports the file
    that is already there.
  - Fixed: a download cut off by closing the app or restarting the backend stayed
    "in progress" in the download registry, so every later request skipped the track
    and it never reached the library. The next start frees these entries: downloading
    the track again imports the file already on disk, or downloads it anew when the
    first download never finished. A download that never reached the library and
    whose file was deleted is downloaded again instead of being skipped.
  - Fixed: a SoundCloud rate limit (HTTP 429) failed downloads as "private or
    paywall". The downloader now waits and retries, and says "rate limit" when
    SoundCloud keeps refusing.
  - Fixed: the hidden aggressive-download switch claimed to use "any signing path";
    its text now says it only lets 30-second previews through.
- SoundCloud playlist sync:
  - Fixed: a SoundCloud track could land in its `SC_` playlist as a different local
    track with the same or a similar name (e.g. another artist's "Hollow"), even when
    the right file was in the library. The match now ignores local tracks whose length
    is more than 10 s off.
  - Fixed: one local track matched by two SoundCloud entries was added to the `SC_`
    playlist twice, and re-running a playlist download stacked already-downloaded
    tracks in it again.
  - Fixed: while a sync ran, the whole app stopped answering (seconds per playlist,
    minutes for "Sync all").
  - Fixed: with Rekordbox open, Sync, Sync all and Merge said "Sync läuft bereits"
    instead of asking to close Rekordbox.
  - Fixed: downloading a playlist whose tracks were all downloaded already said
    "2 Downloads gestartet" and never offered to download them again. It now says
    how many were already there and asks.
- Artist Hub merge:
  - Fixed: merging spellings rewrote shared credits too. A track credited to
    "Bad Bunny, Pietro GAIN, Free DL" ended up as "FREE DL" (30 of 30 tracks of
    that group on a library copy). Such tracks now stay as they are; the dialog
    counts them, and a group with nothing else to merge cannot be applied.
  - Fixed: a merge and its revert re-tagged the audio files even with
    "write tags to files" switched off in the settings. The merge dialog now
    says when no file is re-tagged.
- Artist Hub downloads:
  - Fixed: "Download missing" reported a track the download registry already held
    as "1 downloaded"; it now counts as skipped ("already downloaded").
  - Fixed: a download whose label metadata names one artist and whose title names
    the full credit ("Mischluft & David Löhlein (feat. Irgu) - Que Tipazo") kept
    the credit in the title and dropped the partner; the file now gets
    "Mischluft & David Löhlein (feat. Irgu)" / "Que Tipazo".
  - The Artist Hub context menus and the download recognition panel are in
    English now, like the rest of the app; the back button in an artist page has
    a label.
- Library tools (Utilities):
  - Fixed: the Lost / Low Quality / No Cover lists sent every track with its
    full beat grid. On a 5000-track library "Lost" was 130 MB and froze the
    backend for about 19 s; it is now 3 MB in about 50 ms.
  - Fixed: the Insights key grid showed only the first 24 keys in track order and
    hid the most common ones. It now shows every key, most common first.
  - Fixed: "Merge — Remove Duplicates" said "Group merged" on a Rekordbox library
    but changed nothing. Merging needs to remove a track, which the Rekordbox
    library does not support yet, so it now says so. In an XML library a merge
    really removes the duplicate, moves its playlist entries to the kept track and
    adds up the play counts. Duplicate groups show title and bitrate again.
  - Fixed: the XML Cleaner page overwrote `rekordbox.xml` while a Rekordbox
    library was open and reported success. It now refuses there. In XML mode the
    previous library file is kept as `rekordbox.backup-<date>.xml`, and a broken
    file is refused instead of replacing the library.
  - Fixed: smart-rename renamed the files but left the Rekordbox library pointing
    at the old names, so the tracks went missing. The library entry now follows
    the file; name clashes get `_1`, `_2`…, and empty or overlong names are refused.
- USB stick extras:
  - Fixed: CDJ settings with Play Mode "Continue" were never saved:
    `MYSETTING.DAT` was silently not written while the app said "saved". One
    unknown value also dropped the whole file. Bad values are now refused with
    the reason and nothing is written.
  - Fixed: saving the CDJ/DJM settings rebuilt each file from defaults, which
    reset settings rekordbox 7 writes but the app does not show (7 bytes in
    `MYSETTING2.DAT` / `DJMMYSETTING.DAT`) and every field the request left out.
    A save now changes only the fields you changed.
  - Fixed: "Sync Metadata to USB" did nothing (the button had no action), and
    the backend metadata sync rewrote only `rekordbox.xml`: `exportLibrary.db`
    and `export.pdb`, which the players read, kept the old titles, ratings and
    comments, and after a rename they pointed at files the sync had moved
    away. The metadata sync now rewrites all three for the tracks of the last
    sync and copies no audio; tracks not on the stick yet are left out and
    counted. Smart/manual mode, "USB is Main" and the category choice are
    shown disabled (not built).
  - Fixed: track colours never reached the stick, and four template slots
    gave every stick a wrong colour on its 3rd, 4th, 10th and 11th track.
  - The stick's `rekordbox.xml` now carries the track comment in live mode.
  - Fixed: Play Count Sync found no track in a live library (it looked for
    the wrong id field), could not write the PC side (it called an rbox
    function that does not exist), never wrote counts that changed on one side
    only, and read a stick path that does not exist. It now matches every
    track, writes the count into the library, sends one-side changes too, and
    says where the stick counts come from. Not yet: counts a CDJ records (the
    stick's play history) are not read, and a sync still clears that history.
- Desktop app (window and backend process):
  - Fixed: closing the window with Alt+F4 or from the taskbar left the backend
    running. It kept port 8000, so the next start could not bring up its own
    backend and every change failed with "401". The app now stops its backend
    on every exit: it asks it to shut down, waits, and only then kills it.
  - Fixed: closing the app while the library was still loading its beat grids
    left a background process behind (about 190 MB) and part of the unpacked
    backend in the temp folder.
  - Fixed: the mode selection and loading screens covered the top bar, so the
    frameless window had no minimise, maximise or close button there and could
    not be dragged. These screens now carry their own window buttons.
  - Changed: a double-click on the top bar maximises on the second press
    instead of waiting for a double-click event that the window drag can
    swallow.
  - Changed: the main window no longer holds a permission to start the backend
    binary itself; the backend is started by the app shell only.
- SoundCloud downloads:
  - Fixed: tracks without the creator's download button never downloaded
    ("no stream available"), and no download got tags or a cover. The web-player
    API refuses the app's own client id (HTTP 403) and the stream now comes from a
    new SoundCloud host; the downloader uses the web-player id there and accepts
    `media-streaming.soundcloud.cloud` (without the login token).
  - Fixed: an oversized stream left its partial file (up to 1 GiB) in the temp
    folder on Windows.
  - Fixed: a stream-only track got the 96 kbps version when SoundCloud listed it
    first, and failed when its best stream could not be signed; the best plain
    stream now wins and the next one is tried.
  - Fixed: a mistyped or deleted track URL answered "auth token expired" (and
    renewed the login for nothing); it now says the URL is not a SoundCloud track,
    and the Download tab shows that reason.
  - Fixed: tracks downloaded as AIFF or M4A had their cover in the file but none
    in the library; the import now reads covers from AIFF, WAV and M4A too.
- Format converter:
  - Fixed: 24-bit FLAC/WAV sources came out of an AIFF or WAV conversion as
    16-bit files while the library still said 24 bit. They now stay 24-bit
    (bit-exact); a machine without a 24-bit-capable ffmpeg fails the track
    instead of truncating it.
  - Fixed: every conversion dropped the embedded cover. AIFF, FLAC and MP3
    results now carry the source's cover (WAV has none).
  - Fixed: a file that already sat under the target name (e.g. `Song.aiff`
    next to `Song.m4a`) was overwritten, and a rollback then deleted it. The
    track is now skipped, and the dry-run warns about it.
  - Fixed: a failed or killed conversion left a half-written file under the
    target name. Conversions write a `.lms-convert` work file and rename it
    only when ffmpeg succeeded.
  - Fixed: with Rekordbox running, "Execute" said "Batch started" and the
    progress spinner never ended. It now answers with "Rekordbox is running"
    right away.
  - Fixed: after a conversion the track list still pointed at the old,
    renamed file until the library was reloaded; a rollback now reloads it.
  - Changed: when a rollback cannot restore `master.db-shm` (Windows keeps it
    locked while the app runs), the app can no longer read the library until
    it restarts. The rollback now says so in a red message instead of
    reporting success; the files on disk are correct after the restart.
  - Fixed: the MP3 target was labelled "LAME -q:a 0"; it is 320 kbps CBR,
    and lossy sources keep their own bitrate.
- Playlists and tags:
  - Fixed: Rekordbox intelligent playlists showed the wrong tracks in live mode.
    The app read Rekordbox's rule codes from an old table ("is" as "contains",
    "greater" as "equals", "less" as "not equals"), so 13 of 38 lists on a
    5041-track library were wrong: "Fast Trance" (BPM > 159) was empty, "Kein
    Genre" listed the whole library. All 38 now match the list definitions.
  - Fixed: a smart playlist made in the app showed no tracks when opened in live
    mode (only the editor preview listed them). It now lists its matches, and
    the editor reopens with the saved rules. Editing a Rekordbox intelligent
    list is refused with a message instead of a false "updated" toast.
    Known gap: in live mode the rules still live only until the backend
    restarts; afterwards the list is a plain empty playlist.
  - Fixed: smart-playlist rules "is not" / "does not contain" on Title or
    Comment skipped tracks that have no title or comment.
  - Fixed: "Auto Playlists > By Label" created every label playlist again on
    each run (two runs = each label twice). A re-run now reuses the playlist,
    adds only tracks that gained the label and removes nothing; the response
    says how many lists are new, updated and unchanged.
  - Fixed: "Clean" (remove the artist from titles like "Artist - Title") failed
    on the first title it would change and cleaned nothing. It now writes
    each title like a normal edit (file tag only with "write tags to files"
    on), never empties a title, and `dry_run` previews the changes. The
    "Clean" button now shows the first before/after pairs and asks first.
  - Fixed: setting MyTags on a track in live mode answered "success" although
    nothing reached master.db (rbox 0.1.7 cannot write MyTags), and a failed
    removal vanished from the app's view anyway. The route now answers with an
    error and the view keeps what master.db holds. MyTags linked twice in
    master.db ("Schranz, Schranz") show once.
- Rekordbox XML bridge:
  - Fixed: the XML export wrote no cue points for a live (master.db) library.
    Hot cues, memory cues and loops now go out as `POSITION_MARK`.
  - Fixed: hot cues D-H sat one pad late and H on a ninth pad that does not
    exist. Rekordbox numbers hot cues A-H as 1, 2, 3, 5, 6, 7, 8, 9 in master.db;
    the app read them as 1-8.
  - Fixed: "Pull from Rekordbox" (XML import) updated no track and still said
    "Import complete". Paths stored with `/` never matched, and every update sent
    fields the library refuses. It now matches paths in any separator style,
    writes only the tags the library stores and only when they changed, and
    shows failures in a red toast with the track name.
- Editor track browser:
  - Fixed: covers in the editor's track browser never loaded: the image URL
    was `/api/artwork/<path>` (the static covers mount, 404 for library
    paths). It now uses `/api/artwork?path=` like the track table and player.
- Backups before writes:
  - Added: an artist merge (and its revert) now copies `master.db`, its `-wal`
    and `masterPlaylists6.xml` beside the database before its first write
    (`.mergebak-<stamp>`, newest 5 sets kept). Restoring the set puts the
    playlist XML back together with the database. If the copy fails, the merge
    is refused before anything is written.
  - Added: before the app first writes tags into an audio file, it keeps an
    exact copy of the file in `%APPDATA%/MusicLibraryManager/tag-write-backups/`
    (capped at 5 GiB, oldest copies pruned first). Later edits of the same file
    add no copy; a file changed outside the app since gets a new one. If the copy
    cannot be made, the tags are not written. Fresh SoundCloud downloads are not
    copied.
  - Fixed: tag writes are atomic. The tags go into a temp copy beside the file,
    which then replaces the original, so a crash mid-save leaves the original
    untouched instead of a half-written file.
  - Changed: the audio stream reopens the file for every 1 MiB chunk, so a
    playing track no longer holds it open and blocks the tag write on Windows.
- Rekordbox XML export:
  - Added: right-click a playlist, smart playlist or folder -> "Export as
    Rekordbox XML" writes `exports/<name>.xml` (a folder with its whole
    subtree). Settings > Export gained an "XML export scope" picker, default
    "Whole library". The toast reports the exported track count and
    how many streaming tracks were skipped.
  - Fixed: exporting the whole library (5041 tracks, 265 MB) took 12-20 s
    and hit the 10 s request timeout, so the toast said "Export failed" while
    the file was still being written. The export request now waits up to
    5 minutes.
  - Fixed: the playlist right-click menu could run up to 55 px past the
    bottom of the window; it is now clamped by its measured size.
  - Fixed: an export started in the first ~30 s after the live library loaded
    (or the mode switched) wrote every track without beat grid and reported
    success: the grids come from a background loader that was still running.
    On a copy of the real library (5041 tracks) the whole-library export at
    t=0 had 4929 of 4929 tracks without TEMPO (2.2 MB instead of 265 MB). The
    export now waits for the loader (up to 90 s) and writes 265 MB with TEMPO
    on every track that has a grid; if the grids are still not there it
    answers 503 "Beat grids are still loading" and writes no file. The USB
    export was not affected: it copies the ANLZ files themselves.
- USB covers:
  - Fixed: the stick got its covers from the audio file's embedded tags, else
    a `cover.jpg` / `folder.jpg` next to it, not from the library. It now takes
    the cover Rekordbox and the app show (master.db ImagePath, same resolver as
    `GET /api/artwork`) and uses embedded, then sidecar art only for tracks the
    library has no cover for. On a copy of the real library (4909 local
    tracks) the old order put another image than the library's on 899 tracks
    (all from a folder cover) and none on 39 that have one. A 40-track export
    went from 8 of 29 library covers right to 29 of 29; `export.pdb` carries
    the same artwork rows. A re-sync leaves unchanged covers alone.
  - Changed: `/api/artwork` checks its folder jail with `Path.is_relative_to`
    instead of a string prefix, so a sibling folder like `share_evil` no
    longer passes.
- Import covers:
  - Fixed: the cover the import extracts from a file was saved to
    `%APPDATA%/Pioneer/app/data/covers`, a folder `GET /api/artwork` and the
    USB export refuse, so an imported track showed no cover (403) and the stick
    got the embedded image. Covers now go to
    `%APPDATA%/MusicLibraryManager/covers`, which the import, `/api/artwork`
    and the USB export share (not the code tree: in the installed app that is a
    temp folder deleted on exit). Covers already in the old folders stay
    readable. Importing an MP3 and a FLAC into a copy of the real library:
    before 403 for both, after 200 with the embedded bytes and the stick picks
    the library cover.
- Beat grid (MP3):
  - Fixed: MP3 beat grids sat about 25 ms away from Rekordbox's. The grid was
    shifted by a fixed 22.5 ms because the LAME header was never actually read.
    It now moves by the same per-file decoder lead-in as the waveform: 0 ms
    without a Xing/Info frame, 25.1 ms with one, 51.2 ms with a LAME tag.
    Measured against Rekordbox on 18 MP3s (6 per header type), the median grid
    error went from 24.3 ms to 5.2 ms (no Info frame 26.3 -> 3.9 ms, LAME tag
    24.6 -> 4.0 ms, Info frame unchanged at about 12 ms).
  - Changed: cached analyses are re-run once (analysis cache version 7).
  - Added: `scripts/compare_rekordbox.py` reports `median_signed_ms` per track
    (our beat minus Rekordbox's), so a grid that sits early or late shows up
    as a sign instead of only a distance.
- Waveforms (ANLZ):
  - Fixed: the waveforms written to `.DAT` / `.EXT` / `.2EX` looked unlike
    Rekordbox's (about twice as tall and flat, colours swapped, values out of
    range). Heights now follow the squared sample peak per 1/150 s column,
    previews pool every column of a bucket instead of sampling single points,
    the 3-band tags follow a peak envelope with per-track band gain, and the
    band split is 200 Hz / 2 kHz. Measured against Rekordbox's own files for
    the same audio, amplitude correlation (median, 5 tracks) went from
    0.45-0.77 to 0.89-1.00 per tag, and 0.92-1.00 on 5 held-out tracks.
  - Fixed: value ranges and channel order now match Rekordbox: PWV5 red =
    bass and blue = highs (were swapped), PWV4 `[level, 0, 0, low, mid, high]`
    7-bit, PWV6/PWV7 0-127, PWV2 1-15 without whiteness bits (players reject
    the preview on any byte above 15), PWAV 2-25 (a 0 column reads as
    "unanalysed").
  - Fixed: MP3 waveforms ran 25-51 ms ahead of Rekordbox. The decoder lead-in
    Rekordbox keeps (LAME delay and the Xing/Info frame) is now prepended.
  - Changed: cached analyses are re-run once (analysis cache version 6).
- Logging:
  - Fixed: user paths reached the logs with the account name whenever they were
    not spelled exactly like the home folder — forward slashes (a third of the
    library), other case, URL-encoded query strings in uvicorn access lines,
    doubled backslashes from a list repr, UNC paths. The scrub now matches every
    spelling, and uvicorn's own access and error loggers (which do not propagate
    to the root logger) get scrubbing formatters via `log_config`.

- Library:
  - Added: every track column sorts, Date Added and Colour included; Key sorts
    on the Camelot wheel (Camelot and musical spellings mixed), missing values
    stay at the bottom. New optional columns: Genre, Label, Year, My Tags,
    Format (right-click the table header).
  - Fixed: text columns sorted by code point, so titles with umlauts or accents
    landed after Z. They now sort in the language's order, numbers inside
    names by value ("Track 2" before "Track 10").
  - Fixed: 23 tracks without a Rekordbox stock date showed "-" under Date
    Added; they now show the day they were added to the library.
  - Fixed: the Collection search found nothing for `rating:>=4` or
    `genre:"deep house"`. Ratings, BPM and year take `>`, `>=`, `<`, `<=`
    and `=`, BPM ranges like `bpm:138-142` still work, quoted values may
    contain spaces, `key:8A` and `key:Am` find the same tracks (`key:A`
    finds A and Am), and `artist:` / `title:` / `album:` filter their field.
    A token the search cannot read is searched as plain text instead of
    hiding every track; `12" mix` and `4:44` still find those titles.
  - Fixed: "Delete from Collection" in the live Rekordbox library only hid the
    track until the next restart (and answered 500) while the dialog promised a
    permanent delete. rbox 0.1.7 cannot delete a track row, so the live mode no
    longer offers it: the menu item is hidden and `DELETE /api/track/{id}`
    answers 409 with a hint to remove the track in Rekordbox. XML mode still
    removes tracks, now with one confirmation instead of two.
  - Fixed: editing several tracks at once is all or nothing. A batch naming a
    track the library does not hold answers 404 with that id and writes nothing
    (the live library had already written the valid tracks and answered 500); a
    write the live database refuses partway puts the tracks already written back.
    Editing an unknown track answers 404 instead of 500.
  - Fixed: Title / Artist / Album edits from the track table and the batch bar
    now reach the audio file's tags too (setting `write_tags_to_files`, on by
    default), as single-track edits already did; the answer reports each file.
  - Fixed: a track edit no longer replaces the file's own cover art with the
    library thumbnail (a back cover was deleted, a PNG relabelled JPEG), a
    colour-only edit leaves the file untouched, and two quick edits of one track
    write the file in the order they reached the library.
  - Fixed: imported MP3s got FileType 0 in master.db instead of Rekordbox's 1.
    Every import now gets the code of its format (MP3 1, M4A 4, FLAC 5, WAV 11,
    AIFF 12).

- Rekordbox XML export:
  - Fixed: the export held no playlist (PLAYLISTS was an empty ROOT), so an
    imported file lost the playlist and its order. `POST /api/rekordbox/export`
    now takes `playlist_id` (a playlist, or a folder with its subfolders) or
    `track_ids` + `playlist_name` and writes the playlist nodes in playlist
    order. A plain track list (the whole-library push) still has no playlist.
  - Fixed: SoundCloud and other streaming tracks got a made-up local
    Location (`<backend folder>/soundcloud:tracks:…`). They are now left out,
    and the response says how many were skipped.

- API route hygiene:
  - Fixed: a suffix range (`Range: bytes=-500`) on `/api/stream` returned the
    first 501 bytes of a non-AIFF file instead of the last 500. Both stream
    routes now share one RFC 7233 range
    handler (single range -> 206, multi-range or malformed -> whole file,
    unsatisfiable -> 416).
  - Fixed: `/api/audio/stream` (DAW editor) ignored Range for MP3/FLAC/M4A/WAV
    and sent FLAC/M4A with the wrong Content-Type. It now answers exactly like
    `/api/stream`. Both routes answer `HEAD`.
  - Fixed: `POST /api/audio/analyze` analysed any existing file; it now has the
    same folder sandbox as playback (403 outside the library folders).
  - Fixed: analysis responses (`analyze-batch` progress lines, `analyze-full`)
    no longer contain absolute file paths.
  - Fixed: play-count sync (`/api/usb/playcount/resolve`) wrote a fixed
    `%APPDATA%` master.db in every mode, even while Rekordbox was running. With
    the live library it now refuses while Rekordbox runs, writes the library's
    own master.db and holds the database write lock; with an XML library it
    updates only the USB stick and says so. Errors show the backend's reason
    instead of "Request failed with status code 409".

- USB export:
  - Fixed: "Initialize" wrote the four settings files (DEVSETTING, MYSETTING,
    MYSETTING2, DJMMYSETTING) as zero bytes, and later syncs never replaced them.
    Initialize now writes valid defaults; a sync repairs a blank file but never
    touches real settings. DEVSETTING.DAT is the 140-byte file rekordbox writes.
  - Fixed: saving a USB profile with only some fields (e.g. a new label) reset
    drive, type, sync mode and the playlist selection to defaults.
  - Fixed: after a re-sync a cover slot could show the previous track's artwork,
    also for a track without a cover. Covers are rewritten when their source
    image changes and left alone when it does not; covers no track uses any more
    are removed from the stick.
  - Fixed: artist or title folders that differ only in case (Stenoz / STENOZ)
    now get one spelling per stick, so the paths in `exportLibrary.db`,
    `export.pdb` and `rekordbox.xml` match the case on disk.
  - Fixed: the USB view took 4-8 s to list sticks and profiles even with no
    stick plugged in (two PowerShell calls per scan, scanned twice per profiles
    read). Device scan and profiles read now answer in milliseconds, and stored
    profiles show without waiting for the device scan.
  - Fixed: the OneLibrary template's empty artists, albums, genre and keys no
    longer stay in `exportLibrary.db` / `export.pdb`; a track without a key or
    genre now has none instead of an empty one.
  - Fixed: every exported track lost its album and kept the OneLibrary
    template's file type (M4A), sample rate (48 kHz), bit depth and file size,
    in `exportLibrary.db` and `export.pdb`. They now come from the file itself.
  - Fixed: ratings are stored as 0-5 stars instead of x51 (CDJ-3000X / XDJ-AZ
    showed no stars).
  - Fixed: artwork landed in folder `00000`; folders now hold 20 images each and
    start at `00001`, and every image is also written as the `b` copy Rekordbox
    writes.
  - Fixed: re-syncing a stick never updated `exportLibrary.db` / `export.pdb`
    on Windows while the app reported success. A plain sqlite3 probe of the
    SQLCipher file failed and kept it locked, so the writer could not replace
    it. The probe is gone, a still-locked file now ends the sync with an error,
    and any failed stage makes the whole sync report "Sync incomplete".
  - Fixed: the sync preview compared the stick with the whole library and read
    the stick with plain sqlite3 (always empty). It now reads it through rbox and
    compares the profile's selected playlists (plus their folders).
  - Fixed: BPM on the stick was cut instead of rounded (127.96 became 127.95)
    in `exportLibrary.db` and `export.pdb`.
  - Changed: the sync message counts files that were already on the stick
    separately instead of as "copied".
  - Fixed: a stick sync wrote at most 16 tracks into `exportLibrary.db` and
    `export.pdb` (B9) — the cap was the row count of the bundled OneLibrary
    template. The writer now adds the missing content slots before it writes
    (rbox 0.1.7 workaround) and falls back to the old cap with a warning only
    if that fails. Verified on fake sticks with 17 / 100 / 1000 tracks; real
    CDJ-3000 check pending.
  - Fixed: one track missing on the stick (skipped, failed, filtered out) left
    every later track of its playlist unlinked in `exportLibrary.db` — playlist
    links are now numbered without gaps.
  - Fixed: `property.numberOfContents` in `exportLibrary.db` always said 16; it
    now matches the tracks on the stick.
  - Changed: `export.pdb` data pages hold at most 255 rows, so big playlists
    never produce the >255-row page header that crashes rekordbox 6.8.6.

- Analysis accuracy + engine fixes:
  - Improved: exact-octave BPM accuracy (Acc-1). `detect_beats_madmom` now
    constrains the madmom DBN tempo window to the octave of a robust coarse
    estimate (librosa log-normal prior) — an "octave prior" that stops the
    tracker locking onto half-/double-time. Measured (synthetic, n=50, madmom):
    seed 11 Acc-1 72%→78%, seed 12 82%→94%; Acc-2 and KEY stay 100%; the
    180-210 BPM band's half-time errors are largely eliminated. (Window never
    binds when coarse + DBN already agree, the common real-music case.)
  - Fixed: `requirements.txt` was missing `rbox==0.1.7` (the Rust-backed package
    that `import rbox` resolves to across 10 modules — MasterDb/Anlz/OneLibrary).
    Only `pyrekordbox==0.1.7` (a *different*, pure-Python package used solely for
    my-settings structs) was pinned, so a clean install left live-DB / ANLZ /
    USB-export features in their soft `rbox=None` fallback.
  - Fixed: produced ANLZ cue entries (PCPT) wrote two wrong constants
    (0x00100000 instead of 0x10000; zero instead of the u2 const 1000), so the
    `.DAT`/`.EXT` files diverged from the Rekordbox cue layout and were rejected
    by strict ANLZ parsers. Now spec-conformant — independently verified by
    pyrekordbox `AnlzFile.parse_file()` parsing all three produced files.
  - Fixed: essentia key names normalized flats→sharps (Eb→D#, …); the active
    essentia path otherwise returned empty Camelot/key_id for ~5 of 12 keys.
  - Fixed: `madmom` RNN beat tracking was dead code on Python 3.10+ (the
    project target) — `import madmom` raised on removed `collections`/`numpy`
    symbols and was silently swallowed, so the librosa fallback always ran.
    `_apply_madmom_compat_shims()` restores the symbols; RNN path now active.
  - Fixed: octave disambiguation counted onset-envelope frames (inflated on
    sharp signals → falsely doubled slow tracks); now counts discrete onset
    events (true onsets-per-beat).
  - Fixed: neutral `minor_bias` (1.10→1.0) — the minor thumb made major triads
    read as their mediant minor (D major→F# minor).
  - Fixed: PSSI phrase ids written per the track mood bank (crate-digger enum);
    previously-invalid ids showed blank/wrong phrase labels on CDJ/Rekordbox.
  - Added: optional 16-bar memory-cue grid for beatmatching
    (`memory_cue_grid` setting / `RB_ANALYSIS_MEMORY_CUE_GRID`).
  - Changed: BPM output range raised to 215 (fast DnB/footwork/hardcore no
    longer octave-folded to half-time).
  - Added: `scripts/compare_rekordbox.py` (A/B accuracy vs a real library) +
    `scripts/selftest_analysis.py` (autonomous synthetic-ground-truth accuracy,
    MIREX Acc-1/Acc-2). Self-test with RNN: BPM Acc-2 100%, KEY exact 100%.
  - Fixed: BPM on constant-tempo tracks where the beat tracker slips in a
    break, intro or outro. The single regression line failed there and the BPM
    fell back to a value quantised to 1.25 ms per beat (135.0 → 135.21,
    170.0 → 170.21). A second "comb" fit now takes the beats that share one
    phase: exact BPM, and a uniform grid when at least 85 % of the beats sit on
    that line. A/B against Rekordbox on 60 real tracks: BPM identical 40 → 56,
    median grid error 11.3 → 6.0 ms. Analysis cache version 5 — tracks are
    re-analysed once.
  - Fixed: a uniform beat grid that sat on the off-beat (tracker locked onto
    open hi-hat + off-beat bass) moves half a beat onto the kicks — only when
    the kick band (150–2000 Hz) is at least twice as strong between the beats
    as on them, on most beats, and the track's first sound sits between the
    beats too. 1 of 50 real uniform grids moved (210 → 20 ms against
    Rekordbox); two more at a 1.4× margin stay put because Rekordbox agrees
    with the shift for one and not for the other.
  - Fixed: beat grids of `.m4a` / `.mp4` files sat about 48 ms late. The
    47.9 ms AAC encoder-delay shift was applied although the decoder already
    drops the priming samples; 8 of 8 real `.m4a` tracks went from 49–56 ms
    to 1–8 ms against Rekordbox. Raw `.aac` and files with an iTunSMPB tag
    keep their shift (no such file measured).
- Reliability hardening (codebase-wide bug-hunt — 16 fixes + 15 new test files,
  full pytest suite 658 passing):
  - Fixed: Rekordbox XML import called a non-existent `db.update_track`, so every
    already-present track silently failed to update. Now uses the real
    `update_tracks_metadata`; empty `AverageBpm`/`TotalTime` on un-analyzed
    tracks no longer drop the track (was `float("")` → ValueError).
  - Fixed: live (master.db) load aborted entirely — zero tracks — if any single
    rbox metadata accessor (artists/genres/albums/labels/keys) raised; now each
    map degrades independently. An unnamed playlist (name `None`) no longer
    crashes the playlist tree.
  - Fixed: folder auto-import imported half-copied files (the stability check
    returned "ready" on timeout) and could `RuntimeError` on a stop()/submit
    race; both closed.
  - Fixed: a corrupt `.rbep` project file crashed `to_dict()` (attrs unset after
    ParseError); childless `<edit>`/`<section>` elements were silently dropped
    (ElementTree truthiness misuse).
  - Fixed: library normalization crashed the whole USB sync on one non-numeric
    tag (e.g. `BPM="n/a"`); Live `duration_ms`-only tracks had their duration
    multiplied by 1000.
  - Fixed: analysis cache crashed on a legacy/corrupt index entry (missing
    `cache_id`); `stats()` could raise `FileNotFoundError` under a concurrent
    cache clear (TOCTOU).
  - Fixed: download registry leaked a SQLite connection on every call (now
    closed via context manager); audio-analysis worker-pool creation race +
    `os.cpu_count()` edge + malformed-beat crash all guarded.
  - Fixed: produced ANLZ sidecar reported failure on a *successful* write
    (sanity-check evaluation-order bug — `any()` before its `isinstance` guard).
  - Perf: log redaction resolves the data-dir prefixes once at import instead of
    on every log line (3 filesystem calls per line removed).
- Added: Phase-1 Bearer-token authentication on 84 mutation endpoints.
  New `app/auth.py` self-generates session token at sidecar boot, captured
  by Tauri stdout reader + dev-middleware fallback. Frontend attaches
  `Authorization: Bearer` via bootstrap promise. New `safe_compare` helper.
  `SHUTDOWN_TOKEN` query-string scheme deleted (redundant under `require_session`).
- Added: **Artist Hub** — an overview of your favourite artists and their music.
  - Favourites picked from a browse column listing every artist in the library,
    with a configurable minimum track count (Settings -> Analysis).
  - **Merge** for the same artist spelled several ways (`boys noize` /
    `Boys Noize`). Deterministic folds only — case, whitespace, `.`/`-`/`_`,
    apostrophes, `&` vs `and`. Never fuzzy: an initialism or a typo stays a
    separate group on purpose, because a false merge cannot be told apart again
    afterwards. Apply repoints `master.db` **and** rewrites the audio file tags,
    and every row is journalled so Revert restores both.
  - **Rekordbox projection** — a flat `Artists` folder with one playlist per
    favourite, holding every alias variant, so a merged artist is one playlist.
    Diff-in-place: re-syncing an unchanged artist writes nothing. Refuses to run
    when `masterPlaylists6.xml` is missing, because rbox silently skips that file
    and the playlists would vanish on the next Rekordbox restart.
  - **SoundCloud catalogue per artist**, linked manually. The artist is
    identified by **name** — title prefix, uploader name, remixer credit — not by
    the uploading account, because labels, promo channels and DJs upload most of
    a signed artist's catalogue. Remixes are handled explicitly: their own
    remixes count as theirs; a remix of their track by someone else is listed
    separately and never auto-queued. What is missing from the library is split
    the same way.
  - **Discover** — artists you do not have yet, from one related-artists hop per
    linked favourite plus a zero-call tier over catalogues already cached.
    Already-owned and already-favourited names are filtered out.
  - **Background sync** (off by default, Settings -> Network) refreshes
    favourites' catalogues while the app is idle, under a per-pass call budget,
    stopping the moment you start anything. It never downloads — that stays a
    button.
  - Persistent SoundCloud login: the refresh token is stored in the OS keyring
    and renewed silently, so closing the app (or a day away) no longer means
    logging in again. **Existing users must log in once more** to store a refresh
    token.
  - USB export moves files instead of re-copying them when only the artist
    folder changed, including the two-step rename a case-only change needs on
    Windows. Both relocation branches verify file content before moving
    or deleting anything on the stick — the whole file is hashed up to 128 KiB,
    above that its first and last 64 KiB — and an unreadable file counts as
    unproven and is skipped. Hashing only the edges would have read the head
    twice for a file under 128 KiB, so two different short recordings sharing an
    oversized cover-art frame fingerprinted identically.
  - **Tracks belong to artists by their credits, not only by the Artist field.**
    An artist's page lists their own tracks, **their remixes of other people's
    tracks** (Remixer column, `(X Remix)` / `X Remix` / `X VIP` in the title),
    remixes of their tracks by others, and features (`feat. X`) — each row says
    why it counts. Right-click a row to change its role or take it away from the
    artist; "Add tracks" searches the library for what the credits miss, and
    "Artist zuordnen…" in every track table's context menu does the same from
    anywhere. The artist's Rekordbox playlist holds exactly this set, so their
    remixes land in it on the next sync; exclusions leave it.
  - **Find their social media.** A links strip on every favourite: "Find links"
    reads the profiles the artist lists on their own SoundCloud page and their
    MusicBrainz entry (Instagram, Bandcamp, Beatport, Resident Advisor, Spotify,
    YouTube, …). MusicBrainz is only trusted through the linked SoundCloud
    profile or an entry you confirm — a name match is offered, never applied.
    Links spotted in a bio are marked as unverified. Add your own, hide wrong
    ones (a hidden link stays hidden). "Find their SoundCloud" suggests accounts
    by name for an artist that is not linked yet — you pick the right one.
  - **Downloads recognise the artist and get the right names.** Every SoundCloud
    download now checks who it is by — label metadata, then `Artist - Title` in
    the title, then the uploader — against your artists (favourites, merged
    spellings, the SoundCloud account an artist is linked to) and your library.
    A label upload of an artist you have lands as `Boys Noize — Starter`, not
    `Boysnoize Records — Boys Noize - Starter`; a re-cased name takes your
    library's spelling. Only certain corrections are applied on their own; a
    split nothing vouches for (an artist you do not have yet) shows up as a
    suggestion on the download — "Übernehmen" writes it to the library and the
    file, "Rückgängig" puts SoundCloud's names back. The Download Manager shows
    per download who is credited, as what (artist / remix / original / feat.),
    and whether they are a favourite, known or new. A track downloaded from an
    artist's "missing" list now counts as owned even when its title changed.
  - Fixed: external links never opened in the desktop app — the shell plugin
    intercepted them but was not allowed to open anything (`shell:allow-open`
    was missing from the Tauri capability). This also fixes "Auf SoundCloud
    öffnen" in the track context menu.
  - Fixed: on a case-sensitive stick filesystem, merging `boys noize/` into an
    existing `Boys Noize/` re-copied the audio instead of moving it.
  - Changed: the smart-playlist button generates **labels only**. Its old
    `By Artist` branch grouped on the raw artist string (so two spellings became
    two folders) and duplicated every playlist on each re-run. An existing
    `By Artist` folder is reported but never deleted.
  - Fixed: Settings could silently overwrite every stored value — a timed-out
    `GET /api/settings` left the form showing defaults, and Save posted them.
    Saving is now disabled until a load succeeds.
- Fixed: in live mode, hot cues read from Rekordbox's `djmdCue` table loaded as
  nameless memory cues — the loader asked rbox for attribute names `DjmdCue`
  does not have. Libraries that fall back to the `djmdContentCue` mirror were
  not affected. Cues now also carry Rekordbox's colour / active-loop values.
- USB stick export (OneLibrary) fixes:
  - Fixed: the export missed an existing `.lms_anlz` analysis whenever the
    track's stored path was not already in resolved form (a `..` segment, a
    relative path, different letter case on Windows) and re-analysed the track.
  - Changed: ANLZ files go onto the stick the way Rekordbox exports them — the
    embedded path (PPTH) is the stick's audio path instead of your local one,
    and the phrase data (PSSI) is masked. Grid, waveforms and cues are unchanged.
  - Fixed: analysis backups (`ANLZ0000.DAT.bak-*`) were copied onto the stick,
    and a slot reused by another track kept that track's old `.EXT`/`.2EX` next
    to the new `.DAT`. Only `.DAT`/`.EXT`/`.2EX` are written now, other ANLZ
    files in the track's folder are removed, and a half-written analysis is
    rejected instead of copied.
- Track-metadata edits no longer report success for changes that never land:
  - Fixed: in a live (master.db) library, editing BPM, Key, Label or any field
    master.db cannot take through this path answered success and changed
    nothing; an empty field was saved as the text "None", and a Rating or
    colour outside 0-5 / 0-8 was written as is. Such an edit is now refused
    before anything is written.
  - Fixed: in an XML library, a value the file cannot hold (a number where
    text belongs, a control character, a non-number BPM) could truncate the
    library file — unloadable from then on — while the edit reported success.
    Saves now go to a temporary file that replaces the library only once
    complete, and such values are refused.
  - Fixed: in an XML library, an edit whose save failed (read-only or locked
    file) still reported success; it now fails and the in-app library is
    rolled back to what the file holds. A batch naming an unknown track
    changes nothing instead of editing the others.
  - Fixed: every XML save dropped all track ratings, and colours set in the
    app; both are now kept. Fields an XML library cannot store (Remixer, Year,
    a misspelt key) are refused instead of vanishing on the next reload.
  - Fixed: the track-edit endpoints answered 200 for an edit that failed or
    was silently dropped, so the app showed success. A refused field or value
    is now a 400 that names it (shown in the error toast, e.g. "Edit BPM/Key"
    in a live library), an unknown key in the single-track edit a 422, and a
    failed save a 500.
  - Fixed: the Rekordbox XML export marked every file "WAV File", wrote
    un-encoded file locations (a space, `&` or `#` made Rekordbox miss the
    file), stamped today's date as Date Added, numbered tracks 1..N and wrote
    the beat number as `Battuta`. It now writes the real file type, a
    percent-encoded location, the track's own date added and track id, the
    beat number as `Battito`, plus key, rating, comment and bit rate. An XML
    library track with an empty field no longer crashes the export, and
    importing an XML now decodes encoded locations.
  - Fixed: the Rekordbox XML export wrote the file name as sent: `../x.xml`
    or an absolute path landed outside `exports/` (e.g. over the XML
    library), and no name was a server error. The name is now reduced to a
    plain `.xml` file inside `exports/`; an unusable name is refused.
  - Fixed: in a live library, track edits, MyTags, track delete, every
    playlist change, imports (folder scan, drag-drop, upload, Rekordbox XML),
    duplicate merges, title cleaning, label playlists and SoundCloud
    sync/merge wrote master.db while Rekordbox was open, which overwrites or
    corrupts those rows. They now answer "Rekordbox is running. Close it
    before ..." (409) and write nothing. XML libraries are unaffected.
  - Fixed: creating a playlist answered success even when nothing was
    created, and returned the whole playlist instead of its id, so
    "Duplicate playlist" made an empty copy. It now returns the id and
    reports a failed create as an error.
- Performance (backend):
  - Perf: artist/label lists and drill-downs no longer re-read
    `metadata_mappings.json` once per track — the mappings are cached; a hand
    edit to the file is picked up within 2 s, and a merge whose write fails is
    not applied in memory either.
  - Perf: drag-drop import and folder scan no longer re-resolve every library
    path for every file (30 files over 2,000 tracks: ~75k → ~2k `resolve()`
    calls, ~12 s → ~0.4 s); a track added meanwhile is still skipped.
  - Added: `GET /api/library/tracks?light=true` returns the track list without
    beat grids, cues, position marks and phrases (no view requests it yet; the
    default response is unchanged).

## v1.0.0-beta — 2026-05-07

First public **beta**. Standalone DJ-library manager that competes with
Rekordbox/Serato while staying open and local-first.

### Workflows fully supported

1. **SoundCloud → Library → USB → Club**
   - SC OAuth login, playlist + likes browser
   - Per-playlist Download button — full pipeline with anonymous fallback
     when SC's v2 API rejects the token
   - Auto-analyse (BPM / Key / Beatgrid / Phrases / Auto-Hot-Cues / Auto-
     Memory-Cues / Waveform via librosa+scipy+numba)
   - Auto-import into library + auto-add to `SC_<playlist-name>`
   - USB-Sync to CDJ-3000 ready stick
2. **Local Files → Library → USB → Club**
   - Drag-drop / folder picker
   - Folder name becomes the playlist; every file (incl. duplicates) is
     bundled into one coherent playlist
   - Same full analyse + ANLZ + auto-add pipeline as SC
   - USB-Sync end-to-end

### Library

- **Standalone XML mode** — full feature parity with Live: create / rename /
  move / delete / duplicate / reorder, folders, smart playlists with
  Rekordbox-XML-spec conditions (BPM, Key, Genre, Rating, DateAdded, …),
  cues + beatgrid persisted on save
- **Live mode** — direct master.db via pyrekordbox
- DBWrapper routes every CRUD operation to the active mode without API
  duplication

### USB Export

- `PIONEER/rekordbox/exportLibrary.db` via rbox.OneLibrary
- `PIONEER/USBANLZ/<bucket>/<hash>/ANLZ0000.{DAT,EXT,2EX}` per track
- Audio copy under `Contents/<Artist>/<Title>`
- Cover artwork copy
- Mode-agnostic LibrarySource abstraction so Standalone-XML works for export
  the same as Live

### UI

- 4-card XML submode picker (New Empty / Standalone / Import / Defined Path)
- Import Manager with 7-stage live pipeline + per-stage timestamps
- Sticky import progress banner — visible on every screen, click to open
  manager
- Click-to-rate (5 stars) + Pioneer color-tag picker (9 colors) inline in
  the track table
- Tokenized search: `bpm:120-130 key:Am genre:techno year:2024 rating:>3`
- Right-click context menus on tracks (9 actions) and playlists (7 actions)
  — both via React portal + document-level capture-listener so they actually
  work in Tauri WebView2
- Edit-mode toggle removed — everything is always editable
- Playlist drag-reorder works (Tauri main-window `dragDropEnabled: false`)
- Player drag-seek with `track.TotalTime` fallback for chunked streams
- Pane height fills full window when no player is shown

### Tauri / Dev

- Debug build auto-spawns Python backend + Vite if their ports are free —
  direct exe launch behaves like `npm run tauri dev`
- Children killed on `RunEvent::Exit`

### SoundCloud

- Optional **Aggressive Download Mode** (hidden setting) — bypasses the
  default snipped-preview gate. Reveal by tapping the dot under "SoundCloud
  Sync" in Settings 5×. Use only for tracks you have a personal right to.

### Known limitations

- USB-Sync requires `pyrekordbox` (`rbox.OneLibrary`) — bundled with the
  release binary
- Manual Hot-Cue editing is post-MVP (auto-cues from analysis only for now)
- Master.db creation without an existing Rekordbox install is post-MVP

### Build & install

- Windows MSI + NSIS installers via `scripts/local-release.ps1`
- No code-signing — SmartScreen warning on first run is expected
- SHA256SUMS published with each release
