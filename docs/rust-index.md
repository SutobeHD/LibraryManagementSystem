# src-tauri/ INDEX — Rust/Tauri Desktop Wrapper

> Module and command map for the Rust backend. Update when adding commands or modules.
> Last updated: 2026-04-06

---

## Entry Points

| File | Purpose |
|------|---------|
| `src-tauri/src/main.rs` | App initialization, splashscreen lifecycle, top-level Tauri commands: `close_splashscreen`, `login_to_soundcloud`, `export_to_soundcloud`. Registers `AudioCommandState` with `.manage()` |
| `src-tauri/src/soundcloud_client.rs` | SoundCloud OAuth 2.1 + PKCE implementation. `Track` + `ScTokenSet` structs. Functions: `get_auth_url()`, `callback_port()`, `bind_callback_listener()`, `accept_callback()`, `exchange_code_for_token()` |

---

## Audio Module (`src-tauri/src/audio/`)

| File | Struct / Key Items | Key Responsibilities |
|------|-------------------|----------------------|
| `audio/mod.rs` | Module re-exports | Aggregates all audio submodules for `main.rs` |
| `audio/engine.rs` | `AudioEngine`, `AudioController` | Memory-mapped file loading (memmap2, zero-copy). Symphonia codec support: MP3, FLAC, WAV, ALAC, ISOMP4. Decoder abstraction over format readers |
| `audio/playback.rs` | `PlaybackEngine` | CPAL device-agnostic audio output stream. ringbuf lock-free producer/consumer sample queue. Stream init + error recovery (`StreamError::DeviceNotAvailable`). The `cpal::Stream` (`!Send` on Windows) is confined to a dedicated audio thread — built, played and dropped inside that thread — so `PlaybackEngine` is `Send + Sync` via the auto-derived bounds without any `unsafe impl`. Control crosses the boundary via `Arc<AtomicBool>` flags (`is_playing`, `shutdown`); init success/failure comes back through a one-shot `mpsc` channel. |
| `audio/commands.rs` | `AudioCommandState`, Tauri IPC handlers | `load_audio`, `get_3band_waveform`, `start_project_export` — all return `Result<T, String>`. Owns `Arc<Mutex<AudioEngine>>` and `Arc<Mutex<PlaybackEngine>>` |
| `audio/analysis.rs` | `compute_waveform()`, `estimate_bpm()`, `detect_key()`, `hz_to_bin()` | RustFFT-based waveform computation. 3-band frequency split with **Hz-based band boundaries** (20-250-4000-20000 Hz, sample-rate-correct via `hz_to_bin()` — previously hardcoded bin indices broke at non-44.1k sample rates). BPM tempo detection. **`detect_key()` implements Krumhansl-Schmuckler pitch-class-profile correlation** over 4096-sample Hann-windowed FFT frames (50% hop, 65 Hz–5 kHz range): builds a 12-bin chromagram, L2-normalises, Pearson-correlates against all 24 rotations of the Krumhansl-Kessler major/minor profiles, returns the winning tonic in Camelot notation (e.g. `"8B"` = C major, `"8A"` = A minor; minor keys share the wheel number of their relative major). Returns `""` on empty input or silence. Python (`app/analysis_engine.py` / Essentia) remains the higher-accuracy reference path; the Rust implementation lets the native pipeline stand alone without round-tripping to the backend. |
| `audio/export.rs` | `render_project()`, `AudioRegion`, `ProjectState`, `Fade` | Offline audio synthesis / project render to WAV (hound) or MP3 |
| `audio/metadata.rs` | tag read/write functions | ID3 (MP3), FLAC, ALAC, AIFF metadata via lofty crate |

---

## Tauri IPC Commands

All commands registered via `tauri::Builder::default().invoke_handler(tauri::generate_handler![...])`.

### App Commands (`src-tauri/src/main.rs`)

| Command | Parameters | Returns | Description |
|---------|-----------|---------|-------------|
| `close_splashscreen` | `window: tauri::Window` | `void` | Closes splashscreen window, shows main window |
| `login_to_soundcloud` | `app: tauri::AppHandle, mode: Option<String>` | `Result<ScTokenSet, String>` | Full PKCE OAuth flow: get auth URL → open consent page → wait for callback → exchange code → return `{access_token, refresh_token, expires_in}`. The frontend posts all three to `POST /api/soundcloud/auth-token`, which is what makes the login survive a restart. `mode`: `"browser"`/`"external"` = OS browser, anything else (incl. `None`) = in-app `sc-oauth` webview window (default) |
| `export_to_soundcloud` | `app: tauri::AppHandle, playlist_name: String, tracks: Vec<ExportTrack>, mode: Option<String>` | `Result<String, String>` | Export a playlist to SoundCloud (requires prior auth). `mode` = same consent-surface knob as `login_to_soundcloud` |

`ExportTrack` struct: `{ artist: String, title: String, duration_ms: u64 }`

### Audio Commands (`src-tauri/src/audio/commands.rs`)

| Command | Parameters | Returns | Description |
|---------|-----------|---------|-------------|
| `load_audio` | `path: String, state: State<AudioCommandState>, app: AppHandle` | `Result<AudioInfo, String>` | Load audio file via memory map, validate path + extension, initialize playback engine |
| `get_3band_waveform` | `path: String, state: State<AudioCommandState>` | `Result<WaveformData, String>` | Compute FFT → 3-band frequency arrays for waveform display |
| `start_project_export` | `params: ExportParams, state: State<AudioCommandState>, app: AppHandle` | `Result<(), String>` | Start async export; emits `export_progress` events as it runs |
| `list_audio_devices` | _(none)_ | `Result<Vec<String>, String>` | Enumerate CPAL output devices; first entry is always `"System Default"`. Uses `spawn_blocking` to avoid blocking async runtime |

`WaveformData` shape:
```rust
pub struct WaveformData {
    pub low: Vec<f32>,    // 20–300 Hz (bass / kick)
    pub mid: Vec<f32>,    // 300 Hz–4 kHz (mids / snare)
    pub high: Vec<f32>,   // 4 kHz–20 kHz (hi-hats / presence)
    pub peaks: Vec<f32>,  // Overall peak envelope
}
```

`AudioCommandState` (shared state registered via `.manage()`):
```rust
pub struct AudioCommandState {
    pub engine: Arc<Mutex<AudioEngine>>,
    pub playback: Arc<Mutex<PlaybackEngine>>,
}
```

---

## Tauri Events

Events emitted by Rust → frontend listens with `listen('event_name', handler)`.

| Event | Payload | Emitted From | When |
|-------|---------|-------------|------|
| `export_progress` | `{ percent: u8, message: String }` | `audio/commands.rs` | During audio export (`start_project_export`) |
| `sc-login-progress` | `{ stage: String, message: String }` | `main.rs` | During `login_to_soundcloud` OAuth stages |

**Note**: The frontend event name for SC OAuth is `sc-login-progress` (with hyphens), not `oauth_progress`.

---

## SoundCloud OAuth Flow (`src-tauri/src/soundcloud_client.rs`)

Implements OAuth 2.1 + PKCE:

1. `get_auth_url()` — generate `code_verifier` (random bytes) + `code_challenge` (SHA256 → base64url). Returns `(auth_url, code_verifier)`
2. `bind_callback_listener()` — binds the localhost redirect port (`SOUNDCLOUD_REDIRECT_URI`, default 5001) **before** the consent page opens, so a fast redirect can't hit an unbound port
3. Consent surface, chosen by `sc_auth_mode` (settings.json, default `gui`):
   - `gui` → `main.rs: open_auth_window()` builds the `sc-oauth` `WebviewWindow` on the auth URL. It carries no capability → no Tauri IPC for the remote page. Closing it early sets `cancelled` and connects once to the callback port to unblock `accept()`; the flow then errors out instead of hanging
   - `browser` → `open::that(&auth_url)` opens the OS browser (previous behaviour)
4. `accept_callback(listener)` — blocks until SC redirects back with `?code=...`, serves the success page, returns the authorization code. The in-app window is closed automatically afterwards
5. `exchange_code_for_token(&code, &code_verifier)` — POST to SC token endpoint with code + verifier → returns `ScTokenSet { access_token, refresh_token: Option<String>, expires_in: Option<u64> }`
6. The token set is returned to the frontend, which posts all three fields to `POST /api/soundcloud/auth-token`. The Python sidecar stores them in the OS keyring and owns renewal from then on — dropping `refresh_token` here is what used to force a browser re-login on every restart

**Never log any of it** — not the access token, not the refresh token, not redacted. `ScTokenSet` deliberately derives no `Debug` so it cannot reach a log line by accident; the only thing logged is `refreshable: true/false`.

---

## Key Rust Dependencies (`src-tauri/Cargo.toml`)

| Crate | Version | Purpose |
|-------|---------|---------|
| `tauri` | 2.11 | Desktop framework, window management, Tauri IPC |
| `tauri-plugin-shell` | 2.2 | Sidecar spawn (`app.shell().sidecar("rb-backend")` in `main.rs`) + the frontend's `plugin:shell\|open` command for external links (`utils/openExternal.js`, capability `shell:allow-open`; Cargo.lock resolves 2.3.5). `open::that()` is the separate `open` crate below |
| `tauri-plugin-dialog` | 2 | Native file/folder pickers (`open { directory: true }`, save dialogs) |
| `tauri-plugin-fs` | 2 | Binary writes (`writeFile`) + folder creation (`mkdir`) from the frontend |
| `cpal` | 0.15 | Cross-platform audio output (device abstraction) |
| `symphonia` | 0.5 | Audio decoding: MP3, FLAC, WAV, ALAC, ISOMP4 (features in `[dependencies.symphonia]`) |
| `rustfft` | 6.1 | FFT computation for waveform analysis |
| `ringbuf` | 0.3 | Lock-free ring buffer for audio sample queue |
| `memmap2` | 0.9 | Memory-mapped file reading (zero-copy) |
| `hound` | 3.5 | WAV file read/write |
| `lofty` | 0.21 | Audio metadata: ID3, FLAC, ALAC, AIFF tags |
| `sha2` | 0.10 | SHA256 for PKCE code challenge |
| `base64` | 0.22 | Base64url encoding for PKCE |
| `rand` | 0.9 | Cryptographic random for PKCE code verifier |
| `url` | 2 | OAuth URL building + redirect parsing (`soundcloud_client.rs`) |
| `tokio` | 1 | Async runtime (features `rt-multi-thread`, `macros`, `time`, `sync`, `io-util`, `fs`) |
| `serde` / `serde_json` | 1.0 | Serialization for IPC types and payloads |
| `reqwest` | 0.12 | HTTP client for OAuth token exchange |
| `open` | 5 | Open URLs in system browser |
| `dotenvy` | 0.15 | Loads `.env` at startup (`main.rs`) |
| `thiserror` | 2 | Typed error enums (`ScError` in `soundcloud_client.rs`) |
| `log` | 0.4 | Logging facade. `log::info!`, `log::warn!`, `log::error!`. Backend is `env_logger` (initialised at the top of `fn main()` with `LevelFilter::Info`, RUST_LOG-overridable). The crate has zero `println!` / `eprintln!` outside `#[cfg(test)]` except one documented fatal-exit path in `main.rs`. |
| `env_logger` | 0.11 | Logger backend for the `log` facade. Writes to stderr with timestamps + module path. |

Sample-rate conversion: no resampler crate. `rubato` + `crossbeam-channel` removed in HANDOVER Phase 2.12; `audio/engine.rs` only warns on file/device SR mismatch.

---

## Capabilities (`src-tauri/capabilities/main.json`)

Granted to the `main` window only (`identifier: "main-capability"`; the `sc-oauth` window gets none):
- `core:default` — standard window/event APIs
- `shell:allow-open` — the shell plugin's `open` command (added 2026-09-26, `e387e36`; before it every external link in the desktop app was silently refused). Default scope: `plugins.shell.open` is unset in `tauri.conf.json`, so tauri-plugin-shell 2.3.5 validates targets against `^((mailto:\w+)|(tel:\w+)|(https?://\w+)).+`. Reached by `frontend/src/utils/openExternal.js` (`invoke('plugin:shell|open', { path })`) and by the plugin's own hook on `<a target="_blank">`. **Not** used by OAuth — `main.rs` opens the consent URL Rust-side via the `open` crate (`open::that`), which needs no capability. No custom regex, no `with` program (`docs/SECURITY.md`).
- `dialog:default`, `dialog:allow-open`, `dialog:allow-save` — folder picker / save dialog
- `fs:default`, `fs:allow-write-file`, `fs:allow-read-file`, `fs:allow-mkdir` — binary writes + folder creation (export)
- `core:window:allow-minimize`, `core:window:allow-toggle-maximize`, `core:window:allow-close`, `core:window:allow-start-dragging` — custom title-bar window controls

Add new permissions only when required. JSON carries no comments — record the reason in this section.

Removed: `shell:allow-execute` (2026-10-11) — was granted bare, without an `allow` scope, and nothing called `plugin:shell|execute`; the sidecar is spawned Rust-side (`app.shell().sidecar`), which no capability gates.

Removed: `shell:allow-spawn` (2026-11-28) — scoped to the sidecar, but for the same reason unused: it only let webview JS start a second backend (which overwrites the session-token file). The release exe spawns its sidecar without it (measured). `sidecar_name_tests::capability_lets_the_webview_start_no_process` keeps process permissions out.

Enforcement checked from the webview on 2026-11-28: `window.set_title`, `window.set_always_on_top`, `shell.execute`, `shell.spawn` and `fs.write_text_file` → `not allowed by ACL`; `shell.open` with `file://` fails the scope regex; `fs.mkdir` / `exists` / `read_text_file` outside the app dirs → `forbidden path` (a folder becomes writable only after the user picks it in a native dialog).

---

## Coding Rules for This Layer

### Never Panic in Production
```rust
// ALL Tauri commands must return Result<T, String>
#[tauri::command]
pub async fn my_command(state: tauri::State<'_, AudioCommandState>) -> Result<MyType, String> {
    let engine = state.engine.lock()
        .map_err(|e| format!("Lock poisoned: {e}"))?;  // handle poisoning
    engine.do_thing().map_err(|e| e.to_string())        // map errors to String
}
// No .unwrap(), no .expect() without a documented invariant reason
```

### Audio Callback Thread
- Never block the audio callback thread — use `try_push`/`try_pop` on ringbuf
- Handle `StreamError::DeviceNotAvailable` by emitting a frontend event, not panicking

### FFT Band Frequencies
```rust
// Standard 3-band split used throughout the codebase (boundaries are
// constants in `src-tauri/src/audio/analysis.rs`):
// Low:  20 Hz   – 250 Hz  (bass / kick)
// Mid:  250 Hz  – 4 kHz   (mids / vocals / snare)
// High: 4 kHz   – 20 kHz  (hi-hats / cymbals / presence / air)
//
// Always convert Hz → FFT bin via `hz_to_bin(hz, frame_size, sample_rate)`
// — never hardcode bin indices; they shift with the source's sample rate.
```

### Clippy
```bash
cd src-tauri && cargo clippy -- -D warnings
# Must be clean — all warnings treated as errors
# Never use #[allow(...)] without a documented reason
```

---

## Build Commands

```bash
# Dev mode (hot-reload frontend + Rust rebuild on change)
npm run tauri dev

# Production build
npm run tauri build

# Clippy lint (must pass before commit)
cd src-tauri && cargo clippy -- -D warnings

# Tests
cd src-tauri && cargo test
```


---

## Audio Fingerprinting (`src-tauri/src/audio/fingerprint.rs`) — NEW 2026-05-04

Chromaprint-style acoustic fingerprinting for duplicate detection.

### Algorithm
1. Decode audio via Symphonia → mono f32 samples
2. Resample to 11025 Hz (nearest-neighbour)
3. Sliding 128 ms frames (50% overlap) → 32-band Mel spectrogram via Goertzel
4. Temporal gradient of band energy differences → 1 bit per band per frame → u32 word
5. Hamming distance comparison → similarity 0.0–1.0

### Public Functions
| Function | Signature | Notes |
|----------|-----------|-------|
| `hamming_similarity` | `(a: &[u32], b: &[u32]) -> Option<f32>` | Returns None if < 4 words |

### Tauri Commands
| Command | Signature | Events |
|---------|-----------|--------|
| `fingerprint_track` | `(path: String) -> Result<Vec<u32>, String>` | none |
| `fingerprint_batch` | `(paths: Vec<String>, window: Window) -> Result<HashMap<String, Vec<u32>>, String>` | emits `fingerprint_progress: {done, total, current_path}` |

Registered in `src-tauri/src/main.rs` invoke handler.
