// Prevents additional console window on Windows in release, DO NOT REMOVE!!
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
mod audio;
mod soundcloud_client;

use audio::commands::{
    get_3band_waveform, list_audio_devices, load_audio, start_project_export, AudioCommandState,
};
use audio::engine::AudioController;
use audio::fingerprint::{fingerprint_batch, fingerprint_track};
use serde::{Deserialize, Serialize};
use soundcloud_client::{ScTokenSet, Track};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::{Duration, Instant};
use tauri::{Emitter, Manager, State};
#[cfg(not(debug_assertions))]
use tauri_plugin_shell::{
    process::{CommandChild, CommandEvent},
    ShellExt,
};

/// Release-build sidecar program name. Must match `bundle.externalBin`
/// (`binaries/RB_Backend`) in `tauri.conf.json` and `name=` in `backend.spec` —
/// `tauri-plugin-shell` resolves it to `<exe_dir>/RB_Backend.exe`, so any
/// drift panics the installed app at boot with `os error 2`. Guarded by
/// `sidecar_name_tests` below. No capability is involved: those gate IPC
/// from the webview, and the sidecar is spawned from Rust.
#[cfg_attr(debug_assertions, allow(dead_code))]
const SIDECAR_NAME: &str = "RB_Backend";

/// Loopback origin the Python sidecar binds (`app/main.py`, fixed port).
const BACKEND_ORIGIN: &str = "http://127.0.0.1:8000";

/// Port of `BACKEND_ORIGIN`.
const BACKEND_PORT: u16 = 8000;

/// How long the exiting app keeps offering the shutdown request to a sidecar
/// that does not take it yet. A one-file sidecar unpacks and imports for about
/// 8 s before it listens; killing it in that phase leaves its whole unpacked
/// temp dir (hundreds of MB) behind, so the app waits for it to come up.
const BACKEND_ACCEPT_TIMEOUT: Duration = Duration::from_secs(20);

/// How long the sidecar gets to end after it accepted the shutdown request.
/// Covers its 0.5 s drain + save flush and the PyInstaller bootloader deleting
/// the unpacked temp dir afterwards.
const BACKEND_EXIT_TIMEOUT: Duration = Duration::from_secs(8);

/// Per-attempt budget of the shutdown request sent while exiting.
const SHUTDOWN_REQUEST_TIMEOUT: Duration = Duration::from_millis(1500);

/// Set on every backend the app starts. `POST /api/system/restart` answers 409
/// while it is set (`app/main.py`): a backend that re-execs itself prints a
/// token nobody captures and is no longer the child this supervisor stops.
const SUPERVISED_ENV: &str = "LMS_SUPERVISED";

/// Webview event for a sidecar that ended without being asked to, payload
/// `{ pid, code }`. The frontend offers a restart (`restart_backend`).
#[cfg_attr(debug_assertions, allow(dead_code))]
const BACKEND_EXITED_EVENT: &str = "backend-exited";

/// How long `restart_backend` waits for the new backend to answer. The
/// one-file sidecar unpacks and imports for about 8 s and loads the library
/// (30 s timeout) before it listens.
const BACKEND_START_TIMEOUT: Duration = Duration::from_secs(90);

/// How long a killed backend gets to be reported gone before a new one starts.
#[cfg_attr(debug_assertions, allow(dead_code))]
const BACKEND_KILL_SETTLE_TIMEOUT: Duration = Duration::from_secs(5);

/// How long a restart waits for the backend port to come free before it gives up.
const BACKEND_PORT_FREE_TIMEOUT: Duration = Duration::from_secs(10);

/// Shared boot-time session token captured from the Python sidecar's stdout.
///
/// The sidecar prints ``LMS_TOKEN=<value>`` as its very first line at boot
/// (see ``app/auth.py``). Both the dev-mode (``spawn_child``) and prod-mode
/// (``shell.sidecar``) stdout readers watch for that prefix, store the value
/// here, and **drop the line from log forwarding** so it never lands in
/// Tauri's log file. The frontend reads the value via the ``get_session_token``
/// IPC command and attaches it as ``Authorization: Bearer <value>`` on every
/// HTTP call to the sidecar.
///
/// Wrapped in ``Arc<Mutex<String>>`` (not bare ``Mutex<String>``) so the
/// reader threads -- spawned with ``std::thread::spawn`` (dev) and
/// ``tauri::async_runtime::spawn`` (prod) -- can each hold their own clone
/// for the lifetime of the sidecar process. Empty string == not-yet-captured;
/// ``get_session_token`` returns ``Err("token-not-ready")`` while empty.
struct SessionToken(Arc<Mutex<String>>);

/// Resolve the absolute path of the sidecar's ``.session-token`` file.
///
/// MUST mirror ``app/auth.py::_token_file_path`` which uses
/// ``platformdirs.user_data_dir("MusicLibraryManager", roaming=False)``:
/// - Windows: ``%LOCALAPPDATA%\MusicLibraryManager\.session-token``
///   (``roaming=False`` => Local, NOT ``%APPDATA%`` Roaming).
/// - macOS:   ``~/Library/Application Support/MusicLibraryManager/.session-token``
/// - Linux:   ``$XDG_DATA_HOME`` (or ``~/.local/share``) ``/MusicLibraryManager/.session-token``
fn session_token_file_path() -> Option<PathBuf> {
    let app = "MusicLibraryManager";
    let file = ".session-token";
    #[cfg(target_os = "windows")]
    {
        let base = std::env::var_os("LOCALAPPDATA")?;
        Some(PathBuf::from(base).join(app).join(file))
    }
    #[cfg(target_os = "macos")]
    {
        let home = std::env::var_os("HOME")?;
        Some(
            PathBuf::from(home)
                .join("Library")
                .join("Application Support")
                .join(app)
                .join(file),
        )
    }
    #[cfg(not(any(target_os = "windows", target_os = "macos")))]
    {
        let base = std::env::var_os("XDG_DATA_HOME")
            .map(PathBuf::from)
            .or_else(|| {
                std::env::var_os("HOME").map(|h| PathBuf::from(h).join(".local").join("share"))
            })?;
        Some(base.join(app).join(file))
    }
}

/// Return the Python-sidecar session token to the frontend.
///
/// The frontend's ``api.js`` bootstrap polls this on app boot before firing
/// any axios call. Returns the URL-safe base64 string (no quoting / padding
/// concerns) or a token-not-ready error.
///
/// Two sources, in order:
/// 1. **stdout capture** — when Tauri itself spawned the sidecar (`spawn_child`
///    / `shell.sidecar`), the reader thread captured the ``LMS_TOKEN=`` banner.
/// 2. **file fallback (debug builds only)** — when ``beforeDevCommand``
///    (``npm run dev:full``) spawned the backend, Tauri never owns its stdout
///    (port-busy => spawn skipped), so the in-memory token stays empty. The
///    sidecar ALSO writes the token to ``.session-token`` at boot regardless
///    of who spawned it; read it from there.
///
///    Release builds always spawn the sidecar themselves, and the frozen
///    sidecar needs seconds to boot. Until it overwrites the file, the file
///    still holds the PREVIOUS run's token; the frontend caches the first
///    token it gets, so every gated request then failed with 401.
///
/// # Errors
/// - ``"token-not-ready"`` if neither source has the token yet. Callers MUST
///   retry — the sidecar normally prints + writes within ~50 ms of import,
///   but cold-start can push that out under heavy disk IO.
/// - ``"state-lock-poisoned"`` if a prior holder of the Mutex panicked.
#[tauri::command]
fn get_session_token(state: State<SessionToken>) -> Result<String, String> {
    // Source 1: stdout-captured token (Tauri-spawned sidecar).
    {
        let guard = state
            .0
            .lock()
            .map_err(|_| "state-lock-poisoned".to_string())?;
        if !guard.is_empty() {
            return Ok(guard.clone());
        }
    }
    // Source 2: file fallback (externally-spawned sidecar — dev:full path).
    if !cfg!(debug_assertions) {
        return Err("token-not-ready".to_string());
    }
    if let Some(path) = session_token_file_path() {
        if let Ok(contents) = std::fs::read_to_string(&path) {
            let tok = contents.trim();
            if !tok.is_empty() {
                return Ok(tok.to_string());
            }
        }
    }
    Err("token-not-ready".to_string())
}

/// Inspect one stdout line for the ``LMS_TOKEN=`` boot banner.
///
/// Returns ``true`` when the line carries the token (caller MUST drop it
/// from log forwarding so the value never reaches ``log::info!``).
/// Returns ``false`` for every other line, including subsequent ones --
/// the banner is printed exactly once at sidecar boot and we never
/// overwrite a captured value.
fn try_capture_token(line: &str, token: &Arc<Mutex<String>>) -> bool {
    let Some(value) = line.strip_prefix("LMS_TOKEN=") else {
        return false;
    };
    // .lock() poisoning is non-recoverable; we just skip the capture in that
    // case -- the frontend will keep getting "token-not-ready" until the
    // process restarts, which surfaces the problem to the user.
    if let Ok(mut guard) = token.lock() {
        // Only capture the FIRST banner we see -- prevents a malicious or
        // mis-written downstream line of the same prefix from clobbering
        // the real boot token.
        if guard.is_empty() {
            *guard = value.trim().to_string();
        }
    }
    true
}

/// Forget the captured token before a new backend starts, so its banner is
/// the one `try_capture_token` keeps.
fn clear_session_token(token: &Arc<Mutex<String>>) {
    token.lock().unwrap_or_else(PoisonError::into_inner).clear();
}

fn token_captured(token: &Arc<Mutex<String>>) -> bool {
    token.lock().map(|guard| !guard.is_empty()).unwrap_or(false)
}

/// Ask the sidecar to shut itself down (`POST /api/system/shutdown`).
///
/// Returns `true` only for a 2xx answer. `false` covers a backend that is not
/// listening (still booting, already gone), a foreign process on the port
/// (401 — not our token), a timeout and a token that was never captured. The
/// token travels in the `Authorization` header only and is never logged.
fn request_backend_shutdown(app: &tauri::AppHandle) -> bool {
    let token = app
        .try_state::<SessionToken>()
        .and_then(|state| state.0.lock().ok().map(|guard| guard.clone()))
        .unwrap_or_default();
    if token.is_empty() {
        return false;
    }
    tauri::async_runtime::block_on(async {
        let client = match reqwest::Client::builder()
            .no_proxy()
            // Nothing listening must fail fast: Windows otherwise retries a
            // refused loopback connect for about two seconds.
            .connect_timeout(Duration::from_millis(300))
            .timeout(SHUTDOWN_REQUEST_TIMEOUT)
            .build()
        {
            Ok(client) => client,
            Err(e) => {
                log::warn!("[backend] Shutdown request not sent: {e}");
                return false;
            }
        };
        client
            .post(format!("{BACKEND_ORIGIN}/api/system/shutdown"))
            .bearer_auth(token)
            .send()
            .await
            .map(|resp| resp.status().is_success())
            .unwrap_or(false)
    })
}

/// Let a backend the app started itself end on its own terms.
///
/// Asks it to shut down — so it flushes pending library saves and, in the
/// frozen build, the PyInstaller bootloader gets to delete its unpacked temp
/// dir — then polls `has_exited`. The request is repeated until one is
/// accepted (`BACKEND_ACCEPT_TIMEOUT`): a sidecar that was still booting when
/// the window closed starts listening a few seconds later. From then on it
/// has `BACKEND_EXIT_TIMEOUT` to end.
///
/// Returns `true` when the process ended by itself, `false` when the caller
/// has to kill it.
fn stop_backend_gracefully(app: &tauri::AppHandle, mut has_exited: impl FnMut() -> bool) -> bool {
    let started = Instant::now();
    let mut accepted_at: Option<Instant> = None;
    loop {
        if has_exited() {
            return true;
        }
        match accepted_at {
            Some(at) if at.elapsed() >= BACKEND_EXIT_TIMEOUT => return false,
            Some(_) => {}
            None if started.elapsed() >= BACKEND_ACCEPT_TIMEOUT => return false,
            None => {
                if request_backend_shutdown(app) {
                    accepted_at = Some(Instant::now());
                }
            }
        }
        std::thread::sleep(Duration::from_millis(100));
    }
}

/// Kill `pid` together with every process below it.
///
/// `Child::kill` ends exactly one process, and both things the app starts are
/// trees: the one-file sidecar is a PyInstaller bootloader running the real
/// interpreter (plus its worker processes) as children, and the dev Vite
/// server sits behind `cmd.exe /c npm run dev`. Killing the root alone left
/// the leaf alive and listening on its port.
#[cfg(target_os = "windows")]
fn kill_process_tree(label: &str, pid: u32) {
    use std::os::windows::process::CommandExt;
    use std::process::{Command, Stdio};

    const CREATE_NO_WINDOW: u32 = 0x0800_0000;

    let outcome = Command::new("taskkill")
        .args(["/PID", &pid.to_string(), "/T", "/F"])
        .creation_flags(CREATE_NO_WINDOW)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status();
    match outcome {
        Ok(status) if status.success() => log::info!("[{label}] Process tree {pid} killed."),
        // 128 = no such process: it ended between the check and the kill.
        Ok(status) => log::info!("[{label}] taskkill for {pid} ended with {status}."),
        Err(e) => log::warn!("[{label}] Could not run taskkill for {pid}: {e}"),
    }
}

fn elapsed_ms(since: Instant) -> u64 {
    u64::try_from(since.elapsed().as_millis()).unwrap_or(u64::MAX)
}

/// Poll `done` every 50 ms for up to `timeout`; `true` once it holds.
#[cfg_attr(debug_assertions, allow(dead_code))]
fn wait_until(timeout: Duration, mut done: impl FnMut() -> bool) -> bool {
    let started = Instant::now();
    while !done() {
        if started.elapsed() >= timeout {
            return false;
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    true
}

/// A sidecar end worth telling the user about: nobody asked it to stop and it
/// did not exit cleanly. Exit code 0 means it took a shutdown request (the
/// in-app Close button sends one before the window closes).
#[cfg_attr(debug_assertions, allow(dead_code))]
fn is_unexpected_exit(stopping: bool, code: Option<i32>) -> bool {
    !stopping && code != Some(0)
}

/// Wait until nothing accepts connections on `port`; `on_busy` runs after
/// every check that found it taken. `false` once `timeout` is over.
fn wait_port_free(port: u16, timeout: Duration, mut on_busy: impl FnMut()) -> bool {
    let started = Instant::now();
    while is_port_busy(port) {
        if started.elapsed() >= timeout {
            return false;
        }
        on_busy();
        std::thread::sleep(Duration::from_millis(100));
    }
    true
}

/// Make sure nothing serves on the backend port before a new backend starts.
///
/// The stopped process is gone, but part of it can outlive it: the Python
/// child of a PyInstaller bootloader that was killed on its own keeps serving
/// with the old token. It gets a shutdown request, which still carries that
/// token at this point. A port that stays taken fails the restart up front:
/// the new backend could not bind it, and the old one's `/api/system/health`
/// would pass for the new one.
///
/// # Errors
/// `"backend-port-busy"` when the port is still taken after
/// `BACKEND_PORT_FREE_TIMEOUT`.
fn free_backend_port(app: &tauri::AppHandle) -> Result<(), String> {
    let mut accepted = false;
    let free = wait_port_free(BACKEND_PORT, BACKEND_PORT_FREE_TIMEOUT, || {
        if !accepted {
            accepted = request_backend_shutdown(app);
        }
    });
    if free {
        Ok(())
    } else {
        log::error!("[backend] Port {BACKEND_PORT} still taken; not starting a new backend.");
        Err("backend-port-busy".to_string())
    }
}

/// Shared between one release sidecar's stdout loop and the code that stops it.
#[cfg(not(debug_assertions))]
#[derive(Clone, Default)]
struct RunFlags {
    /// Set by the stdout loop on `CommandEvent::Terminated`.
    exited: Arc<AtomicBool>,
    /// Set before the app stops it on purpose (restart, app exit).
    stopping: Arc<AtomicBool>,
}

#[cfg(not(debug_assertions))]
struct SidecarRun {
    child: CommandChild,
    flags: RunFlags,
}

/// The release sidecar, kept so the app can stop or restart it.
///
/// `tauri-plugin-shell` only tracks (and kills on exit) children spawned over
/// IPC from the webview; a child spawned from Rust is the app's own job.
/// Without this the sidecar outlived every window close that did not go
/// through the in-app Close button, kept port 8000, and the next start talked
/// to it with a token it did not know (401 on every mutation).
#[cfg(not(debug_assertions))]
struct SidecarProcess(Mutex<Option<SidecarRun>>);

/// Start the release sidecar and the loop that reads its output.
///
/// The loop captures (and drops from the log) the `LMS_TOKEN=` banner and
/// reports the process end through `sidecar_ended`.
#[cfg(not(debug_assertions))]
fn spawn_sidecar(app: &tauri::AppHandle) -> Result<SidecarRun, String> {
    let (mut rx, child) = app
        .shell()
        .sidecar(SIDECAR_NAME)
        .map_err(|e| format!("failed to create sidecar command: {}", e))?
        .env(SUPERVISED_ENV, "1")
        .spawn()
        .map_err(|e| format!("failed to spawn sidecar: {}", e))?;
    let pid = child.pid();
    let flags = RunFlags::default();
    let loop_flags = flags.clone();
    let token = app.state::<SessionToken>().0.clone();
    let handle = app.clone();
    tauri::async_runtime::spawn(async move {
        while let Some(event) = rx.recv().await {
            match event {
                CommandEvent::Stdout(line) => {
                    let text = String::from_utf8_lossy(&line);
                    let trimmed = text.trim();
                    // Detect-and-drop the LMS_TOKEN= banner BEFORE forwarding
                    // the line to log::info!, so the token value can't reach
                    // Tauri's log file.
                    if try_capture_token(trimmed, &token) {
                        continue;
                    }
                    log::info!("backend: {}", trimmed);
                }
                CommandEvent::Stderr(line) => {
                    log::warn!("backend-error: {}", String::from_utf8_lossy(&line).trim());
                }
                CommandEvent::Error(err) => {
                    log::error!("backend-critical: {}", err);
                }
                CommandEvent::Terminated(payload) => {
                    sidecar_ended(&handle, &loop_flags, pid, payload.code);
                }
                _ => {}
            }
        }
    });
    log::info!("[backend] Sidecar started (pid {pid}).");
    Ok(SidecarRun { child, flags })
}

/// Record that a sidecar ended; an unexpected end goes to the webview, which
/// offers a restart.
#[cfg(not(debug_assertions))]
fn sidecar_ended(app: &tauri::AppHandle, flags: &RunFlags, pid: u32, code: Option<i32>) {
    flags.exited.store(true, Ordering::SeqCst);
    if !is_unexpected_exit(flags.stopping.load(Ordering::SeqCst), code) {
        log::info!("[backend] Sidecar {pid} exited (code {code:?}).");
        return;
    }
    log::error!("[backend] Sidecar {pid} exited unexpectedly (code {code:?}).");
    let _ = app.emit(
        BACKEND_EXITED_EVENT,
        serde_json::json!({ "pid": pid, "code": code }),
    );
}

/// Stop one sidecar: shutdown request first, process-tree kill after the
/// timeouts. Returns once the process is gone (or the kill settled).
#[cfg(not(debug_assertions))]
fn stop_sidecar(app: &tauri::AppHandle, run: SidecarRun) {
    run.flags.stopping.store(true, Ordering::SeqCst);
    let exited = Arc::clone(&run.flags.exited);
    if stop_backend_gracefully(app, || exited.load(Ordering::SeqCst)) {
        log::info!("[backend] Sidecar stopped.");
        return;
    }
    log::warn!("[backend] Sidecar did not stop on request — killing its process tree.");
    #[cfg(target_os = "windows")]
    kill_process_tree("backend", run.child.pid());
    let _ = run.child.kill();
    if !wait_until(BACKEND_KILL_SETTLE_TIMEOUT, || {
        exited.load(Ordering::SeqCst)
    }) {
        log::warn!("[backend] Killed sidecar not reported gone yet.");
    }
}

#[cfg(not(debug_assertions))]
fn stop_backend_on_exit(app: &tauri::AppHandle) {
    let Some(state) = app.try_state::<SidecarProcess>() else {
        return;
    };
    // Waits for a restart in flight: it holds the slot from stopping the old
    // sidecar until the new one is stored, which this then stops.
    let run = state
        .0
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .take();
    if let Some(run) = run {
        stop_sidecar(app, run);
    }
}

/// Stop the running sidecar and start a new one in its place.
///
/// The slot stays locked from the stop until the new sidecar is stored, so an
/// app exit in between waits and then stops the new one instead of finding
/// no child and leaving it running.
#[cfg(not(debug_assertions))]
fn respawn_backend(app: &tauri::AppHandle) -> Result<Respawned, String> {
    let state = app
        .try_state::<SidecarProcess>()
        .ok_or_else(|| "sidecar-state-missing".to_string())?;
    let mut slot = state.0.lock().unwrap_or_else(PoisonError::into_inner);
    let stopping = Instant::now();
    if let Some(run) = slot.take() {
        stop_sidecar(app, run);
    }
    free_backend_port(app)?;
    let stop_ms = elapsed_ms(stopping);
    clear_session_token(&app.state::<SessionToken>().0);
    let run = spawn_sidecar(app)?;
    let respawned = Respawned {
        pid: run.child.pid(),
        exited: Arc::clone(&run.flags.exited),
        stop_ms,
    };
    *slot = Some(run);
    Ok(respawned)
}

#[cfg(debug_assertions)]
fn stop_backend_on_exit(app: &tauri::AppHandle) {
    let Some(state) = app.try_state::<DevBackendChild>() else {
        return;
    };
    let mut guard = state.0.lock().unwrap_or_else(PoisonError::into_inner);
    if let Some(backend) = guard.backend.take() {
        stop_dev_backend(app, backend);
    }
    if let Some(mut child) = guard.vite.take() {
        kill_dev_child("vite", &mut child);
    }
}

#[cfg(debug_assertions)]
fn stop_dev_backend(app: &tauri::AppHandle, mut backend: DevBackend) {
    if stop_backend_gracefully(app, || matches!(backend.child.try_wait(), Ok(Some(_)))) {
        log::info!("[backend] Stopped.");
        return;
    }
    kill_dev_child("backend", &mut backend.child);
    let _ = backend.child.wait();
}

/// Debug twin of the release `respawn_backend`, for a backend this app
/// started itself (`spawn_dev_backend`). Same slot locking.
#[cfg(debug_assertions)]
fn respawn_backend(app: &tauri::AppHandle) -> Result<Respawned, String> {
    let not_ours = || "backend-not-started-by-app".to_string();
    let state = app.try_state::<DevBackendChild>().ok_or_else(not_ours)?;
    let root = find_repo_root().ok_or_else(|| "repo-root-not-found".to_string())?;
    let mut guard = state.0.lock().unwrap_or_else(PoisonError::into_inner);
    if !guard.owns_backend {
        return Err(not_ours());
    }
    let stopping = Instant::now();
    // Empty after a restart that failed to start its backend.
    if let Some(backend) = guard.backend.take() {
        stop_dev_backend(app, backend);
    }
    free_backend_port(app)?;
    let stop_ms = elapsed_ms(stopping);
    let token = app.state::<SessionToken>().0.clone();
    clear_session_token(&token);
    let backend =
        start_dev_backend(&root, token).ok_or_else(|| "failed to spawn backend".to_string())?;
    let respawned = Respawned {
        pid: backend.child.id(),
        exited: Arc::clone(&backend.exited),
        stop_ms,
    };
    guard.backend = Some(backend);
    Ok(respawned)
}

#[cfg(debug_assertions)]
fn kill_dev_child(label: &str, child: &mut std::process::Child) {
    #[cfg(target_os = "windows")]
    kill_process_tree(label, child.id());
    let _ = child.kill();
    log::info!("[{label}] Killed.");
}

#[cfg(debug_assertions)]
struct DevBackend {
    child: std::process::Child,
    /// Set by its stdout reader when the pipe closes: the process ended.
    exited: Arc<AtomicBool>,
}

#[cfg(debug_assertions)]
struct DevChildren {
    backend: Option<DevBackend>,
    /// The app started the backend (port 8000 was free at launch), so
    /// `restart_backend` may stop and start it. False under `npm run dev:full`.
    owns_backend: bool,
    vite: Option<std::process::Child>,
}

#[cfg(debug_assertions)]
struct DevBackendChild(Mutex<DevChildren>);

#[cfg(debug_assertions)]
fn find_repo_root() -> Option<std::path::PathBuf> {
    let exe = std::env::current_exe().ok()?;
    let mut p = exe.parent()?.to_path_buf();
    for _ in 0..8 {
        if p.join("app").join("main.py").exists() {
            return Some(p);
        }
        p = p.parent()?.to_path_buf();
    }
    if let Ok(cwd) = std::env::current_dir() {
        let mut p = cwd;
        for _ in 0..8 {
            if p.join("app").join("main.py").exists() {
                return Some(p);
            }
            if !p.pop() {
                break;
            }
        }
    }
    None
}

fn is_port_busy(port: u16) -> bool {
    use std::net::TcpStream;
    let addr = format!("127.0.0.1:{}", port);
    if let Ok(sock) = addr.parse() {
        TcpStream::connect_timeout(&sock, Duration::from_millis(200)).is_ok()
    } else {
        false
    }
}

/// Hand every line of `reader` to `on_line`, without its line break, until the
/// stream ends.
///
/// Works on bytes: a Python child writes its pipes in the ANSI code page unless
/// `PYTHONUTF8` is set (the backend's `—` arrives as `0x97`), and
/// `BufRead::lines` stops at the first line that is not UTF-8. Stopping there
/// closed the pipe, so every later write of the child failed, and the dev
/// backend's "stdout closed" flag reported a running backend as exited.
#[cfg_attr(not(debug_assertions), allow(dead_code))]
fn forward_lines(mut reader: impl std::io::BufRead, mut on_line: impl FnMut(&str)) {
    let mut buf = Vec::new();
    loop {
        buf.clear();
        match reader.read_until(b'\n', &mut buf) {
            Ok(0) | Err(_) => return,
            Ok(_) => on_line(String::from_utf8_lossy(&buf).trim_end_matches(['\r', '\n'])),
        }
    }
}

#[cfg(debug_assertions)]
fn spawn_child(
    label: &'static str,
    program: &str,
    args: &[&str],
    cwd: &std::path::Path,
    // None => not a sidecar we expect to print LMS_TOKEN= (e.g. vite).
    // Some(token) => watch the first line that starts with LMS_TOKEN= and
    // capture the value into the shared state, dropping that one line
    // from log::info! forwarding so the token never lands in Tauri's log.
    token_capture: Option<Arc<Mutex<String>>>,
    env: &[(&str, &str)],
    // Some(flag) => set once stdout closes, which is when the process ended.
    stdout_closed: Option<Arc<AtomicBool>>,
) -> Option<std::process::Child> {
    use std::io::BufReader;
    use std::process::{Command, Stdio};

    let mut cmd = Command::new(program);
    cmd.args(args)
        .envs(env.iter().copied())
        .current_dir(cwd)
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());

    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x08000000); // CREATE_NO_WINDOW
    }

    match cmd.spawn() {
        Ok(mut child) => {
            if let Some(stdout) = child.stdout.take() {
                let lbl = label;
                let capture = token_capture.clone();
                std::thread::spawn(move || {
                    forward_lines(BufReader::new(stdout), |line| {
                        // Token-capture path: if this is the LMS_TOKEN=
                        // banner line, swallow it (do NOT log::info!) so
                        // the token value can't reach the Tauri log file.
                        if let Some(ref tok) = capture {
                            if try_capture_token(line, tok) {
                                return;
                            }
                        }
                        log::info!("[{}] {}", lbl, line);
                    });
                    if let Some(flag) = stdout_closed {
                        flag.store(true, Ordering::SeqCst);
                    }
                });
            }
            if let Some(stderr) = child.stderr.take() {
                let lbl = label;
                std::thread::spawn(move || {
                    forward_lines(BufReader::new(stderr), |line| {
                        log::warn!("[{}-err] {}", lbl, line);
                    });
                });
            }
            Some(child)
        }
        Err(e) => {
            log::error!("[{}] Failed to spawn {}: {}", label, program, e);
            None
        }
    }
}

/// Interpreter for the dev-mode backend: `$LMS_PYTHON`, else the project
/// `.venv` (the pinned py3.11 stack — system `python` is 3.13 with drifted
/// packages), else bare `python`. Mirrors scripts/run-backend.mjs.
#[cfg(debug_assertions)]
fn dev_python(root: &std::path::Path) -> String {
    if let Ok(p) = std::env::var("LMS_PYTHON") {
        if !p.trim().is_empty() {
            return p;
        }
    }
    let venv = if cfg!(target_os = "windows") {
        root.join(".venv").join("Scripts").join("python.exe")
    } else {
        root.join(".venv").join("bin").join("python")
    };
    if venv.is_file() {
        return venv.to_string_lossy().into_owned();
    }
    "python".to_string()
}

#[cfg(debug_assertions)]
fn start_dev_backend(root: &std::path::Path, token: Arc<Mutex<String>>) -> Option<DevBackend> {
    let python = dev_python(root);
    log::info!(
        "[backend] Spawning {} -m app.main from {}",
        python,
        root.display()
    );
    let exited = Arc::new(AtomicBool::new(false));
    let child = spawn_child(
        "backend",
        &python,
        &["-m", "app.main"],
        root,
        Some(token),
        // PYTHONUTF8 as in scripts/run-backend.mjs: UTF-8 pipes, not cp1252.
        &[(SUPERVISED_ENV, "1"), ("PYTHONUTF8", "1")],
        Some(Arc::clone(&exited)),
    )?;
    Some(DevBackend { child, exited })
}

#[cfg(debug_assertions)]
fn spawn_dev_backend(app: &tauri::AppHandle, token: Arc<Mutex<String>>) {
    use tauri::Manager;

    let root = match find_repo_root() {
        Some(r) => r,
        None => {
            log::warn!("[dev-spawn] Could not locate app/main.py — skipping auto-spawn.");
            return;
        }
    };

    let mut backend: Option<DevBackend> = None;
    let mut vite: Option<std::process::Child> = None;

    // Backend (port 8000)
    if is_port_busy(BACKEND_PORT) {
        log::info!("[backend] Port {BACKEND_PORT} in use — skipping spawn.");
    } else {
        backend = start_dev_backend(&root, token);
    }

    // Vite dev server (port 5173) -- never emits LMS_TOKEN=, no capture needed.
    if is_port_busy(5173) {
        log::info!("[vite] Port 5173 in use — skipping spawn.");
    } else {
        let frontend = root.join("frontend");
        if frontend.join("package.json").exists() {
            log::info!("[vite] Spawning npm run dev from {}", frontend.display());
            // npm on Windows is a .cmd shim → run via cmd.exe
            #[cfg(target_os = "windows")]
            {
                vite = spawn_child(
                    "vite",
                    "cmd.exe",
                    &["/c", "npm", "run", "dev"],
                    &frontend,
                    None,
                    &[],
                    None,
                );
            }
            #[cfg(not(target_os = "windows"))]
            {
                vite = spawn_child("vite", "npm", &["run", "dev"], &frontend, None, &[], None);
            }
        } else {
            log::warn!("[vite] frontend/package.json missing — skipping.");
        }
    }

    let owns_backend = backend.is_some();
    app.manage(DevBackendChild(Mutex::new(DevChildren {
        backend,
        owns_backend,
        vite,
    })));
}

/// What `restart_backend` needs from a freshly started backend.
struct Respawned {
    pid: u32,
    /// Set once the new process has ended.
    exited: Arc<AtomicBool>,
    stop_ms: u64,
}

/// Set while `restart_backend` runs. A second call is refused rather than
/// queued: it would stop the backend the first call just started.
struct RestartInFlight(Arc<AtomicBool>);

/// Clears `RestartInFlight` when the restart ends, on every return path.
struct RestartGuard(Arc<AtomicBool>);

impl RestartGuard {
    fn acquire(flag: &Arc<AtomicBool>) -> Option<Self> {
        flag.compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst)
            .ok()
            .map(|_| Self(Arc::clone(flag)))
    }
}

impl Drop for RestartGuard {
    fn drop(&mut self) {
        self.0.store(false, Ordering::SeqCst);
    }
}

/// Result of `restart_backend`. Carries no token: the frontend asks
/// `get_session_token` for it.
#[derive(Serialize)]
struct RestartReport {
    /// Process id of the new backend (release: the PyInstaller bootloader).
    pid: u32,
    /// Milliseconds until the old backend was gone.
    stop_ms: u64,
    /// Milliseconds from the new spawn until it answered `/api/system/health`.
    start_ms: u64,
}

/// Wait until the backend just started printed its token banner and answers
/// `GET /api/system/health`.
///
/// # Errors
/// - `"backend-exited-during-start"` when the process ends first (a crash
///   while it starts; the port was free just before the spawn)
/// - `"backend-start-timeout"` after `BACKEND_START_TIMEOUT`
/// - `"http-client: ..."` when the HTTP client cannot be built
async fn wait_for_backend(token: &Arc<Mutex<String>>, exited: &AtomicBool) -> Result<(), String> {
    let client = reqwest::Client::builder()
        .no_proxy()
        .connect_timeout(Duration::from_millis(300))
        .timeout(SHUTDOWN_REQUEST_TIMEOUT)
        .build()
        .map_err(|e| format!("http-client: {e}"))?;
    let started = Instant::now();
    loop {
        if exited.load(Ordering::SeqCst) {
            return Err("backend-exited-during-start".to_string());
        }
        if token_captured(token) {
            let healthy = client
                .get(format!("{BACKEND_ORIGIN}/api/system/health"))
                .send()
                .await
                .map(|resp| resp.status().is_success())
                .unwrap_or(false);
            if healthy {
                return Ok(());
            }
        }
        if started.elapsed() >= BACKEND_START_TIMEOUT {
            return Err("backend-start-timeout".to_string());
        }
        tokio::time::sleep(Duration::from_millis(200)).await;
    }
}

/// Restart the Python backend and wait until the new one serves.
///
/// Stops the running backend the way an app exit does (shutdown request,
/// process-tree kill after the timeouts), forgets the captured session token,
/// starts a new backend and waits until its `LMS_TOKEN=` banner is captured
/// and `GET /api/system/health` answers. The frontend then fetches the new
/// token with `get_session_token` and reloads its library state.
///
/// # Errors
/// - `"restart-in-progress"` while another restart runs
/// - `"backend-not-started-by-app"` (debug builds) when the backend runs
///   outside the app, e.g. from `npm run dev:full`; the frontend falls back
///   to `POST /api/system/restart` then
/// - `"backend-port-busy"` when port 8000 stays taken after the old backend
///   stopped (no new backend is started)
/// - `"failed to create sidecar command: ..."` / `"failed to spawn sidecar: ..."`
///   (release) or `"failed to spawn backend"` (debug) when the start fails
/// - `"backend-exited-during-start"` / `"backend-start-timeout"` /
///   `"http-client: ..."` from waiting for the new backend
/// - `"restart-task-failed: ..."` when the worker thread fails,
///   `"sidecar-state-missing"` when the app never set up its sidecar slot
#[tauri::command]
async fn restart_backend(app: tauri::AppHandle) -> Result<RestartReport, String> {
    let flag = Arc::clone(&app.state::<RestartInFlight>().0);
    let _guard = RestartGuard::acquire(&flag).ok_or_else(|| "restart-in-progress".to_string())?;
    let token = Arc::clone(&app.state::<SessionToken>().0);
    log::info!("[backend] Restart requested.");
    let worker = app.clone();
    // Blocking: the stop polls and sleeps, and sends its shutdown request
    // through block_on, which must not run on an async worker thread.
    let respawned = tauri::async_runtime::spawn_blocking(move || respawn_backend(&worker))
        .await
        .map_err(|e| format!("restart-task-failed: {e}"))??;
    let started = Instant::now();
    wait_for_backend(&token, &respawned.exited).await?;
    let report = RestartReport {
        pid: respawned.pid,
        stop_ms: respawned.stop_ms,
        start_ms: elapsed_ms(started),
    };
    log::info!(
        "[backend] Restarted: pid {}, old one gone after {} ms, new one serving after {} ms.",
        report.pid,
        report.stop_ms,
        report.start_ms
    );
    Ok(report)
}

/// Close the splashscreen and reveal the main window.
///
/// Called by the frontend once the React shell has finished hydrating.
/// Both windows are looked up by label (`"splashscreen"`, `"main"`); a
/// missing window is silently ignored so the command can't fail and
/// therefore returns `()` rather than `Result<_, _>`.
#[tauri::command]
fn close_splashscreen(window: tauri::Window) {
    reveal_main_window(&window.app_handle().clone());
}

/// Close the splashscreen and show the main window. Idempotent.
///
/// `main` is configured `"visible": false`, so until something calls this
/// the app runs with no visible window at all. Both the frontend command
/// and the watchdog below funnel through here.
fn reveal_main_window(app: &tauri::AppHandle) {
    use tauri::Manager;

    if let Some(splashscreen) = app.get_webview_window("splashscreen") {
        let _ = splashscreen.close();
    }
    if let Some(main) = app.get_webview_window("main") {
        let _ = main.show();
        let _ = main.set_focus();
    }
}

/// Show the main window even if the frontend never asks.
///
/// The reveal used to depend solely on the React shell invoking
/// `close_splashscreen` from a 2-second timer inside an effect whose
/// cleanup cancels that timer on every dependency change
/// (frontend/src/main.jsx). Any JS error before that point, a rejected
/// invoke, or a slow boot that keeps re-running the effect left the user
/// staring at a splashscreen — or nothing — while the backend and the
/// webview ran fine. One missed IPC call must not cost the whole GUI.
#[cfg(desktop)]
fn spawn_window_watchdog(app: &tauri::AppHandle) {
    use tauri::Manager;

    const REVEAL_DEADLINE: std::time::Duration = std::time::Duration::from_secs(10);

    let handle = app.clone();
    tauri::async_runtime::spawn(async move {
        tokio::time::sleep(REVEAL_DEADLINE).await;
        let hidden = handle
            .get_webview_window("main")
            .map(|w| !w.is_visible().unwrap_or(true))
            .unwrap_or(false);
        if hidden {
            log::warn!(
                "[window] main still hidden after {}s — frontend never called \
                 close_splashscreen; revealing it anyway",
                REVEAL_DEADLINE.as_secs()
            );
            reveal_main_window(&handle);
        }
    });
}

/// Label of the embedded SoundCloud consent window. Reused across attempts so
/// an abandoned login can never stack a second window on top of the first.
const SC_AUTH_WINDOW_LABEL: &str = "sc-oauth";

/// Where the SoundCloud consent page is rendered.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum AuthSurface {
    /// Embedded webview window owned by the app (default).
    InApp,
    /// The user's default OS browser.
    ExternalBrowser,
}

impl AuthSurface {
    /// Only an explicit `"browser"` / `"external"` opts out — an absent or
    /// unknown value keeps the in-app window, which is the documented default.
    fn from_opt(mode: Option<String>) -> Self {
        match mode.as_deref() {
            Some("browser") | Some("external") => Self::ExternalBrowser,
            _ => Self::InApp,
        }
    }
}

/// Close the embedded consent window if it is still around.
fn close_auth_window(app: &tauri::AppHandle) {
    if let Some(win) = app.get_webview_window(SC_AUTH_WINDOW_LABEL) {
        let _ = win.close();
    }
}

/// Open the SoundCloud consent page in an app-owned webview window.
///
/// `finished` / `cancelled` coordinate with the blocking callback listener:
/// closing the window before the redirect arrives would otherwise leave
/// `accept()` parked forever, so the close handler connects to the callback
/// port once to unblock it and flags the attempt as cancelled.
fn open_auth_window(
    app: &tauri::AppHandle,
    auth_url: &str,
    finished: Arc<AtomicBool>,
    cancelled: Arc<AtomicBool>,
) -> Result<(), String> {
    close_auth_window(app);

    let url = tauri::Url::parse(auth_url).map_err(|e| format!("Invalid auth URL: {}", e))?;
    let window = tauri::WebviewWindowBuilder::new(
        app,
        SC_AUTH_WINDOW_LABEL,
        tauri::WebviewUrl::External(url),
    )
    .title("SoundCloud Login")
    .inner_size(520.0, 800.0)
    .min_inner_size(420.0, 560.0)
    .center()
    .focused(true)
    .build()
    .map_err(|e| format!("Could not open login window: {}", e))?;

    let port = soundcloud_client::callback_port();
    window.on_window_event(move |event| {
        if !matches!(
            event,
            tauri::WindowEvent::CloseRequested { .. } | tauri::WindowEvent::Destroyed
        ) {
            return;
        }
        // We close the window ourselves once the code is in — that must not
        // count as a cancel, nor poke a listener a later attempt may own.
        if finished.load(Ordering::SeqCst) {
            return;
        }
        cancelled.store(true, Ordering::SeqCst);
        let _ = std::net::TcpStream::connect(("127.0.0.1", port));
    });

    Ok(())
}

/// Drive the SoundCloud OAuth 2.1 + PKCE handshake to completion.
///
/// `surface` decides where the consent page renders: an app-owned webview
/// window (default) or the OS browser. Both paths share the same localhost
/// redirect listener — only the surface differs.
///
/// Emits three `{stage: "auth", message: ...}` progress events on
/// `progress_event` as the flow advances (opening page → waiting →
/// exchanging code) and returns the issued token set on success. Callers
/// that need a terminal "done" event must emit it themselves after this
/// returns — login and export use different final-stage payloads.
///
/// # Errors
/// - "Configuration error" if `SC_CLIENT_ID` / `SC_CLIENT_SECRET` are missing
/// - "Callback listener error" if the localhost redirect port is taken
/// - "Could not open login window" / "Could not open browser" if the consent
///   page cannot be shown
/// - "Login window was closed..." if the user aborts the in-app flow
/// - "Task join error" / "Callback error" if the local HTTP listener fails
/// - "Token exchange failed" if SoundCloud rejects the auth code
async fn ensure_oauth_token(
    app: &tauri::AppHandle,
    progress_event: &str,
    surface: AuthSurface,
) -> Result<ScTokenSet, String> {
    // Step 1: Generate auth URL with PKCE
    let (auth_url, code_verifier) =
        soundcloud_client::get_auth_url().map_err(|e| format!("Configuration error: {}", e))?;

    // Bind the redirect listener BEFORE the consent page opens — an embedded
    // webview can reach the redirect faster than a cold browser launch.
    let listener = soundcloud_client::bind_callback_listener()
        .map_err(|e| format!("Callback listener error: {}", e))?;

    let finished = Arc::new(AtomicBool::new(false));
    let cancelled = Arc::new(AtomicBool::new(false));

    let opening = match surface {
        AuthSurface::InApp => "Opening SoundCloud login window...",
        AuthSurface::ExternalBrowser => "Opening browser for login...",
    };
    log::info!("[SoundCloud] {}", opening);
    let _ = app.emit(
        progress_event,
        serde_json::json!({ "stage": "auth", "message": opening }),
    );

    match surface {
        AuthSurface::InApp => open_auth_window(
            app,
            &auth_url,
            Arc::clone(&finished),
            Arc::clone(&cancelled),
        )?,
        AuthSurface::ExternalBrowser => {
            if let Err(e) = open::that(&auth_url) {
                return Err(format!("Could not open browser: {}", e));
            }
        }
    }

    // Step 2: Wait for OAuth callback
    let _ = app.emit(
        progress_event,
        serde_json::json!({
            "stage": "auth", "message": "Waiting for authorization..."
        }),
    );
    let callback =
        tokio::task::spawn_blocking(move || soundcloud_client::accept_callback(listener))
            .await
            .map_err(|e| format!("Task join error: {}", e))?;

    finished.store(true, Ordering::SeqCst);
    if surface == AuthSurface::InApp {
        close_auth_window(app);
    }
    if cancelled.load(Ordering::SeqCst) {
        return Err("Login window was closed before authorization completed.".to_string());
    }
    let code = callback.map_err(|e| format!("Callback error: {}", e))?;

    // Step 3: Exchange code for access token
    let _ = app.emit(
        progress_event,
        serde_json::json!({
            "stage": "auth", "message": "Exchanging code for token..."
        }),
    );
    let tokens = soundcloud_client::exchange_code_for_token(&code, &code_verifier)
        .await
        .map_err(|e| format!("Token exchange failed: {}", e))?;

    Ok(tokens)
}

/// Run the full SoundCloud OAuth 2.1 + PKCE flow and return the issued token set.
///
/// `mode` picks the consent surface: `"browser"` (or `"external"`) uses the OS
/// browser, anything else — including an omitted value — keeps the in-app
/// window. The frontend passes the user's `sc_auth_mode` setting here.
///
/// Returns `{access_token, refresh_token, expires_in}`. The caller hands all
/// three to the Python sidecar (`POST /api/soundcloud/auth-token`), which stores
/// them in the OS keyring and owns renewal from then on — that is what makes the
/// login survive a restart. Nothing here is logged.
///
/// Delegates to `ensure_oauth_token` for the actual handshake, then emits a
/// final `{stage: "done", message: "Authorization successful."}` on
/// `sc-login-progress` so the frontend knows it's safe to call subsequent
/// SC endpoints.
///
/// # Errors
/// Propagates every variant from `ensure_oauth_token`: "Configuration error"
/// (missing client credentials), "Callback listener error" (redirect port
/// taken), "Could not open login window" / "Could not open browser",
/// "Login window was closed..." (user abort), "Task join error" / "Callback
/// error" (local listener failure), "Token exchange failed" (SoundCloud
/// rejected the auth code).
#[tauri::command]
async fn login_to_soundcloud(
    app: tauri::AppHandle,
    mode: Option<String>,
) -> Result<ScTokenSet, String> {
    let tokens = ensure_oauth_token(&app, "sc-login-progress", AuthSurface::from_opt(mode)).await?;

    log::info!(
        "[SoundCloud] ✓ Authorization successful (refreshable: {}).",
        tokens.refresh_token.is_some()
    );
    let _ = app.emit(
        "sc-login-progress",
        serde_json::json!({
            "stage": "done", "message": "Authorization successful."
        }),
    );

    Ok(tokens)
}

#[derive(Deserialize)]
struct ExportTrack {
    artist: String,
    title: String,
    duration_ms: u64,
}

/// Create a SoundCloud playlist from `tracks` and return a summary string.
///
/// Delegates the OAuth handshake to `ensure_oauth_token`, then searches SC
/// for each `(artist, title)` pair using a duration heuristic. Tracks that
/// didn't match are listed in the returned summary.
///
/// Stages emitted on the `sc-export-progress` event:
/// - `auth`: OAuth flow (three sub-stages from `ensure_oauth_token`)
/// - `searching`: per-track lookup `{current, total, message, trackName}`
/// - `creating`: final playlist POST
///
/// # Errors
/// - All `ensure_oauth_token` errors are propagated
/// - "Playlist creation failed (...)" if SoundCloud rejects the create
/// - "No tracks were found on SoundCloud" if every search came back empty
#[tauri::command]
async fn export_to_soundcloud(
    app: tauri::AppHandle,
    playlist_name: String,
    tracks: Vec<ExportTrack>,
    mode: Option<String>,
) -> Result<String, String> {
    let sc_tracks: Vec<Track> = tracks
        .into_iter()
        .map(|t| Track {
            artist: t.artist,
            title: t.title,
            duration_ms: t.duration_ms,
        })
        .collect();

    let tokens =
        ensure_oauth_token(&app, "sc-export-progress", AuthSurface::from_opt(mode)).await?;
    log::info!("[SoundCloud] ✓ Access token received.");

    // Step 4: Search tracks and create playlist
    let result = soundcloud_client::search_and_create_playlist(
        &tokens.access_token,
        &playlist_name,
        sc_tracks,
        Some(app),
    )
    .await
    .map_err(|e| format!("Playlist creation failed: {}", e))?;

    if result.failed_tracks.is_empty() {
        Ok(format!(
            "Playlist '{}' exported to SoundCloud! (All {} tracks)",
            playlist_name, result.success_count
        ))
    } else {
        // Return a detailed report of failures
        let failed_list = result.failed_tracks.join("\n- ");
        Ok(format!(
            "Exported {} tracks.\n\nFailed to find {} tracks:\n- {}",
            result.success_count,
            result.failed_tracks.len(),
            failed_list
        ))
    }
}

fn main() {
    // Initialise the global logger backend (stderr, default INFO level).
    // Without this every `log::info!` / `log::warn!` / `log::error!` macro
    // elsewhere in the crate would be a no-op. RUST_LOG env var overrides
    // the default — e.g. `RUST_LOG=debug` for verbose dev builds.
    env_logger::Builder::new()
        .filter_level(log::LevelFilter::Info)
        .parse_default_env()
        .init();

    // Robust .env loading: search in current and parent dirs
    match dotenvy::dotenv() {
        Ok(path) => log::info!("[LibraryManagementSystem] Found .env at: {:?}", path),
        Err(_) => log::info!(
            "[LibraryManagementSystem] No .env file found. Using system environment variables."
        ),
    }

    tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_fs::init())
        .manage(AudioCommandState(Mutex::new(AudioController::default())))
        .manage(SessionToken(Arc::new(Mutex::new(String::new()))))
        .manage(RestartInFlight(Arc::new(AtomicBool::new(false))))
        .invoke_handler(tauri::generate_handler![
            close_splashscreen,
            login_to_soundcloud,
            export_to_soundcloud,
            load_audio,
            get_3band_waveform,
            list_audio_devices,
            start_project_export,
            fingerprint_track,
            fingerprint_batch,
            get_session_token,
            restart_backend
        ])
        .setup(|app| {
            #[cfg(not(debug_assertions))]
            {
                app.manage(SidecarProcess(Mutex::new(None)));
                let run = spawn_sidecar(app.handle())?;
                *app.state::<SidecarProcess>()
                    .0
                    .lock()
                    .unwrap_or_else(PoisonError::into_inner) = Some(run);
            }

            #[cfg(debug_assertions)]
            {
                // The dev backend's stdout reader feeds the shared
                // SessionToken state registered above.
                let token_state: State<SessionToken> = app.state::<SessionToken>();
                spawn_dev_backend(app.handle(), token_state.0.clone());
            }

            #[cfg(desktop)]
            spawn_window_watchdog(app.handle());

            Ok(())
        })
        .build(tauri::generate_context!())
        .unwrap_or_else(|err| {
            // Last-resort fatal exit path. We deliberately use `eprintln!`
            // rather than `log::error!` here — the logger backend may have
            // failed to come up, or its sink could be the very thing that
            // crashed the Builder. Writing directly to stderr is the most
            // reliable channel we have to surface the error before the
            // process exits non-zero. This is the only println/eprintln
            // outside `#[cfg(test)]` in the crate, by design.
            eprintln!("[fatal] error while building tauri application: {err}");
            std::process::exit(1);
        })
        .run(|app_handle, event| {
            if let tauri::RunEvent::Exit = event {
                stop_backend_on_exit(app_handle);
            }
        });
}

#[cfg(test)]
mod sidecar_name_tests {
    use super::SIDECAR_NAME;

    const TAURI_CONF: &str = include_str!("../tauri.conf.json");
    const CAPABILITY: &str = include_str!("../capabilities/main.json");
    const BACKEND_SPEC: &str = include_str!("../../backend.spec");

    fn expected_bin_path() -> String {
        format!("binaries/{SIDECAR_NAME}")
    }

    #[test]
    fn external_bin_matches_sidecar_name() {
        let conf: serde_json::Value = serde_json::from_str(TAURI_CONF).expect("tauri.conf.json");
        let bins: Vec<&str> = conf["bundle"]["externalBin"]
            .as_array()
            .expect("bundle.externalBin array")
            .iter()
            .filter_map(|v| v.as_str())
            .collect();
        assert_eq!(bins, vec![expected_bin_path().as_str()]);
    }

    /// The sidecar is spawned from Rust, which needs no capability. A process
    /// permission here would only let webview JS start programs — a second
    /// backend, for one, which overwrites the session-token file.
    #[test]
    fn capability_lets_the_webview_start_no_process() {
        let cap: serde_json::Value =
            serde_json::from_str(CAPABILITY).expect("capabilities/main.json");
        let process_permissions: Vec<&str> = cap["permissions"]
            .as_array()
            .expect("permissions array")
            .iter()
            .filter_map(|p| p.as_str().or_else(|| p["identifier"].as_str()))
            .filter(|id| {
                matches!(
                    *id,
                    "shell:allow-spawn"
                        | "shell:allow-execute"
                        | "shell:allow-kill"
                        | "shell:allow-stdin-write"
                )
            })
            .collect();
        assert!(
            process_permissions.is_empty(),
            "capabilities/main.json grants the webview {process_permissions:?}"
        );
    }

    #[test]
    fn pyinstaller_spec_builds_sidecar_name() {
        let needle = format!("name='{SIDECAR_NAME}'");
        assert!(
            BACKEND_SPEC.contains(&needle),
            "backend.spec must build {needle} so the binary matches externalBin"
        );
    }
}

#[cfg(test)]
mod restart_tests {
    use super::*;

    fn token() -> Arc<Mutex<String>> {
        Arc::new(Mutex::new(String::new()))
    }

    #[test]
    fn a_restart_takes_the_new_sidecars_banner() {
        let tok = token();
        assert!(try_capture_token("LMS_TOKEN=first", &tok));
        assert!(try_capture_token("LMS_TOKEN=second", &tok));
        assert_eq!(
            *tok.lock().unwrap(),
            "first",
            "one run keeps its first banner"
        );

        clear_session_token(&tok);
        assert!(!token_captured(&tok));
        assert!(try_capture_token("LMS_TOKEN=second", &tok));
        assert!(token_captured(&tok));
        assert_eq!(*tok.lock().unwrap(), "second");
    }

    #[test]
    fn clearing_survives_a_poisoned_lock() {
        let tok = token();
        assert!(try_capture_token("LMS_TOKEN=old", &tok));
        let poisoner = Arc::clone(&tok);
        let _ = std::thread::spawn(move || {
            let _guard = poisoner.lock().unwrap();
            panic!("poison the token lock");
        })
        .join();
        assert!(tok.is_poisoned());
        clear_session_token(&tok);
        assert!(tok
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .is_empty());
    }

    /// An unconfigured Python pipe writes cp1252: the backend's startup line
    /// `FolderWatcher initialised — ...` carries `0x97`. The reader used to stop
    /// there, which closed the pipe and flagged the starting backend as exited.
    #[test]
    fn a_line_that_is_not_utf8_neither_ends_the_output_nor_hides_the_token() {
        let tok = token();
        let mut logged = Vec::new();
        let stdout: &[u8] =
            b"LMS_TOKEN=abc\r\nFolderWatcher initialised \x97 no folders.\nlater\r\nlast, no newline";
        forward_lines(stdout, |line| {
            if !try_capture_token(line, &tok) {
                logged.push(line.to_string());
            }
        });
        assert_eq!(*tok.lock().unwrap(), "abc");
        assert_eq!(
            logged,
            [
                "FolderWatcher initialised \u{FFFD} no folders.",
                "later",
                "last, no newline"
            ]
        );
    }

    #[test]
    fn a_second_restart_is_refused_until_the_first_ends() {
        let flag = Arc::new(AtomicBool::new(false));
        let first = RestartGuard::acquire(&flag);
        assert!(first.is_some());
        assert!(RestartGuard::acquire(&flag).is_none());
        drop(first);
        assert!(RestartGuard::acquire(&flag).is_some());
    }

    #[test]
    fn only_an_unrequested_unclean_exit_is_reported() {
        assert!(is_unexpected_exit(false, Some(1)));
        assert!(is_unexpected_exit(false, None));
        assert!(
            !is_unexpected_exit(false, Some(0)),
            "took a shutdown request"
        );
        assert!(
            !is_unexpected_exit(true, Some(1)),
            "restart or app exit killed it"
        );
    }

    #[test]
    fn a_port_counts_as_free_only_once_its_listener_is_gone() {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").expect("bind");
        let port = listener.local_addr().expect("local addr").port();
        let mut busy_checks = 0;
        assert!(
            !wait_port_free(port, Duration::from_millis(300), || busy_checks += 1),
            "a listener that stays keeps the port taken"
        );
        assert!(busy_checks > 0);

        let mut held = Some(listener);
        assert!(
            wait_port_free(port, Duration::from_secs(5), || {
                held.take();
            }),
            "the listener closed on the first busy check"
        );
        assert!(held.is_none());
    }

    #[test]
    fn wait_until_reports_whether_the_condition_came_true() {
        assert!(wait_until(Duration::from_millis(10), || true));
        assert!(!wait_until(Duration::from_millis(60), || false));
        let mut polls = 0;
        assert!(wait_until(Duration::from_secs(2), || {
            polls += 1;
            polls == 3
        }));
    }
}
