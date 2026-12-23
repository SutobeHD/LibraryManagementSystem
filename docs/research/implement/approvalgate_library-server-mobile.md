---
slug: library-server-mobile
title: Library server for NAS (headless) + phone app as its client
owner: unassigned
created: 2026-12-23
last_updated: 2026-12-23
tags: [server, nas, docker, mobile, pwa, auth, sync, streaming, soundcloud]
related: [mobile-companion-ranking-app, security-mobile-paired-tokens-phase2, own-rekordbox-db-layer]
supersedes: []
superseded_by: []
---

# Library server for NAS (headless) + phone app as its client

> **Caveman+ style.** Fragments, bullets. State = folder + filename prefix. Lifecycle = audit trail. See `../README.md`.
> **One** user gate: `approvalgate_` — read `## Approval Summary` + `## Mockup`, then `/approve` or `/reject`.
> Written interactively with the user (not by the routines): research + plan in one session, checked by an independent review agent.

## Lifecycle

- 2026-12-23 — `research/idea_` — created from chat with the user
- 2026-12-23 — `research/exploring_` — code, web and library measurements collected
- 2026-12-23 — `implement/draftplan_` — plan written; user: "arbeite den Plan bitte weiter aus, aber fangen wir noch nichts an umzusetzen"
- 2026-12-23 — `implement/review_` — handed to independent review
- 2026-12-23 — `implement/approvalgate_` — 15 review findings worked in; waiting for the user

## Original Idea (verbatim — never edit)

"Ich glaube, zur Mobile Companion App müssten wir dann noch eine Server-Version eigentlich quasi von der App bauen, beziehungsweise eine halbe Server, also quasi eine Version, die auf Servern laufen kann und auf PCs, ohne UI, die dann quasi als Backend für die Mobile Companion App dient, weil dann muss ja nicht richtig die normale App die ganze Zeit offen sein."

"Also ich weiß noch nicht, wie gut es ist, wenn quasi das Backend und die App quasi das gleiche sind oder so, aber auf jeden Fall sollten die miteinander kommunizieren, sodass man sich, wenn man beim einen angemeldet ist, auch beim anderen angemeldet ist und so weiter. Da sollte es keine Probleme bitte geben. Ja, der Aufwand ist zwar größer auf dem NAS, aber dafür halt auch cooler."

---

## Prior Art

- **Active:** [exploring_mobile-companion-ranking-app](../research/exploring_mobile-companion-ranking-app.md) — phone PWA against the running desktop sidecar. This doc replaces its backend + these decisions: OQ3 Funnel → Serve; OQ4 `lmsapp://` → normal link; OQ6 sidecar port → own server; OQ7 text only → covers; OQ8 last-write-wins → ask; OQ12 CORS → same origin; OQ14 60 s → 2 min; non-goal audio → goal. Kept: PWA, ranking field list, `@use-gesture/react`, bundle ≤200 KB gz, 44 px targets, no token expiry + revoke.
- **Active:** [inprogress_security-mobile-paired-tokens-phase2](inprogress_security-mobile-paired-tokens-phase2.md) — T1–T3 code reused; open T4–T7 move here (on the server, not the sidecar).
- **Open PR 131** (`exploring_platform-library-ecosystem`): every install = peer with own replica, "no central server". Later vision (roadmap "later"). See OQ1.
- **Shipped:** USB metadata sync (`app/usb_metadata_sync.py`) — baseline three-way compare, plan before write, `master.db` snapshot, set-back on failure. Pattern for the return path.

## Problem

Phone app planned so far needs desktop app open on a PC. Phone use happens when PC is off. Need always-on, UI-less backend at home (NAS) that phone and desktop both log in to, without risking `master.db`.

## Goals / Non-goals

**Goals**
- G1 — rank + listen on phone with PC off
- G2 — phone edits reach Rekordbox library without lost or silently overwritten values
- G3 — pair once: desktop ↔ server, phone by QR; one device list, revoke works everywhere
- G4 — one SoundCloud login shared by desktop + server (step 6)
- G5 — desktop app without server behaves exactly as today
- G6 — same server program also starts on a PC

**Non-goals (v1)**
- Analysis, USB export, downloads or `master.db` on the server
- Playlist editing, waveform, offline mode on phone
- **Changing MyTags on the phone** — shown only. rbox 0.1.7 cannot write them (`app/live_database.py:1533`); comes after `own-rekordbox-db-layer`
- Native iOS/Android app
- Several users / several libraries per server
- Public internet exposure (no port forward, no Funnel)
- Original-quality audio on the server (switch possible later)

## Constraints

- **`master.db`:** only written on the Windows PC, Rekordbox closed (`app/main.py:6721`), under `db_lock()` (`app/database.py:80`). Never shared over network.
- **No single transaction:** rbox commits per call, file tags are written after the library (`app/main.py:3590`). Apply must survive a stop at any point.
- **Cached reads:** `live_database` fills tracks + name maps at load; a failed genre read degrades to an empty map (`_load_metadata_maps`) → snapshot and apply need fresh, strict reads.
- **MyTags:** read-only today, see Non-goals.
- **`app.auth` not importable by the server:** import prints `LMS_TOKEN` and writes the token file. `auth_db` / `pairing_store` only.
- **Sidecar:** loopback bind, 74 GET routes without auth, `require_session` has no scopes → must not be exposed to LAN.
- **`app.main` not usable on NAS:** imports analysis + USB + rbox at top; `requirements.txt` heavy. Server needs own entry + own small requirements.
- **Library size (measured 2026-12-23 on a copy):** 5075 tracks, 214.7 GB. AIFF 2917 / 177.8 GB; m4a 861 / 9.3; mp3 821 / 8.5; WAV 200 / 13.3; FLAC 164 / 5.8; 112 without extension; 132 without file on disk. All tracks have a UUID.
- **Track identity:** rbox `DjmdContent.uuid` + `updated_at` readable (`_rbox.pyi`); not exposed by `live_database._load_tracks` today.
- **Browser formats:** AIFF not in [MDN container list](https://developer.mozilla.org/en-US/docs/Web/Media/Guides/Formats/Containers) nor [Android formats](https://developer.android.com/media/platform/supported-formats); AAC/m4a + MP3 are.
- **Plain HTTP on LAN IP is no [secure context](https://developer.mozilla.org/en-US/docs/Web/Security/Secure_Contexts):** no service worker, no camera in page.
- **Safari storage:** script-writable storage removed after 7 days of Safari use without visiting the site; Home Screen web apps have own counter, deletion "not expected" ([WebKit](https://webkit.org/blog/10218/full-third-party-cookie-blocking-and-more/)).
- **`<audio src>` cannot send an `Authorization` header;** cookie auth forbidden by `coding-rules.md`.
- **SoundCloud:** refresh token single-use, access token ~1 h ([docs](https://developers.soundcloud.com/docs/api)). Two owners of one refresh token = logout.
- **`app/rate_limit.py`** exempts loopback → reverse proxy on loopback would bypass it.

## Dependencies

| Dep | Kind | Version | License | Schicht-A audit needed? | Why |
|---|---|---|---|---|---|
| fastapi, uvicorn, pydantic, platformdirs | py | as in `requirements.txt` | MIT/BSD | no (already pinned) | server runtime |
| requests | py | as in `requirements.txt` | Apache-2.0 | no | SoundCloud refresh, step 6 |
| QR render lib | npm | pin at task T06 | check at T06 | **yes** | QR in desktop settings |
| `@use-gesture/react` | npm | pin at task T12 | check at T12 | **yes** | swipe to next track |
| openssl | system, server image | Debian package | Apache-2.0 | yes | self-signed certificate for desktop ↔ server |
| Docker (Compose) | system, NAS | — | — | no | runtime; user's NAS must support it |
| Tailscale | external, optional | — | — | no | HTTPS + access on the road |

FFmpeg only on the PC (already required). Not in the server image.

## Open Questions

1. Hub or peer model (PR 131)? — **Resolved:** hub now. Runs at the user's home, no cloud, no third party. Uses track UUIDs + edits with base values, so the hub can later become the always-on peer of PR 131. PR 131 wording "no central server" needs one line when both land.
2. Whole sidecar in Docker or own program? — **Resolved:** own program, shared modules (Option B).
3. Which audio lies on the server? — **Resolved:** phone copies made on the PC. Lossless → AAC 256 kbit/s; MP3 + AAC unchanged stream.
4. How do phone edits reach `master.db`? — **Resolved:** queue on server, PC pulls + applies, conflict → user decides.
5. How does the player authenticate? — **Resolved in plan, rule change needed:** short-lived stream ticket in URL. Part of the approval.
6. Who owns the SoundCloud login? — **Resolved:** server once connected; otherwise desktop as today.
7. Does a second SoundCloud login invalidate the first? — **Open**, not documented. Tested in T17 before any SC code. Plan works either way: only one owner at a time.
8. Does the real iPhone play the copies, seek, continue with locked screen? — **Open**, device check in T10. Locked-screen playback not promised (many WebKit bugs, e.g. 198277, 243258).
9. NAS model, free space, Docker? — **Open, user.** Needed before T03 is tested on the NAS, not for approval. T01–T02 can run on the PC.
10. Do Safari and the Home Screen app share the stored login? — **Open**, WebKit pages do not say. Plan assumes "no": the Home Screen app offers code entry too.

## Research Plan

Done in this session: codebase (routes, auth, SC, ranking view, USB metadata sync), library measurement on a copy, web (SoundCloud, formats, secure context, Tailscale Serve, WebKit storage).

## Idea Verification

### 2026-12-23 — PASS
- Covers both quotes: UI-less server, NAS + PC, separate from app, shared login. Audio and conflict prompt were agreed in the same chat.

---

## Findings / Investigation

### 2026-12-23 — Slim server is feasible
- **Codebase:** `app/auth_db.py`, `app/pairing_store.py`, `app/rate_limit.py` import only stdlib + platformdirs + fastapi. `app/soundcloud_auth.py` needs `requests` + `soundcloud_api`, stores in OS keyring (absent in a container).
- **Synthesis:** pairing/auth reusable as is plus scope column. SC store needs a second backend (file).
- **Confidence:** high (imports read; container start not tried).

### 2026-12-23 — Size of phone copies
- **Calculation, not measured:** AIFF/WAV assumed 16 bit/44.1 kHz (1411 kbit/s) → 191 GB × 256/1411 ≈ 35 GB; FLAC ≈ 2 GB; MP3 + m4a unchanged ≈ 18 GB. **Total ≈ 55 GB**, less if files are 24 bit.
- **Synthesis:** quarter of the original size, fits most NAS, smaller first upload, no conversion load on NAS.
- **Confidence:** medium. T08 prints the real sum before upload.

### 2026-12-23 — Tag write-back would re-upload audio
- **Codebase:** track edit writes file tags after the library (`app/main.py:3590`) → size/mtime change without audio change.
- **Synthesis:** size/mtime only as a hint; on change compare hash of the audio stream (FFmpeg `-map 0:a -c copy -f hash`); upload only when it differs. Copies carry no tags or cover.
- **Confidence:** high.

### 2026-12-23 — Return path has a precedent
- **Codebase:** `usb_metadata_sync._snapshot` / `_write_pc` = backup, lock, write, set back. Differs in one point: newest-wins there, ask here.
- **Confidence:** high.

### 2026-12-23 — Remote access
- **Web:** [Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve) = tailnet only, HTTPS certificate must be enabled; [Docker guide](https://tailscale.com/docs/solutions/host-private-server-docker). Synology specifics not found.
- **Confidence:** medium until tried on the NAS.

## Adversarial Findings

### 2026-12-23
- **PC still needed:** new tracks + edits only move while the desktop app runs. Phone shows "library as of …" + number of waiting edits. Must be said in the approval text.
- **Old backup restored on PC:** applied phone edits vanish from `master.db`. Server keeps edit history; no automatic replay. Accepted.
- **Other library connected by mistake:** would replace the server copy. Library ID + track-overlap check, user confirms.
- **Phone open for hours with old values:** base = value the phone displayed → shows up as conflict, not overwrite.
- **NAS disk full mid-upload:** temp file + atomic rename; free-space check before start.

## Citation Quality

### 2026-12-23 — see `## Review`
- Checked by the independent review agent.

## Research Verification

### 2026-12-23 — see `## Review`
- OQ7–OQ10 open by nature (device, account, NAS); each has a task that settles it before dependent code.

## Options Considered

### Option A — today's sidecar in Docker on the NAS
- Sketch: fix `Dockerfile.backend`, open bind, mount `master.db`
- Pros: every feature at once
- Cons: `master.db` over network share = corruption risk; ungated read routes; rbox/analysis stack on NAS; Windows-only paths
- Effort: M, then endless
- Risk: high
- Prior-art match: `docker-deploy`

### Option B — own small server, shared modules, PC stays sole writer
- Sketch: `app/server/` with own entry + requirements; PC pushes copy, pulls edits
- Pros: `master.db` untouched by network; small attack surface; light on NAS; each program works alone
- Cons: sync code; library only as fresh as last PC run
- Effort: L
- Risk: medium (return path), low elsewhere
- Prior-art match: USB metadata sync pattern

### Option C — full peer sync (PR 131)
- Sketch: every device own replica + operation log
- Pros: most powerful, offline phone
- Cons: XL, needs own library model first
- Effort: XL
- Risk: high
- Prior-art match: `platform-library-ecosystem`

## Recommendation

**Option B.** Only option that keeps `master.db` safe and still works with PC off. Steps 1–4 are useful alone and cannot touch `master.db`; the risky part (return path) comes last and is tested on a copy first. Path to Option C stays open (UUIDs, base values).

---

## Implementation Plan

### Scope
- **In:** server program, Docker image, pairing, one-way library + audio push, phone app (ranking + listening), return path with conflicts, shared SC login, Tailscale recipe.
- **Out:** see Non-goals.

### Architecture

```text
 PC (Windows)                          NAS (Docker)                     Phone
 Desktop app + sidecar :8000   HTTPS   lms-server                HTTP*  Browser / Home Screen app
 sole writer of master.db    ───────►  library copy, audio copies ◄───── ranking + player
                             pull/ack  edit queue, device list
                                       (step 6: SoundCloud login)
 * home network; HTTPS via Tailscale
```

- Every connection starts at desktop or phone. Server never calls the PC.
- Sidecar stays on loopback. No phone ever talks to it.
- Ports: 8420 HTTP (phone, page + API), 8421 HTTPS (desktop). Desktop routes answer on 8421 only.
- 8421 certificate: self-signed, created at first start, kept in the data volume. Desktop pins it at pairing; changed certificate = refuse + message.

### Server data (`/data` volume)

| File | Content |
|---|---|
| `auth.db` | devices: ID, token hash, name, scope `desktop`/`phone`, last seen, revoked; open pairing codes: hash, scope, expiry (survive a restart, shared with the CLI process) |
| `snapshots/<n>.db` | library copy: tracks, playlists, artists/labels/albums, genres, MyTags, color names. Swapped atomically, last 3 kept |
| `edits.db` | phone edits, state, conflicts, history. Never touched by a snapshot |
| `audio/<uuid>.<ext>`, `art/<hash>.jpg` | phone copies, 400 px covers |
| `secrets/` (0600) | TLS key, SC refresh token (step 6) |

### Sync PC → server
1. Desktop builds the full snapshot (JSON, gzip), key = track UUID, plus library ID and list of audio stream hashes. No delta protocol: full set is a few MB. Only in live mode; built under `db_lock()` from fresh strict reads; any failed table read or unresolved genre ID → abort, nothing sent.
   - Carries a rising sequence number + IDs of all phone edits finished at that moment (from the PC journal). Server rejects a lower number.
2. Server checks schema version + library ID, writes new snapshot, switches pointer, returns missing audio/covers + tracks gone.
3. Desktop makes missing copies one by one (FFmpeg, low priority), uploads in resumable chunks; server verifies SHA-256, then renames into place.
4. Triggers: app start, library change (debounced 60 s), button "Sync now". Local file paths are not sent.
5. Audio of removed tracks deleted only after 7 days and never when a snapshot lost >20 % of tracks without user confirmation.

### Edits phone → PC
1. Phone sends per track: edit ID (random), track UUID, per field `{base, new}`. Fields: Rating, ColorID, Comment, Genre. MyTags shown only.
2. Server stores, answers, shows the new value at once (overlay over the snapshot). Same edit ID twice = one edit. Phone goes to the next track only after the answer; on failure stays on the track, input kept.
3. Desktop pulls open edits in order at app start, every 5 min and via button. Library live + Rekordbox closed, else wait and show the count.
4. **Journal on the PC** (own SQLite file, never in `master.db`): one row per edit ID + field: `intent` (old value, new value) before the write → `library_done` → `tags_done`, or `conflict` / `failed`. Checked first:

| Journal | Action |
|---|---|
| finished | report the result again, write nothing (lost answer; PC may have changed the field since) |
| `library_done` | retry file tags only, if library value still = `new` |
| `intent` | `cur == new` → continue with file tags; `cur == old` → write; else conflict |
| no row | table below |

5. Per field, `cur` = value read fresh from `master.db` inside the lock, not from the cache:

| Case | Action |
|---|---|
| `cur == new` | done |
| `cur == base` | write `new` |
| else | conflict, nothing written, user picks PC or phone value |

6. One shared normaliser for `base`, `cur`, `new`: rating 0–5, comment NULL = `""`, genre by name, no genre = `""`. Any failed read → stop the run, write nothing.
7. Later edits on a field with an open conflict join that conflict. On saving the user's choice: `cur` must still equal the PC value shown, else the dialog refreshes.
8. Backup set before the first write of a day, own marker `.phonesyncbak-`: newest 7 days kept, plus the very first set permanently. Extra set before the user resolves conflicts.
9. Write through the same function as the desktop editor (library, then file tags), `db_lock()` per track.
10. Result per edit back to the server: `applied` / `conflict` / `failed` + reason. Overlay for an edit ends only when a snapshot lists its ID.
11. Track gone from the library → `failed`, listed on the PC, never dropped silently. File-tag failure → library value stays, retry, then shown.

### Login + devices
1. First desktop code: server writes code + certificate fingerprint to `/data/pairing.txt` when no desktop is paired; 24 h, one use, deleted after use; owner = user ID set in the compose file, so the NAS file browser can open it. Or on demand: `docker exec … python -m app.server pair` (terminal only). Never in the log.
2. Desktop settings → "Server": address + code + fingerprint in one pasted line. Desktop checks the certificate **before** sending the code, then pins it, stores the desktop token (OS keyring).
3. "Connect phone": desktop asks server for a phone code, shows QR `<phone address>/#pair=<code>`, valid 2 min, renews itself while the dialog is open. Code sits after `#` → never sent in the request line. Page posts it, gets the phone token.
   - Code is bound to its scope: desktop codes accepted on 8421 only, phone codes give `phone` only.
   - Phone address = one setting. Browser login belongs to one address → switching from home address to Tailscale means scanning once more. Settings page says so; recommended: decide before pairing the phone.
4. Same code typeable in the page → covers Home Screen app (OQ10) and devices without camera.
5. Device list + revoke in desktop settings, stored on the server. Every request, stream chunks included, checks the device row → revoke works at once, also from the CLI process. Last desktop cannot revoke itself without a warning.
6. Scope `phone`: read library, stream, send edits, see own device. Scope `desktop`: sync, devices, SC. No route without auth except health, page files, `pair/complete`.

### Player
- `POST /api/stream-tickets {track}` (Bearer) → random ticket, bound to device + track, 1 h, memory only. `<audio src="/api/stream/<ticket>">` with Range. Expired/restarted → page fetches a new ticket, continues at the position.
- Needs two amendments in `coding-rules.md`: (1) ticket allowed for `GET /api/stream/` only; never a device token in a URL; ticket masked in access logs. (2) The server uses its own scope dependency instead of `require_session`, same rule: no mutating route without it.
- Covers loaded by `fetch` with Bearer → no ticket.

### SoundCloud (step 6)
0. First: all direct `sc_token` keyring readers in `app/main.py` go through one accessor; otherwise deleting the desktop copy breaks them.
1. Login window stays in the desktop app (redirect `127.0.0.1:5001`). When a server is connected, desktop hands the refresh token over (8421 only), server confirms storage, desktop deletes its copy.
2. Desktop asks server for the current access token; server alone refreshes (single flight, new token saved before use).
3. Logout anywhere = logout for all. Phone shows only the state in v1.
4. Server unreachable: last access token until it expires, then message + "log in separately on this PC". Separate login stays separate until the user joins them again.
5. Server needs the user's SC client ID/secret as container settings.

### Step-by-step
1. **Server skeleton** — T01–T03
2. **Login** — T04–T06
3. **Library + audio to the server** — T07–T09
4. **Phone app** — T10–T13 → usable for listening; ratings wait on the server until step 5
5. **Edits back** — T14–T16
6. **Shared SoundCloud login** — T17–T18
   (MyTags on the phone: own follow-up after `own-rekordbox-db-layer`)
7. **On the road** — T19

### Files touched
- `app/server/` (new) — entry, routes, stores
- `requirements-server.txt`, `Dockerfile.server`, `docker-compose.server.yml` (new)
- `app/auth_db.py`, `app/pairing_store.py`, `app/rate_limit.py` (edit) — scope, path, proxy-safe client address
- `app/server_link/` (new) — desktop side: client, snapshot builder, copies, apply
- `app/main.py` (edit) — desktop routes `/api/server-link/*`, all `require_session`
- `app/auth.py` + `tests/test_require_session.py` (edit) — paired tokens out of the sidecar
- `app/live_database.py` (edit) — expose UUID, strict fresh read of a track
- `app/soundcloud_auth.py` (edit, step 6) — file store, remote owner
- `frontend/src/mobile/` + second Vite entry (new); settings page "Server" (new)
- `Dockerfile.backend`, old compose — unusable today; removal is a separate decision
- `docs/SECURITY.md`, `docs/architecture.md`, `.claude/rules/coding-rules.md`

### Testing
- Everything runs against a library **copy**. Return path meets the real library only after the user agrees to that run.

### Risks & rollback
- Desktop: feature inert until a server is paired; "Disconnect" returns to today's state (SC token handed back first; server dead → log in to SoundCloud again on the PC).
- Server: delete container + volume. No original lies there.
- Return path: daily `.phonesyncbak-` backup + off switch "Apply phone edits".

## Threat Model

### Assets
- `master.db` integrity; device tokens; SC refresh token; audio copies

### Trust boundaries
- Phone → server: untrusted input, scope `phone`
- Server → desktop: edits are data; desktop validates field names, ranges, UUIDs itself. A taken-over server can change only the four edit fields, never paths or files
- Home network: not trusted for desktop traffic (TLS + pin); accepted for phone HTTP

### Threats (STRIDE-light)
| ID | Threat | Mitigation in plan | Test covers |
|---|---|---|---|
| S1 | Unknown device reads library/audio | Auth on every route by default; allowlist of three | P1 |
| S2 | Phone token used for sync/devices/SC | Scopes; desktop routes only on 8421 | P2 |
| S3 | Pairing code guessed or reused | 64 bit, one use, 2 min, rate limit without loopback exemption | P3 |
| S4 | Phone token read on home Wi-Fi (HTTP) | Narrow scope, revoke, Tailscale HTTPS option | residual |
| S5 | Desktop token / SC token intercepted | TLS, fingerprint checked at pairing, then pinned | P4 |
| S6 | Path traversal in upload/stream | Names built from validated UUID/hash only | P5 |
| S7 | Ticket or code leaks via log/referrer | Fragment, masked log, `Referrer-Policy: no-referrer` | P6 |
| S8 | Script injection through track text steals token | React escaping, CSP `script-src 'self'` | J3 |
| S9 | Bad edit damages library | Validation, journal, base compare, backup, lock | P9–P12, P16 |
| S10 | Disk filled by upload | Desktop scope only, declared size, free-space check | P7 |
| S11 | Malicious website calls server via browser | No cookies, no CORS headers, Host check | P1 |

### Residual risk
- Phone over HTTP at home: someone in the same Wi-Fi could read the phone token, then read the library, stream, and queue edits. No access to desktop or SC.  SC token readable for whoever has admin rights on the NAS.

## Migration Path

### Before → After
- `master.db`: no schema change. Desktop settings: new optional block `server_link`.
- `auth.db`: new column `scope`; existing rows (none issued so far, no route creates them) → `phone`.
- Sidecar stops accepting paired tokens (T04): unused today, avoids full-power phone tokens.

### Backfill / forward-compat
- Protocol number in every sync call; mismatch → clear message "update server/app", nothing written.
- Server databases carry a schema number; newer server migrates on start after copying the file.
- Rollback: disconnect; old desktop version ignores the settings block.

### User-visible behavior during migration
- First audio sync takes hours (≈3300 conversions + ≈55 GB upload); runs in background, pausable, resumes. Phone usable meanwhile; tracks without audio marked.

## Performance Budget

| Path | Budget | Measured today | Source |
|---|---|---|---|
| Server RAM idle / 5k tracks | ≤150 / ≤250 MB | untested | T03 on NAS |
| `GET` playlist, 500 tracks | p95 ≤300 ms on NAS | untested | T09 |
| Tap play → sound, home Wi-Fi | ≤1 s | untested | T10 on phone |
| Save edit → next track | ≤300 ms | untested | T13 |
| Snapshot build + send, 5075 tracks | ≤20 s, UI not blocked | untested | T07 |
| Phone page first load | ≤200 KB gz | — | build check T10 |
| Apply 100 edits | ≤60 s | untested | T15 |

### Worst-case scenario
- 20k tracks, 1000 waiting edits, weak NAS CPU. List pages of 200, SQLite indexes, no conversion on NAS. Apply in portions, lock released between tracks.

## API / UX Surface

### Server (new, separate program)
- Open: `GET /api/health`, `POST /api/pair/complete`, page files
- `phone`: `GET /api/library/{playlists|artists|labels|albums|genres|mytags}`, `GET /api/library/tracks?source=…`, `GET /api/art/{hash}`, `POST /api/stream-tickets`, `POST /api/edits`, `GET /api/status`
- Ticket: `GET /api/stream/{ticket}`
- `desktop` (8421): `POST /api/pair/start`, `GET|DELETE /api/devices`, `/api/sync/{snapshot,audio,art,edits,results}`, step 6 `/api/soundcloud/{handover,access-token,logout}`

### Backend (sidecar)
- New `/api/server-link/{status,connect,disconnect,sync,phone-code,devices,conflicts}` — `require_session`; apply under `db_lock()`

### Frontend (React)
- Settings → "Server": connect, state, sync now, phone QR, devices, apply switch
- Conflict dialog: per field PC value / phone value, "all PC", "all phone"
- Phone app: pairing, source list, ranking, status

### Tauri (Rust commands)
- None planned

### CLI / logs
- `python -m app.server [pair|devices|revoke]`

## Telemetry

- Logs: `op=snapshot_in tracks= ms=`, `op=audio_in bytes=`, `op=edits_apply applied= conflict= failed=`. Never token, code, ticket, comment text.
- `GET /api/health`: version, protocol, OK. Details only with auth.
- Visible: desktop "last sync, waiting edits, conflicts"; phone "library as of …, n edits waiting for the PC".

## Test Plan

| ID | Layer | Test file | Case | Covers |
|---|---|---|---|---|
| P1 | py | `tests/server/test_auth_default.py` | every registered route rejects missing token except allowlist; no CORS headers; foreign Host refused | S1, S11 |
| P2 | py | `tests/server/test_scopes.py` | phone token on each desktop route → 403; desktop route on 8420 → 404 | S2 |
| P3 | py | `tests/server/test_pairing.py` | reuse, expiry, restart keeps code, desktop code on 8420 refused, flood from loopback proxy, revoke from other process stops a running stream | S3, step 2 |
| P4 | py | `tests/server_link/test_tls_pin.py` | wrong fingerprint at first pairing → code not sent; other certificate later → token not sent | S5 |
| P5 | py | `tests/server/test_paths.py` | `..`, absolute, foreign UUID | S6 |
| P6 | py | `tests/server/test_log_redaction.py` | token/code/ticket absent from logs | S7 |
| P7 | py | `tests/server/test_upload.py` | resume, wrong hash, disk full, cut connection | S10, step 3 |
| P8 | py | `tests/server_link/test_snapshot.py` | round trip on library copy; tag-only file change → no upload; other library → confirm; >20 % loss → confirm | step 3 |
| P9 | py | `tests/server_link/test_apply_cases.py` | full case table incl. chain of edits, NULL/empty comment, cleared genre, failed genre read, deleted track, PC value changed while dialog open | S9, step 5 |
| P10 | py | `tests/server_link/test_apply_crash.py` | stop after each journal step; lost answer + PC changes the value back → PC value stays; tag step retried | S9 |
| P11 | py | `tests/server_link/test_apply_guards.py` | Rekordbox running, not live, bad values → nothing written | S9 |
| P12 | integration | `tests/server_link/test_roundtrip_copy.py` | copy → server → edit → apply → read back with pyrekordbox; all other rows unchanged | S9, G2 |
| P16 | py | `tests/server_link/test_snapshot_order.py` | snapshot built before, sent after an apply → overlay stays; lower number refused; backup keeps first set + 7 days | S9, step 5 |
| P13 | py | `tests/server/test_soundcloud_owner.py` | parallel requests = one refresh; handover fails midway → login survives | step 6 |
| P14 | ci | server image build + health check; import check: no heavy module, no `app.auth` | step 1 |
| P15 | py | `tests/server_link/test_unpaired.py` | without server: no calls, SC + editing as before | G5 |
| J1 | js | `frontend/src/mobile/*.test.js` | save failure keeps track + input | step 4 |
| J2 | js | same | ticket renewal keeps position | step 4 |
| J3 | js | same | markup in title/comment shown as text; CSP header present | S8 |
| D1 | device | checklist in Implementation Log | iPhone + (if present) Android: play, seek, lock screen, Home Screen login | OQ8, OQ10 |
| D2 | device | same | budgets on the real NAS and phone | Perf table |

## Task Queue

- [ ] T01 Server package with health route, settings, auth-by-default + slim `requirements-server.txt` — Step 1, P1, P14
- [ ] T02 `Dockerfile.server` + compose file, non-root, `/data` volume; CI build — Step 1, P14
- [ ] T03 Install guide + trial on the user's NAS (needs OQ9) — Step 1, D2
- [ ] T04 Device store: scope, path, stored codes; sidecar (`app/auth.py`) no longer accepts paired tokens; rate limit proxy-safe — Step 2, P2, P3
- [ ] T05 Second port with own certificate; `pair` commands; pairing + device routes — Step 2, P2–P4, P6
- [ ] T06 Desktop settings "Server": connect, phone QR, device list, revoke — Step 2, P4, P15
- [ ] T07 UUID + strict reads; snapshot build + receive with sequence number — Step 3, P8, P16
- [ ] T08 Phone copies + covers: size estimate, conversion, resumable upload — Step 3, P5, P7, P8
- [ ] T09 Read routes on the server — Step 3, P1, D2
- [ ] T10 Phone page: pairing, one track, ticket player; **device check first** — Step 4, J2, J3, D1
- [ ] T11 Phone: source list + track list — Step 4, D2
- [ ] T12 Phone: ranking screen, read-only values, swipe — Step 4, D1
- [ ] T13 Edit queue + overlay on server; saving on phone (edits wait, not applied yet) — Step 4, P9 (server part), J1
- [ ] T14 Journal + apply engine on the PC, copy only, no switch in the app yet — Step 5, P9–P12, P16
- [ ] T15 Conflict dialog — Step 5, P9
- [ ] T16 Settings switch, automatic run, result messages; first real-library run only with the user's OK — Step 5, P11, P12
- [ ] T17 SoundCloud: test second login (OQ7), file store, sole refresh on server — Step 6, P13
- [ ] T18 One accessor for all `sc_token` readers, then desktop uses server login; handover, logout, fallback — Step 6, P13, P15
- [ ] T19 Tailscale recipe, tried on the NAS — Step 7, D2

## Review

### 2026-12-23 — independent review agent: 15 findings, all worked in
- Main corrections: MyTags display-only (no writer exists); PC journal against silent overwrite after a lost answer; fresh strict reads; daily backups instead of 5 per 25 min; numbered snapshots; stored + scope-bound pairing codes; certificate fingerprint at first pairing; conflict dialog before automatic run; second scan when switching to Tailscale; SC readers behind one accessor.
- Re-checked by the author in code: MyTag writer, metadata maps, backup pruning, `app.auth` import effects, `sc_token` readers.
- Reviewer confirmed: size arithmetic, other `file:line` claims, scope of auth on today's routes.
- Not verified by anyone: container on the user's NAS, iPhone behaviour, FFmpeg stream hash after tag change, SC second login. Each has a task (T03, T10, T08, T17). Web claims read by the author only, not re-checked by the reviewer.

- [x] Every goal has a step and a test
- [x] Every threat has a test or is listed as residual risk
- [x] No task needs a later task
- [x] No `master.db` write before T14, none on the real library before T16 + user's OK

## Approval Summary

- **What it does:** A small server program without a window runs on your NAS. Your phone connects to it, so you can listen to tracks and rate them while the PC is off. The desktop app stays a separate program and is the only one that writes to your Rekordbox library.
- **What you'll notice:** a settings page "Server" with a QR code for the phone and a list of all connected devices; a phone page with playlists, covers, player, stars, color, comment and genre. Your phone ratings go into Rekordbox while the desktop app is open and Rekordbox is closed, with a backup first. If both sides changed the same field, the app asks. Later: one SoundCloud login for both.
- **Limits:** MyTags are only shown on the phone for now. New tracks and ratings move only while the desktop app runs. The server holds smaller listening copies (about 55 GB, estimated); the first upload takes hours. The NAS must support Docker. If you restore an old library backup, phone ratings applied after it are gone.
- **Security:** at home the phone connection is unencrypted; someone in your Wi-Fi could read the phone's login, see and play the library, and send ratings. Tailscale avoids this. The audio player needs a small exception to the project's login rule.
- **Scope:** 19 tasks, effort L, risk medium. Ratings reach Rekordbox only with step 5 of 7.
- **Rollback:** disconnect the server and delete it on the NAS; the desktop app works as today.

## Mockup

### UI — mockup file
- `docs/research/mockups/library-server-mobile.html` — phone: connect, playlists, ranking with player, waiting edits; desktop: settings page "Server" with QR + devices, conflict dialog.

---

> ⛔ APPROVAL GATE — user `/approve` (→ `accepted_`) or `/reject "<reason>"` (→ `rework_`). The single sign-off: read `## Approval Summary` + `## Mockup`. After approval, nothing is re-researched.
> ↓ Stage 4 — `inprogress_`. One Task Queue item per branch + PR.

## PR Log

| Task | Branch | PR | CI | Std Rev | Sec Rev | Test Cov | Doc Sync | Merged |
|---|---|---|---|---|---|---|---|---|

## Implementation Log

None yet.

---

## Decision / Outcome

**Result**: open

**Docs updated** (required for `implemented_`):
- [ ] `docs/architecture.md`
- [ ] `docs/FILE_MAP.md`
- [ ] `docs/backend-index.md`
- [ ] `docs/frontend-index.md`
- [ ] `docs/SECURITY.md` + ticket rule in `.claude/rules/coding-rules.md`
- [ ] Changelog fragment `changelog.d/library-server-mobile.md`

## Links

- Code: `app/auth_db.py`, `app/pairing_store.py`, `app/usb_metadata_sync.py`, `app/main.py:3590`, `app/main.py:6721`
- External docs: linked in place
- Related research: mobile-companion-ranking-app, security-mobile-paired-tokens-phase2, platform-library-ecosystem (PR 131)
