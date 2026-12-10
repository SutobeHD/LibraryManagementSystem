// soundcloud_client.rs
// SoundCloud OAuth 2.1 + PKCE Client for RB_Editor_Pro
// This module handles authentication, track searching, and playlist creation.
//
// Error type alias for convenience — uses Send + Sync so errors can cross
// thread boundaries (required by tokio::task::spawn_blocking).

use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use base64::Engine;
use rand::RngCore;
use reqwest::Client;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::io::{BufRead, BufReader, Write};
use std::net::TcpListener;
use tauri::Emitter;
use url::Url;

/// Typed error enum for the SoundCloud client.
///
/// Replaces the previous `Box<dyn Error + Send + Sync>` alias so call sites
/// in this crate can match on a finite set of variants (transient network,
/// permanent OAuth/auth, malformed input) instead of stringifying and
/// re-parsing. `Send + Sync` is preserved via the derived impls so values
/// can still cross thread boundaries (required by
/// `tokio::task::spawn_blocking`).
#[derive(thiserror::Error, Debug)]
pub enum ScError {
    /// HTTP transport / TLS / DNS failures from reqwest.
    #[error("HTTP error: {0}")]
    Network(#[from] reqwest::Error),

    /// Filesystem / socket / pipe failures (TcpListener, BufReader, write_all).
    #[error("I/O error: {0}")]
    Io(#[from] std::io::Error),

    /// Ad-hoc / domain errors — auth-flow failures, missing query params,
    /// non-2xx responses from the SC API, configuration problems. Kept as a
    /// catch-all so the existing `format!(...).into()` and `"...".into()`
    /// patterns at call sites compile unchanged.
    #[error("{0}")]
    Other(String),
}

impl From<String> for ScError {
    fn from(s: String) -> Self {
        ScError::Other(s)
    }
}

impl From<&str> for ScError {
    fn from(s: &str) -> Self {
        ScError::Other(s.to_string())
    }
}

// ---------------------------------------------------------------------------
// Configuration
// ---------------------------------------------------------------------------
// SECURITY: Credentials are loaded from the user's environment at runtime.
// They never live in source code. Each user/tester registers their own
// SoundCloud app and provides their own values via .env (see .env.example).
//
// On a fresh checkout with no .env, the helpers below return Err and the
// auth flow refuses to start — we never silently fall back to a baked-in
// credential.
fn get_client_id() -> Result<String, String> {
    std::env::var("SOUNDCLOUD_CLIENT_ID").map_err(|_| {
        "SOUNDCLOUD_CLIENT_ID is not set. Copy .env.example to .env and \
         fill in your own SoundCloud app credentials."
            .to_string()
    })
}

fn get_client_secret() -> Result<String, String> {
    std::env::var("SOUNDCLOUD_CLIENT_SECRET").map_err(|_| {
        "SOUNDCLOUD_CLIENT_SECRET is not set. Copy .env.example to .env and \
         fill in your own SoundCloud app credentials."
            .to_string()
    })
}

// Localhost callback port. Override with SOUNDCLOUD_REDIRECT_URI if you
// registered a different redirect on your SoundCloud app.
fn get_redirect_uri() -> String {
    std::env::var("SOUNDCLOUD_REDIRECT_URI")
        .unwrap_or_else(|_| "http://127.0.0.1:5001/callback".to_string())
}
const AUTH_URL: &str = "https://secure.soundcloud.com/authorize";
const TOKEN_URL: &str = "https://secure.soundcloud.com/oauth/token";
const API_BASE: &str = "https://api.soundcloud.com";

// ---------------------------------------------------------------------------
// Data types
// ---------------------------------------------------------------------------

/// Represents a track to be searched on SoundCloud.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Track {
    pub artist: String,
    pub title: String,
    pub duration_ms: u64,
}

/// Response from the SoundCloud token endpoint.
#[derive(Debug, Deserialize)]
struct TokenResponse {
    access_token: String,
    #[allow(dead_code)]
    token_type: String,
    expires_in: Option<u64>,
    refresh_token: Option<String>,
}

/// The full result of an OAuth token exchange, on its way to the Python sidecar.
///
/// SoundCloud access tokens live about an hour. Dropping `refresh_token` here is
/// what used to force a browser re-login on every restart, so all three fields
/// travel to the backend, which owns renewal from then on.
///
/// This type crosses the Tauri IPC boundary. It is never logged — not the access
/// token, not the refresh token, not redacted — and `Debug` is deliberately not
/// derived so it cannot land in a log line by accident.
#[derive(Clone, Serialize)]
pub struct ScTokenSet {
    pub access_token: String,
    /// `None` when SoundCloud issued no refresh token: the session then simply
    /// expires instead of renewing, and the UI has to say so.
    pub refresh_token: Option<String>,
    /// Seconds the access token is valid for, as reported by SoundCloud.
    pub expires_in: Option<u64>,
}

/// A single track item returned by the SoundCloud search API.
#[derive(Debug, Deserialize)]
struct SearchResultItem {
    id: u64,
    duration: u64,
    title: Option<String>,
    #[serde(default)]
    user: Option<SearchResultUser>,
}

/// The uploader of a search result.
#[derive(Debug, Deserialize)]
struct SearchResultUser {
    username: Option<String>,
}

/// One page of `GET /me/playlists?linked_partitioning=true`.
#[derive(Debug, Deserialize)]
struct PlaylistPage {
    #[serde(default)]
    collection: Vec<PlaylistSummary>,
    next_href: Option<String>,
}

#[derive(Debug, Deserialize)]
struct PlaylistSummary {
    id: u64,
    title: Option<String>,
}

/// Request body for creating a SoundCloud playlist.
#[derive(Debug, Serialize)]
struct CreatePlaylistRequest {
    playlist: PlaylistData,
}

#[derive(Debug, Serialize)]
struct PlaylistData {
    pub title: String,
    pub sharing: String,
    pub tracks: Vec<TrackRef>,
}

#[derive(Debug, Serialize)]
struct TrackRef {
    pub id: String,
}

// ---------------------------------------------------------------------------
// PKCE helpers
// ---------------------------------------------------------------------------

/// Generates a cryptographically random code verifier (43-128 chars, base64url).
fn generate_code_verifier() -> String {
    let mut buf = [0u8; 96]; // 96 bytes → 128 base64url chars
    rand::rng().fill_bytes(&mut buf);
    URL_SAFE_NO_PAD.encode(buf)
}

/// Derives the code challenge from a code verifier using S256.
fn generate_code_challenge(verifier: &str) -> String {
    let mut hasher = Sha256::new();
    hasher.update(verifier.as_bytes());
    let hash = hasher.finalize();
    URL_SAFE_NO_PAD.encode(hash)
}

// ---------------------------------------------------------------------------
// Public API
// ---------------------------------------------------------------------------

/// Generates the SoundCloud authorization URL and the associated PKCE code verifier.
///
/// # Returns
/// A tuple `(authorization_url, code_verifier)`.
/// The caller must store `code_verifier` and pass it to `exchange_code_for_token` later.
pub fn get_auth_url() -> Result<(String, String), String> {
    let cid = get_client_id()?;
    if cid.is_empty() {
        return Err(
            "SOUNDCLOUD_CLIENT_ID is empty. Copy .env.example to .env and \
             register your own SoundCloud app at https://soundcloud.com/you/apps."
                .to_string(),
        );
    }

    let redirect_uri = get_redirect_uri();
    let code_verifier = generate_code_verifier();
    let code_challenge = generate_code_challenge(&code_verifier);
    let state = generate_code_verifier()[..16].to_string(); // Random state string

    let mut url = Url::parse(AUTH_URL).expect("Invalid AUTH_URL constant");
    url.query_pairs_mut()
        .append_pair("response_type", "code")
        .append_pair("client_id", &cid)
        .append_pair("redirect_uri", &redirect_uri)
        .append_pair("code_challenge", &code_challenge)
        .append_pair("code_challenge_method", "S256")
        .append_pair("state", &state);

    let final_url = url.to_string();
    log::info!("[SoundCloud] Auth URL generated (state: {})", state);

    Ok((final_url, code_verifier))
}

/// Exchanges an authorization code for a token set using the PKCE code verifier.
///
/// # Arguments
/// * `code` – The authorization code received in the callback.
/// * `code_verifier` – The PKCE code verifier generated alongside the auth URL.
///
/// # Returns
/// The access token plus the refresh token and lifetime SoundCloud issued with it.
///
/// # Errors
/// - `ScError::Other` if the client credentials are missing from the environment
/// - `ScError::Other` if SoundCloud answers non-2xx ("Token exchange failed")
/// - `ScError::Network` on transport failure or an unparseable token body
pub async fn exchange_code_for_token(
    code: &str,
    code_verifier: &str,
) -> Result<ScTokenSet, ScError> {
    let client = Client::new();
    let cid = get_client_id().map_err(|e| -> ScError { e.into() })?;
    let csec = get_client_secret().map_err(|e| -> ScError { e.into() })?;
    let redirect_uri = get_redirect_uri();

    let params = [
        ("grant_type", "authorization_code"),
        ("client_id", &cid),
        ("client_secret", &csec),
        ("redirect_uri", &redirect_uri),
        ("code", code),
        ("code_verifier", code_verifier),
    ];

    let resp = client.post(TOKEN_URL).form(&params).send().await?;

    if !resp.status().is_success() {
        let status = resp.status();
        let body = resp.text().await.unwrap_or_default();
        return Err(format!("Token exchange failed ({}): {}", status, body).into());
    }

    let token_resp: TokenResponse = resp.json().await?;
    Ok(ScTokenSet {
        access_token: token_resp.access_token,
        refresh_token: token_resp.refresh_token,
        expires_in: token_resp.expires_in,
    })
}

/// Minimum title similarity for a search result to count as the local track. Same rule as
/// the library-side matcher (`app/external_track_match.py`): an equal normalised title
/// scores 1.0, otherwise the `difflib.SequenceMatcher` ratio of the combined
/// `artist - title` strings has to reach this.
const TITLE_MATCH_THRESHOLD: f64 = 0.65;

/// Lengths further apart than this are different recordings. An unknown length (0) never
/// rules a result out — the title still has to match.
const LENGTH_TOLERANCE_MS: u64 = 10_000;

/// Lowercase, trim, drop every char that is neither a word char nor whitespace
/// (`re.sub(r"[^\w\s]", "", title.lower().strip())` on the Python side).
fn normalize_title(title: &str) -> String {
    title
        .to_lowercase()
        .trim()
        .chars()
        .filter(|c| c.is_alphanumeric() || *c == '_' || c.is_whitespace())
        .collect()
}

/// Characters in the Ratcliff/Obershelp matching blocks of `a` and `b`: the longest common
/// block (earliest in `a`, then in `b`), plus the same on both sides of it.
fn matching_chars(a: &[char], b: &[char]) -> usize {
    if a.is_empty() || b.is_empty() {
        return 0;
    }
    let (mut best_i, mut best_j, mut best_len) = (0, 0, 0);
    let mut prev = vec![0usize; b.len() + 1];
    for (i, ca) in a.iter().enumerate() {
        let mut cur = vec![0usize; b.len() + 1];
        for (j, cb) in b.iter().enumerate() {
            if ca == cb {
                cur[j + 1] = prev[j] + 1;
                if cur[j + 1] > best_len {
                    best_len = cur[j + 1];
                    best_i = i + 1 - best_len;
                    best_j = j + 1 - best_len;
                }
            }
        }
        prev = cur;
    }
    if best_len == 0 {
        return 0;
    }
    best_len
        + matching_chars(&a[..best_i], &b[..best_j])
        + matching_chars(&a[best_i + best_len..], &b[best_j + best_len..])
}

/// `difflib.SequenceMatcher(None, a, b).ratio()` (no junk heuristic — titles are short).
fn similarity(a: &str, b: &str) -> f64 {
    let a: Vec<char> = a.chars().collect();
    let b: Vec<char> = b.chars().collect();
    let total = a.len() + b.len();
    if total == 0 {
        return 1.0;
    }
    2.0 * matching_chars(&a, &b) as f64 / total as f64
}

/// How well a search result's title (and uploader) fits the local track, 0..1.
///
/// SoundCloud titles often carry the artist ("Artist - Title"), so the local
/// `artist - title` is compared with the bare SC title and with `uploader - title`.
fn title_score(track: &Track, sc_title: &str, sc_user: &str) -> f64 {
    let local_norm = normalize_title(&track.title);
    if local_norm.is_empty() {
        return 0.0;
    }
    if local_norm == normalize_title(sc_title) {
        return 1.0;
    }
    let local = format!("{} - {}", track.artist, track.title).to_lowercase();
    let with_user = format!("{} - {}", sc_user, sc_title).to_lowercase();
    similarity(&local, &sc_title.to_lowercase()).max(similarity(&local, &with_user))
}

/// The best search result for `track`: the title has to fit (see [`title_score`]) and the
/// length be within [`LENGTH_TOLERANCE_MS`]; the best title wins, then the closest length.
fn pick_result(track: &Track, results: &[SearchResultItem]) -> Option<u64> {
    let mut best: Option<(u64, f64, u64)> = None; // (id, title score, length diff)
    for item in results {
        let known = track.duration_ms > 0 && item.duration > 0;
        let diff = if known {
            item.duration.abs_diff(track.duration_ms)
        } else {
            0
        };
        if diff > LENGTH_TOLERANCE_MS {
            continue;
        }
        let user = item
            .user
            .as_ref()
            .and_then(|u| u.username.as_deref())
            .unwrap_or("");
        let score = title_score(track, item.title.as_deref().unwrap_or(""), user);
        if score < TITLE_MATCH_THRESHOLD {
            continue;
        }
        let better = match best {
            None => true,
            Some((_, best_score, best_diff)) => {
                score > best_score || (score == best_score && diff < best_diff)
            }
        };
        if better {
            best = Some((item.id, score, diff));
        }
    }
    best.map(|(id, _, _)| id)
}

/// Searches for a single track on SoundCloud by artist and title.
///
/// `base` is the API root: [`API_BASE`], or a fake server in the tests. A result counts
/// only when its title fits the local one and its length is within 10 s (see
/// [`pick_result`]) — the length alone picked other tracks of a similar length.
///
/// # Returns
/// `Some(track_id)` if a match is found, `None` otherwise.
///
/// # Errors
/// - `ScError::Other` if SoundCloud answers non-2xx ("Track search failed")
/// - `ScError::Network` on transport failure or an unparseable result list
pub async fn search_track(base: &str, token: &str, track: &Track) -> Result<Option<u64>, ScError> {
    let client = Client::new();
    let query = format!("{} {}", track.artist, track.title);

    let url = format!("{}/tracks", base);
    let resp = client
        .get(&url)
        .query(&[("q", query.as_str()), ("limit", "10")])
        .header("Authorization", format!("OAuth {}", token))
        .send()
        .await?;

    if !resp.status().is_success() {
        let status = resp.status();
        let body = resp.text().await.unwrap_or_default();
        return Err(format!("Track search failed ({}): {}", status, body).into());
    }

    let results: Vec<SearchResultItem> = resp.json().await?;
    Ok(pick_result(track, &results))
}

/// Pages of `GET /me/playlists` followed at most; 200 playlists per page.
const MAX_PLAYLIST_PAGES: usize = 20;

/// The id of the account's playlist titled `name` (trimmed, case-insensitive), if any.
///
/// Read-only: lists the playlists of the logged-in account, follows `next_href` only on
/// `base` itself.
///
/// # Errors
/// - `ScError::Other` if SoundCloud answers non-2xx ("Could not list your SoundCloud playlists")
/// - `ScError::Network` on transport failure or an unparseable page
async fn find_own_playlist(base: &str, token: &str, name: &str) -> Result<Option<u64>, ScError> {
    let client = Client::new();
    let wanted = name.trim().to_lowercase();
    let mut url = format!(
        "{}/me/playlists?limit=200&linked_partitioning=true&show_tracks=false",
        base
    );
    for _ in 0..MAX_PLAYLIST_PAGES {
        let resp = client
            .get(&url)
            .header("Authorization", format!("OAuth {}", token))
            .send()
            .await?;
        if !resp.status().is_success() {
            let status = resp.status();
            return Err(format!("Could not list your SoundCloud playlists ({})", status).into());
        }
        let page: PlaylistPage = resp.json().await?;
        if let Some(hit) = page
            .collection
            .iter()
            .find(|p| p.title.as_deref().unwrap_or("").trim().to_lowercase() == wanted)
        {
            return Ok(Some(hit.id));
        }
        match page.next_href {
            Some(next) if next.starts_with(&format!("{}/", base)) => url = next,
            _ => return Ok(None),
        }
    }
    Ok(None)
}

/// Result of the export operation
#[derive(Debug, Serialize)]
pub struct ExportResult {
    pub success_count: usize,
    pub failed_tracks: Vec<String>,
}

/// Searches for each track sequentially (to avoid rate-limiting) and creates
/// a SoundCloud playlist with the found tracks.
///
/// Tracks that cannot be found are skipped and listed in [`ExportResult::failed_tracks`].
/// Refuses before any search when the account already holds a playlist of that name: a
/// second export used to create a second playlist of the same name.
///
/// # Errors
/// - "A SoundCloud playlist named ... already exists" — nothing searched, nothing created
/// - "Could not list your SoundCloud playlists" if the duplicate check cannot run
/// - "No tracks were found on SoundCloud." if every search came back empty
/// - "Playlist creation failed (...)" if SoundCloud rejects the create
pub async fn search_and_create_playlist(
    token: &str,
    playlist_name: &str,
    tracks: Vec<Track>,
    app_handle: Option<tauri::AppHandle>,
) -> Result<ExportResult, ScError> {
    search_and_create_playlist_at(API_BASE, token, playlist_name, tracks, app_handle).await
}

/// [`search_and_create_playlist`] against the API root `base`.
async fn search_and_create_playlist_at(
    base: &str,
    token: &str,
    playlist_name: &str,
    tracks: Vec<Track>,
    app_handle: Option<tauri::AppHandle>,
) -> Result<ExportResult, ScError> {
    if let Some(existing) = find_own_playlist(base, token, playlist_name).await? {
        log::info!(
            "[SoundCloud] Playlist '{}' exists already (id {}), export refused.",
            playlist_name,
            existing
        );
        return Err(format!(
            "A SoundCloud playlist named '{}' already exists. Delete or rename it on \
             SoundCloud, or rename the local playlist, then export again.",
            playlist_name
        )
        .into());
    }

    let mut found_ids: Vec<u64> = Vec::new();
    let mut failed_tracks: Vec<String> = Vec::new();

    // Search sequentially to respect SoundCloud rate limits
    for (i, track) in tracks.iter().enumerate() {
        let query = format!("{} {}", track.artist, track.title);
        let progress_msg = format!("Searching ({}/{}): {}", i + 1, tracks.len(), query);
        log::info!("[SoundCloud] {}", progress_msg);

        // Emit progress event
        if let Some(ref app) = app_handle {
            let _ = app.emit(
                "sc-export-progress",
                serde_json::json!({
                    "stage": "searching",
                    "current": i + 1,
                    "total": tracks.len(),
                    "message": progress_msg,
                    "trackName": format!("{} - {}", track.artist, track.title)
                }),
            );
        }

        match search_track(base, token, track).await {
            Ok(Some(id)) => {
                log::info!("[SoundCloud]   ✓ Found track ID {}", id);
                found_ids.push(id);
            }
            Ok(None) => {
                log::info!("[SoundCloud]   ✗ Not found, skipping.");
                failed_tracks.push(format!("{} - {}", track.artist, track.title));
            }
            Err(e) => {
                log::warn!("[SoundCloud]   ✗ Error: {}, skipping.", e);
                failed_tracks.push(format!("{} - {} (Error)", track.artist, track.title));
            }
        }

        // Small delay between requests to be extra safe with rate limits
        tokio::time::sleep(std::time::Duration::from_millis(300)).await;
    }

    if found_ids.is_empty() {
        return Err("No tracks were found on SoundCloud.".into());
    }

    let create_msg = format!(
        "Creating playlist '{}' with {} tracks...",
        playlist_name,
        found_ids.len()
    );
    log::info!("[SoundCloud] {}", create_msg);

    // Emit progress event for playlist creation
    if let Some(ref app) = app_handle {
        let _ = app.emit(
            "sc-export-progress",
            serde_json::json!({
                "stage": "creating",
                "message": create_msg,
                "trackCount": found_ids.len()
            }),
        );
    }

    // Build request body: Wrapper + Objects with String IDs
    let body = CreatePlaylistRequest {
        playlist: PlaylistData {
            title: playlist_name.to_string(),
            sharing: "private".to_string(),
            tracks: found_ids
                .iter()
                .map(|&id| TrackRef { id: id.to_string() })
                .collect(),
        },
    };

    let client = Client::builder()
        .user_agent("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
        .build()?;

    let url = format!("{}/playlists", base);
    let resp = client
        .post(&url)
        .header("Authorization", format!("OAuth {}", token))
        .header("Content-Type", "application/json") // Explicitly set it just in case
        .json(&body)
        .send()
        .await?;

    if !resp.status().is_success() {
        let status = resp.status();
        let body_text = resp.text().await.unwrap_or_default();
        return Err(format!("Playlist creation failed ({}): {}", status, body_text).into());
    }

    log::info!(
        "[SoundCloud] ✓ Playlist '{}' created successfully!",
        playlist_name
    );
    Ok(ExportResult {
        success_count: found_ids.len(),
        failed_tracks,
    })
}

// ---------------------------------------------------------------------------
// Local callback listener (waits for the OAuth redirect)
// ---------------------------------------------------------------------------

/// Port the OAuth redirect lands on. Parsed from the env-driven redirect URI
/// so a custom `SOUNDCLOUD_REDIRECT_URI` keeps listener + URL in sync.
pub fn callback_port() -> u16 {
    Url::parse(&get_redirect_uri())
        .ok()
        .and_then(|u| u.port())
        .unwrap_or(5001)
}

/// Bind the temporary callback server on 127.0.0.1.
///
/// Split from `accept_callback` on purpose: the caller binds *before* it opens
/// the consent page, so a fast redirect can never hit a port nobody listens on
/// yet. It also gives the caller a way to abort a pending `accept()` — a local
/// TCP connect to `callback_port()` unblocks it.
pub fn bind_callback_listener() -> Result<TcpListener, ScError> {
    let listener = TcpListener::bind(format!("127.0.0.1:{}", callback_port()))?;
    log::info!(
        "[SoundCloud] Waiting for OAuth callback on {}...",
        get_redirect_uri()
    );
    Ok(listener)
}

/// Waits for the OAuth callback on `listener`, extracts the `code` query
/// parameter, and returns it. Blocking — run it off the async runtime.
pub fn accept_callback(listener: TcpListener) -> Result<String, ScError> {
    // Accept only the first connection
    let (mut stream, _) = listener.accept()?;

    let mut reader = BufReader::new(stream.try_clone()?);
    let mut request_line = String::new();
    reader.read_line(&mut request_line)?;

    // Parse the code from e.g. "GET /callback?code=abc123 HTTP/1.1"
    let code = request_line
        .split_whitespace()
        .nth(1) // "/callback?code=abc123"
        .and_then(|path| Url::parse(&format!("http://localhost{}", path)).ok())
        .and_then(|url| {
            url.query_pairs()
                .find(|(k, _)| k == "code")
                .map(|(_, v)| v.to_string())
        })
        .ok_or_else(|| -> ScError { "No 'code' parameter found in the callback URL".into() })?;

    // Friendly callback page. We send Content-Length in BYTES (not chars) and
    // declare charset=utf-8 so the checkmark glyph renders correctly across
    // browsers — without the charset declaration, the browser falls back to
    // its locale encoding (often Windows-1252 / ISO-8859-1) and the multibyte
    // UTF-8 sequence gets mangled (e.g. "✓" → "âœ"").
    let response_body = r#"<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Crate Sync</title>
  <style>
    body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif;
           text-align: center; padding: 80px 20px; background: #0a0e17; color: #fff;
           margin: 0; min-height: 100vh; box-sizing: border-box; }
    .card { max-width: 460px; margin: 0 auto; padding: 48px 32px; border-radius: 16px;
            background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.08); }
    h1 { color: #f59e0b; margin: 0 0 16px 0; font-size: 28px; font-weight: 600; }
    p { color: #94a3b8; line-height: 1.6; margin: 0; }
    .check { font-size: 48px; margin-bottom: 24px; }
  </style>
</head>
<body>
  <div class="card">
    <div class="check">✓</div>
    <h1>Authorisation Successful</h1>
    <p>You can close this tab and return to the app.</p>
  </div>
</body>
</html>"#;
    let response = format!(
        "HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
        response_body.len(),
        response_body
    );
    stream.write_all(response.as_bytes())?;

    log::info!("[SoundCloud] ✓ Received authorization code.");
    Ok(code)
}

#[cfg(test)]
mod tests {
    //! The playlist export against a fake SoundCloud API on 127.0.0.1: the real
    //! one must not be called from a test (it creates a playlist on the account).
    use super::*;
    use std::io::Read;
    use std::sync::{Arc, Mutex};
    use std::thread::JoinHandle;

    /// One request the fake API received.
    struct Seen {
        line: String,
        auth: Option<String>,
        body: String,
    }

    type FakeSc = (String, Arc<Mutex<Vec<Seen>>>, JoinHandle<()>);

    /// Canned answers, each picked by the first key that occurs in the request line.
    #[derive(Default)]
    struct Canned {
        /// `GET /tracks` (else `[]`).
        search: Vec<(&'static str, &'static str)>,
        /// `GET /me/playlists` as `(key, status, body)` (else an empty page); `{base}` in a
        /// body becomes the fake's own address, for `next_href`.
        pages: Vec<(&'static str, &'static str, &'static str)>,
    }

    /// Fake API: `GET /me/playlists` and `GET /tracks` answer from `canned`,
    /// `POST /playlists` answers 201. One request per connection; the thread ends after
    /// `requests` of them.
    fn fake_sc_with(canned: Canned, requests: usize) -> FakeSc {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind fake SoundCloud");
        let base = format!("http://{}", listener.local_addr().expect("fake address"));
        let own_base = base.clone();
        let seen = Arc::new(Mutex::new(Vec::new()));
        let log = Arc::clone(&seen);
        let handle = std::thread::spawn(move || {
            for _ in 0..requests {
                let (mut stream, _) = listener.accept().expect("accept");
                let mut reader = BufReader::new(stream.try_clone().expect("clone stream"));
                let mut line = String::new();
                reader.read_line(&mut line).expect("request line");
                let (mut auth, mut len) = (None, 0usize);
                loop {
                    let mut header = String::new();
                    reader.read_line(&mut header).expect("header");
                    let header = header.trim_end();
                    if header.is_empty() {
                        break;
                    }
                    let (name, value) = header.split_once(':').unwrap_or((header, ""));
                    match name.to_ascii_lowercase().as_str() {
                        "authorization" => auth = Some(value.trim().to_string()),
                        "content-length" => len = value.trim().parse().unwrap_or(0),
                        _ => {}
                    }
                }
                let mut body = vec![0u8; len];
                reader.read_exact(&mut body).expect("body");
                let (status, payload) = if line.starts_with("GET /me/playlists") {
                    let hit = canned.pages.iter().find(|(key, _, _)| line.contains(key));
                    hit.map_or(
                        ("200 OK", r#"{"collection": []}"#.to_string()),
                        |(_, s, b)| (*s, b.replace("{base}", &own_base)),
                    )
                } else if line.starts_with("GET /tracks") {
                    let hit = canned.search.iter().find(|(key, _)| line.contains(key));
                    ("200 OK", hit.map_or("[]", |(_, json)| *json).to_string())
                } else if line.starts_with("POST /playlists") {
                    ("201 Created", r#"{"id": 999}"#.to_string())
                } else {
                    ("404 Not Found", "{}".to_string())
                };
                log.lock().expect("request log").push(Seen {
                    line: line.trim_end().to_string(),
                    auth,
                    body: String::from_utf8_lossy(&body).into_owned(),
                });
                let reply = format!(
                    "HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{payload}",
                    payload.len()
                );
                stream.write_all(reply.as_bytes()).expect("reply");
            }
        });
        (base, seen, handle)
    }

    fn fake_sc(search: Vec<(&'static str, &'static str)>, requests: usize) -> FakeSc {
        fake_sc_with(
            Canned {
                search,
                ..Canned::default()
            },
            requests,
        )
    }

    fn track(artist: &str, title: &str, duration_ms: u64) -> Track {
        Track {
            artist: artist.into(),
            title: title.into(),
            duration_ms,
        }
    }

    #[tokio::test]
    async fn export_checks_the_name_searches_each_track_and_creates_a_private_playlist() {
        let (base, seen, server) = fake_sc(
            vec![(
                "Elirith",
                r#"[{"id": 11, "duration": 304509, "title": "Elirith"}]"#,
            )],
            4,
        );
        let tracks = vec![
            track("Northline", "Elirith", 304_000),
            track("Nobody", "Nothing Here", 200_000),
        ];
        let result = search_and_create_playlist_at(&base, "tok", "acid setlist", tracks, None)
            .await
            .expect("export");
        server.join().expect("fake SoundCloud");

        assert_eq!(result.success_count, 1);
        assert_eq!(
            result.failed_tracks,
            vec!["Nobody - Nothing Here".to_string()]
        );
        let seen = seen.lock().expect("request log");
        assert!(
            seen[0].line.starts_with(
                "GET /me/playlists?limit=200&linked_partitioning=true&show_tracks=false "
            ),
            "{}",
            seen[0].line
        );
        assert!(
            seen[1]
                .line
                .starts_with("GET /tracks?q=Northline+Elirith&limit=10 "),
            "{}",
            seen[1].line
        );
        assert!(seen.iter().all(|s| s.auth.as_deref() == Some("OAuth tok")));
        assert!(
            seen[3].line.starts_with("POST /playlists "),
            "{}",
            seen[3].line
        );
        let body: serde_json::Value = serde_json::from_str(&seen[3].body).expect("json body");
        assert_eq!(body["playlist"]["title"], "acid setlist");
        assert_eq!(body["playlist"]["sharing"], "private");
        assert_eq!(
            body["playlist"]["tracks"],
            serde_json::json!([{"id": "11"}])
        );
    }

    /// The length alone used to decide: another title 0.1 s off beat the right one 9 s off.
    #[tokio::test]
    async fn the_pick_needs_a_matching_title() {
        let (base, _seen, server) = fake_sc(
            vec![(
                "Hollow",
                r#"[{"id": 1, "duration": 268000, "title": "Hollow"},
                    {"id": 2, "duration": 277100, "title": "Completely Different"}]"#,
            )],
            1,
        );
        let picked = search_track(&base, "tok", &track("bquadrat", "Hollow", 277_000))
            .await
            .expect("search");
        server.join().expect("fake SoundCloud");
        assert_eq!(picked, Some(1));
    }

    #[tokio::test]
    async fn only_other_titles_of_the_right_length_is_no_hit() {
        let (base, _seen, server) = fake_sc(
            vec![(
                "Hollow",
                r#"[{"id": 2, "duration": 277100, "title": "Completely Different"},
                    {"id": 3, "duration": 276000, "title": "Up 2 Pace", "user": {"username": "Ephoros"}}]"#,
            )],
            1,
        );
        let picked = search_track(&base, "tok", &track("bquadrat", "Hollow", 277_000))
            .await
            .expect("search");
        server.join().expect("fake SoundCloud");
        assert_eq!(picked, None);
    }

    #[test]
    fn pick_rules() {
        let item = |id: u64, duration: u64, title: &str, user: &str| SearchResultItem {
            id,
            duration,
            title: Some(title.into()),
            user: Some(SearchResultUser {
                username: Some(user.into()),
            }),
        };
        let hollow = track("bquadrat", "Hollow", 268_000);
        // Right title, other recording (30 s off): no hit.
        assert_eq!(
            pick_result(&hollow, &[item(1, 298_001, "Hollow", "x")]),
            None
        );
        // The equal title beats a decorated one that is closer in length.
        assert_eq!(
            pick_result(
                &hollow,
                &[
                    item(1, 268_000, "Hollow (Original Mix) [FREE DL]", "x"),
                    item(2, 270_000, "Hollow", "x"),
                ]
            ),
            Some(2)
        );
        // Equal titles: the closer length wins.
        assert_eq!(
            pick_result(
                &hollow,
                &[
                    item(1, 275_000, "Hollow", "x"),
                    item(2, 269_000, "Hollow", "x")
                ]
            ),
            Some(2)
        );
        // "Artist - Title" uploads and the uploader name count toward the title.
        let aesir = track("Northline", "ÆSIR", 359_000);
        assert_eq!(
            pick_result(&aesir, &[item(7, 359_758, "Northline - ÆSIR", "label")]),
            Some(7)
        );
        assert_eq!(
            pick_result(&aesir, &[item(8, 359_758, "ÆSIR (Live)", "Northline")]),
            Some(8)
        );
        // Unknown local length (TotalTime 0): the title alone decides.
        let unknown = track("bquadrat", "Hollow", 0);
        assert_eq!(
            pick_result(
                &unknown,
                &[item(1, 400_000, "Hollow", "x"), item(2, 0, "Other", "x")]
            ),
            Some(1)
        );
        // No local title: nothing to compare, no hit.
        assert_eq!(
            pick_result(
                &track("bquadrat", "", 268_000),
                &[item(1, 268_000, "Hollow", "x")]
            ),
            None
        );
    }

    /// `similarity` is `difflib.SequenceMatcher(None, a, b).ratio()` (values from Python).
    #[test]
    fn similarity_matches_python_sequencematcher() {
        let cases = [
            ("abcd", "bcde", 0.75),
            ("pale lantern - hollow", "hollow", 0.444_444_444_444_444_4),
            (
                " - hollow",
                "completely different",
                0.068_965_517_241_379_31,
            ),
            (
                "northline - æsir",
                "northline - northline - æsir",
                0.727_272_727_272_727_3,
            ),
            (
                "ephoros - the haze",
                "ephoros - up 2 pace",
                0.594_594_594_594_594_6,
            ),
            ("", "", 1.0),
            ("a", "", 0.0),
        ];
        for (a, b, want) in cases {
            assert!((similarity(a, b) - want).abs() < 1e-12, "{a:?} {b:?}");
        }
        assert_eq!(
            normalize_title("  Hollow (Original Mix)! "),
            "hollow original mix"
        );
    }

    #[tokio::test]
    async fn no_hit_at_all_creates_no_playlist() {
        let (base, seen, server) = fake_sc(vec![], 2);
        let err =
            search_and_create_playlist_at(&base, "tok", "x", vec![track("A", "B", 1000)], None)
                .await
                .expect_err("nothing found");
        server.join().expect("fake SoundCloud");
        assert_eq!(err.to_string(), "No tracks were found on SoundCloud.");
        assert_eq!(seen.lock().expect("request log").len(), 2);
    }

    /// A second export of the same playlist used to create a second SC playlist of that name.
    #[tokio::test]
    async fn re_export_of_an_existing_name_is_refused_before_any_search() {
        let (base, seen, server) = fake_sc_with(
            Canned {
                pages: vec![
                    (
                        "page=2",
                        "200 OK",
                        r#"{"collection": [{"id": 77, "title": " Acid Setlist "}], "next_href": null}"#,
                    ),
                    (
                        "limit=200",
                        "200 OK",
                        r#"{"collection": [{"id": 5, "title": "deep techno"}], "next_href": "{base}/me/playlists?page=2"}"#,
                    ),
                ],
                ..Canned::default()
            },
            2,
        );
        let err = search_and_create_playlist_at(
            &base,
            "tok",
            "acid setlist",
            vec![track("Northline", "Elirith", 304_000)],
            None,
        )
        .await
        .expect_err("duplicate name");
        server.join().expect("fake SoundCloud");
        assert!(
            err.to_string()
                .starts_with("A SoundCloud playlist named 'acid setlist' already exists."),
            "{err}"
        );
        let seen = seen.lock().expect("request log");
        let lines: Vec<&str> = seen.iter().map(|s| s.line.as_str()).collect();
        assert_eq!(lines.len(), 2, "{lines:?}");
        assert!(
            lines.iter().all(|l| l.starts_with("GET /me/playlists")),
            "{lines:?}"
        );
        assert!(lines[1].contains("page=2"), "{lines:?}");
    }

    #[tokio::test]
    async fn the_name_check_stays_on_the_api_host() {
        let (base, seen, server) = fake_sc_with(
            Canned {
                pages: vec![(
                    "limit=200",
                    "200 OK",
                    r#"{"collection": [], "next_href": "http://elsewhere.invalid/me/playlists?page=2"}"#,
                )],
                ..Canned::default()
            },
            1,
        );
        let found = find_own_playlist(&base, "tok", "acid setlist")
            .await
            .expect("list");
        server.join().expect("fake SoundCloud");
        assert_eq!(found, None);
        assert_eq!(seen.lock().expect("request log").len(), 1);
    }

    #[tokio::test]
    async fn a_failed_name_check_creates_nothing() {
        let (base, seen, server) = fake_sc_with(
            Canned {
                pages: vec![("limit=200", "401 Unauthorized", "{}")],
                ..Canned::default()
            },
            1,
        );
        let err = search_and_create_playlist_at(
            &base,
            "tok",
            "acid setlist",
            vec![track("Northline", "Elirith", 304_000)],
            None,
        )
        .await
        .expect_err("listing failed");
        server.join().expect("fake SoundCloud");
        assert_eq!(
            err.to_string(),
            "Could not list your SoundCloud playlists (401 Unauthorized)"
        );
        assert_eq!(seen.lock().expect("request log").len(), 1);
    }
}
