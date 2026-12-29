# E2E Interaction Workflows

Two channels for driving the app like a real user.

| Channel | Drives | Native APIs work? | Best for |
|---|---|---|---|
| **A — Web Preview** (`mcp__Claude_Preview__*`) | Vite dev server in headless browser | No (Tauri shims absent) | UI / state / `axios` calls / FastAPI integration |
| **B — Tauri WebDriver** (`tauri-driver` + `msedgedriver`) | Real Tauri WebView2 window | Yes (full `@tauri-apps/*` works) | Native dialogs, OAuth, file FS, audio engine |

---

## A — Web Preview (fast, no build)

### One-time setup
`.claude/launch.json` already configures two named servers:

| Name | Cmd | Port |
|---|---|---|
| `backend` | `python -m app.main` | 8000 |
| `frontend` | `npm run dev --prefix frontend` | 5173 |

### Driving the UI
From a Claude turn:

```text
preview_start("backend")              # FastAPI :8000
preview_start("frontend")             # Vite :5173
preview_screenshot(<frontend_id>)     # check layout
preview_console_logs(<frontend_id>)   # runtime errors
preview_click(<frontend_id>, "text=Rekordbox Live")
preview_fill(<frontend_id>, "input[name=search]", "deadmau5")
preview_eval(<frontend_id>, "window.location.pathname")
```

### Limits
- `window.__TAURI__` is **undefined** → `invoke()`, `dialog.open()`, `fs.writeBinaryFile()` all throw.
- Components that branch on `isTauri()` will take the fallback path (usually a browser file picker or a console warning).
- Native OS dialogs cannot be tested here — use channel B.

---

## B — Tauri WebDriver (real native window)

### One-time setup (done)
- `tauri-driver` installed → `%USERPROFILE%\.cargo\bin\tauri-driver.exe` (`cargo install tauri-driver --locked`)
- `msedgedriver` v147.0.3912.98 → `%USERPROFILE%\.tauri-webdriver\msedgedriver.exe` (matches installed WebView2 runtime)
- E2E project scaffolded under `tests/e2e/`

### Required: build the app once
```powershell
npm run tauri build           # produces src-tauri/target/release/Music Library Manager.exe
```
Re-build whenever Rust/Tauri code changes. Frontend-only changes don't require a rebuild — but the WebView **does** load the bundled `frontend/dist`, not the dev server, so you must run `npm run build` (or full `tauri build`) for React changes to show up.

### Driving the app
Two terminals.

**Terminal 1 — driver (keep running):**
```powershell
npm run e2e:driver
# Equivalent to: tauri-driver --port 4444 --native-driver <msedgedriver path>
```

**Terminal 2 — tests:**
```powershell
npm run e2e:install     # once: installs mocha + selenium-webdriver
npm run e2e:test        # runs tests/e2e/smoke.test.js
```

The smoke test connects to `http://127.0.0.1:4444`, asks the driver to launch the app via the `tauri:options.application` capability, and drives it via standard Selenium 4 APIs.

### Selenium cheatsheet (inside tests)
```javascript
import { By, until } from "selenium-webdriver";

await driver.findElement(By.css("button.primary")).click();
await driver.findElement(By.xpath("//*[contains(text(),'Rekordbox Live')]")).click();
await driver.findElement(By.css("input[name=query]")).sendKeys("phonk");
await driver.wait(until.elementLocated(By.css(".track-row")), 10_000);
await driver.executeScript("return window.localStorage.getItem('app-state')");
```

### Known caveats
- Native OS dialogs (`@tauri-apps/plugin-dialog`) bypass the WebView, so WebDriver cannot click them. Mock or stub the dialog plugin in test mode — see Tauri docs "WebDriver Mock Mode".
- The splash window (`label: "splashscreen"`) flashes briefly. The driver attaches to the first window — typically the main one once it becomes visible. If a test races the splash, add `await driver.wait(...)` on a main-window-only selector.

---

## Backend on a copy of the library

A test run needs `APPDATA` **and** `LMS_DATA_DIR`, and `TMPDIR` next to a running app. On Windows the app's own data folder does not follow `APPDATA` / `LOCALAPPDATA`: with those alone the run overwrites the session token of the running app and writes into its databases.

What Windows answers without `LMS_DATA_DIR` (measured, `platformdirs` 4.2.2):

| Set for the process | App's data folder |
|---|---|
| only `APPDATA` / `LOCALAPPDATA` | the real one |
| `USERPROFILE`, a folder that contains `AppData/Local` | `AppData/Local/MusicLibraryManager` below it |
| `USERPROFILE`, a folder without `AppData/Local` | a relative path, that is the working directory: the backend refuses to start |

Use `LMS_DATA_DIR`: it does not depend on any of this. pytest needs nothing, `tests/conftest.py` sets it for the tests and their child processes.

| Variable | Moves |
|---|---|
| `LMS_DATA_DIR` (absolute, created when missing) | `.session-token`, `auth.db`, `artists.db`, `metadata_fixer_log.db`, `quality_audit.db` (`LMS_QUALITY_DB` wins), `track_edits.db`, `track_vectors.db` (`LMS_TRACK_VECTORS_DB` wins), `Cache/anlz/`; also `fingerprints.db`, `covers/`, `edit-projects/`, `numba/`, which follow `APPDATA` without it |
| `APPDATA` (the copy: holds `Pioneer/` and `MusicLibraryManager/`) | Rekordbox folders (`master.db`, `share/`, ANLZ), `MusicLibraryManager/format-swap-backups/`, `MusicLibraryManager/tag-write-backups/`, `LibraryManagementSystem/rekordbox` |
| `TMPDIR` (must exist, else Python takes the next temp folder) | Python's temp folder, asked before `TEMP` / `TMP` on every system. At start the backend deletes every `rbpro_sc_*` file in it: in the shared folder that can be a SoundCloud download the running app has not moved yet |

From a worktree, in Git Bash (`npm run dev` needs the same `LMS_DATA_DIR`, Vite reads the token file):

```bash
C="$(pwd -W)/tmp/copy"   # tmp/copy/Pioneer/rekordbox/master.db, share/, ...
mkdir -p "$C/temp"
APPDATA="$C" LMS_DATA_DIR="$C/MusicLibraryManager" TMPDIR="$C/temp" python -m app.main
```

A relative or empty value, a file, or a folder that cannot be created or written to stops the start (also a trailing space, which cmd adds with `set LMS_DATA_DIR=C:\x && ...`); so does a default folder that is not absolute, with an error that names `LMS_DATA_DIR`. Set the variable in the shell, not in `.env`: that file is read after the token has been written.

Only a start writes `.session-token`: a script that imports `app.auth` or `app.main` leaves the file alone, an own start script gets it through the lifespan of the app.

**None of the three moves these:**
- Files in the working directory: `settings.json`, `metadata_mappings.json`, `usb_profiles.json`, `app_data.json`, `usb_sync.log`, `logs/`, `exports/`, `temp_uploads/`, `music/` (with `download_registry.db`), `app_data/track_vectors.db`, `PRJ/`, `rekordbox.xml`. Start from a worktree, not from the checkout the real app runs in.
- `~/.cache/rb_editor_pro/` (analysis, waveform and popularity caches). Set `USERPROFILE` (Linux/macOS: `HOME`) too if it must stay untouched.
- `~/Music/LMS Import Originals` (import with "backup originals"): change `import_backup_dir` in the settings.
- The OS keyring (SoundCloud login), and the audio files themselves: a copied `master.db` still names the real ones. Set `write_tags_to_files=false` before editing metadata.
- Tauri debug build: `src-tauri/src/main.rs` reads the token from the default folder when it did not start the backend itself.

---

## Picking a channel

```
question: needs a native dialog / file picker / OAuth callback?
  ├── yes → channel B (tauri-driver)
  └── no  → channel A (preview)  ← cheaper, faster, no build step
```
