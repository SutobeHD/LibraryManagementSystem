// Item builders for every right-click menu in the app (shared/ContextMenu.jsx renders
// them). Pure: handlers come in as arguments — `a.copy` / `a.reveal` / `a.openUrl` are
// usually MENU_ACTIONS from menuActions.js plus the view's own callbacks — so node:test
// covers which items a surface shows, when they are disabled and what they call.
// Labels follow each view's language.
import {
    Activity,
    AlertTriangle,
    AudioLines,
    Check,
    CheckCircle2,
    Cloud,
    Copy,
    Edit2,
    ExternalLink,
    FileCheck,
    FileOutput,
    FilePlus,
    Flag,
    FolderOpen,
    FolderPlus,
    GitMerge,
    HardDrive,
    LogIn,
    ListMusic,
    Pause,
    Play,
    Plus,
    RefreshCw,
    RotateCw,
    Scissors,
    Sparkles,
    Tag,
    Trash2,
    Undo2,
    Upload,
    UserPlus,
    X,
    Zap,
} from 'lucide-react';
import { SEPARATOR, normalizeItems } from './contextMenuModel.js';

const sep = SEPARATOR;

export const trackIdOf = (t) => t?.id || t?.ID;
export const trackPathOf = (t) => t?.path || t?.Path || t?.Location || '';
export const artistTitle = (t) => `${t?.Artist || '?'} - ${t?.Title || '?'}`;

// ── Library: track rows (TrackTable) ─────────────────────────────────────────

/**
 * a: { play?, openInTrackEditor?, edit, editMeta, analyze, reveal, copy, similar?, openSoundCloud,
 *      assignArtist,
 *      contextActions? (array or fn(track)), playlists?, addToPlaylist?(pid, id),
 *      remove?(id), delete?(track) }
 */
export function trackMenuItems(track, a) {
    const id = trackIdOf(track);
    const path = trackPathOf(track);
    const extra =
        (typeof a.contextActions === 'function' ? a.contextActions(track) : a.contextActions) || [];
    const playlists = a.addToPlaylist ? a.playlists || [] : [];
    return normalizeItems([
        a.play && { id: 'play', label: 'Abspielen', icon: Play, onSelect: () => a.play(track) },
        a.openInTrackEditor && {
            id: 'track-editor',
            label: 'Im Track-Editor öffnen',
            icon: Flag,
            onSelect: () => a.openInTrackEditor(track),
        },
        {
            id: 'edit',
            label: 'Im Studio öffnen',
            icon: Scissors,
            onSelect: () => a.edit?.(track),
        },
        {
            id: 'edit-meta',
            label: 'Metadaten (BPM/Key)',
            icon: Tag,
            tone: 'info',
            onSelect: () => a.editMeta(track),
        },
        {
            id: 'analyze',
            label: 'Analysieren…',
            icon: Activity,
            disabled: !path,
            onSelect: () => a.analyze(track),
        },
        {
            id: 'reveal',
            label: 'Im Explorer zeigen',
            icon: FolderOpen,
            disabled: !path,
            onSelect: () => a.reveal(path),
        },
        {
            id: 'copy',
            label: '"Artist – Title" kopieren',
            icon: Copy,
            onSelect: () => a.copy(artistTitle(track)),
        },
        sep,
        a.similar && {
            id: 'similar',
            label: 'Ähnliche Tracks',
            icon: AudioLines,
            disabled: id == null,
            onSelect: () => a.similar(track),
        },
        {
            id: 'soundcloud',
            label: 'Auf SoundCloud öffnen',
            icon: Cloud,
            tone: 'soundcloud',
            onSelect: () => a.openSoundCloud(track),
        },
        {
            id: 'assign-artist',
            label: 'Artist zuordnen…',
            icon: UserPlus,
            disabled: track?.id == null && track?.ID == null,
            onSelect: () => a.assignArtist(track),
        },
        // View-specific actions (e.g. the artist page's exclude / re-role).
        sep,
        ...extra.map((x) => ({
            id: x.id,
            label: x.label,
            icon: x.icon,
            disabled: x.disabled,
            title: x.title,
            danger: x.danger,
            onSelect: () => x.onSelect(track),
        })),
        sep,
        playlists.length > 0 && {
            id: 'add-to-playlist',
            label: 'Add to Playlist',
            icon: Plus,
            tone: 'ok',
            searchable: true,
            searchPlaceholder: 'Suchen…',
            emptyLabel: 'Keine Playlist gefunden',
            children: playlists.map((pl) => ({
                id: `playlist-${pl.ID}`,
                label: pl.Name,
                icon: ListMusic,
                onSelect: () => a.addToPlaylist(pl.ID, id),
            })),
        },
        sep,
        a.remove && {
            id: 'remove-from-playlist',
            label: 'Remove from Playlist',
            icon: X,
            onSelect: () => a.remove(id),
        },
        sep,
        a.delete && {
            id: 'delete',
            label: 'Remove from Collection',
            icon: Trash2,
            danger: true,
            onSelect: () => a.delete(track),
        },
    ]);
}

// ── "Ähnliche Tracks" panel: result rows (similar/SimilarPanel) ───────────────

/** a: { play?(track), similar?(track), playlists, addToPlaylist(playlist, track) } */
export function similarRowMenuItems(track, a) {
    return normalizeItems([
        a.play && { id: 'play', label: 'Abspielen', icon: Play, onSelect: () => a.play(track) },
        a.similar && {
            id: 'similar',
            label: 'Ähnliche Tracks',
            icon: AudioLines,
            onSelect: () => a.similar(track),
        },
        sep,
        {
            id: 'add-to-playlist',
            label: 'Zur Playlist hinzufügen',
            icon: Plus,
            tone: 'ok',
            disabled: a.playlists.length === 0,
            title: a.playlists.length === 0 ? 'Keine Playlist vorhanden' : undefined,
            searchable: true,
            searchPlaceholder: 'Suchen…',
            emptyLabel: 'Keine Playlist gefunden',
            children: a.playlists.map((pl) => ({
                id: `playlist-${pl.ID}`,
                label: pl.Name,
                icon: ListMusic,
                onSelect: () => a.addToPlaylist(pl, track),
            })),
        },
    ]);
}

/** Column header: one check item per optional column; the menu stays open while toggling. */
export function columnMenuItems(columns, visible, toggle) {
    return columns
        .filter((c) => !c.fixed)
        .map((c) => ({
            id: `col-${c.id}`,
            label: c.label,
            checked: visible.has(c.id),
            keepOpen: true,
            onSelect: () => toggle(c.id),
        }));
}

// ── Library: playlist tree (PlaylistBrowser) ─────────────────────────────────

/** The Collection row and the empty tree area stand for the library root. */
export const isRootNode = (node) => String(node?.ID) === 'ROOT';

/**
 * a: { select, editSmart, rename, duplicate, exportXml, remove,
 *      createFolder(node), createPlaylist(node), createSmart(node) }
 * The root has no rename / duplicate / delete (they act on a real playlist row);
 * its XML export covers the whole collection.
 */
export function playlistMenuItems(node, a) {
    const root = isRootNode(node);
    const hasTracks = node.Type === '1' || node.Type === '4';
    return normalizeItems([
        hasTracks && {
            id: 'show-tracks',
            label: 'Tracks anzeigen',
            icon: ListMusic,
            onSelect: () => a.select(node),
        },
        node.Type === '4' && {
            id: 'edit-smart',
            label: 'Bedingungen bearbeiten',
            icon: Sparkles,
            onSelect: () => a.editSmart(node),
        },
        !root && { id: 'rename', label: 'Umbenennen', icon: Edit2, onSelect: () => a.rename(node) },
        !root && {
            id: 'duplicate',
            label: 'Duplizieren',
            icon: Plus,
            onSelect: () => a.duplicate(node),
        },
        {
            id: 'export-xml',
            label: root ? 'Export collection as Rekordbox XML' : 'Export as Rekordbox XML',
            icon: FileOutput,
            onSelect: () => a.exportXml(node),
        },
        !root && {
            id: 'delete',
            label: 'Löschen',
            icon: Trash2,
            danger: true,
            onSelect: () => a.remove(node),
        },
        sep,
        {
            id: 'new-folder',
            label: 'Neuer Ordner',
            icon: FolderPlus,
            onSelect: () => a.createFolder(node),
        },
        {
            id: 'new-playlist',
            label: 'Neue Playlist',
            icon: Plus,
            onSelect: () => a.createPlaylist(node),
        },
        {
            id: 'new-smart',
            label: 'Neue Smart-Playlist',
            icon: Sparkles,
            onSelect: () => a.createSmart(node),
        },
    ]);
}

// ── Library: label / album cards (MetadataView) ──────────────────────────────

/** a: { open, merge, copy } */
export function catalogItemMenuItems(item, a) {
    return normalizeItems([
        { id: 'open', label: 'Show tracks', icon: ListMusic, onSelect: () => a.open(item) },
        {
            id: 'merge',
            label: 'Merge / rename…',
            icon: GitMerge,
            onSelect: () => a.merge(item.name),
        },
        sep,
        { id: 'copy-name', label: 'Copy name', icon: Copy, onSelect: () => a.copy(item.name) },
    ]);
}

/** Empty area of the card grid. a: { refresh } */
export function catalogViewMenuItems({ loading }, a) {
    return [
        {
            id: 'refresh',
            label: 'Refresh',
            icon: RotateCw,
            disabled: loading,
            onSelect: a.refresh,
        },
    ];
}

// ── Ranking: source list ─────────────────────────────────────────────────────

/**
 * source: { name, folder?: bool, open?: bool }. Folders expand; everything else
 * starts a ranking run. a: { start, toggle, copy }
 */
export function rankingSourceMenuItems(source, a) {
    return normalizeItems([
        source.folder
            ? {
                  id: 'toggle',
                  label: source.open ? 'Collapse folder' : 'Expand folder',
                  icon: FolderOpen,
                  onSelect: a.toggle,
              }
            : { id: 'start', label: 'Start ranking', icon: Zap, onSelect: a.start },
        sep,
        { id: 'copy-name', label: 'Copy name', icon: Copy, onSelect: () => a.copy(source.name) },
    ]);
}

// ── Import manager (DownloadManagerView) ─────────────────────────────────────

/** a: { copy, reveal, openUrl } */
export function downloadTaskMenuItems(task, a) {
    const title = task.artist ? `${task.artist} - ${task.title || '?'}` : task.title || '';
    // Convert on import: the track is the new file, its original may be in the backup folder.
    const path = task.converted_path || task.file_path || '';
    const url = task._src === 'soundcloud' ? task.url || '' : '';
    return normalizeItems([
        title && {
            id: 'copy-title',
            label: 'Titel kopieren',
            icon: Copy,
            onSelect: () => a.copy(title),
        },
        path && {
            id: 'copy-path',
            label: 'Pfad kopieren',
            icon: Copy,
            onSelect: () => a.copy(path),
        },
        path && {
            id: 'reveal',
            label: 'Im Explorer zeigen',
            icon: FolderOpen,
            onSelect: () => a.reveal(path),
        },
        url && {
            id: 'open-url',
            label: 'Auf SoundCloud öffnen',
            icon: ExternalLink,
            tone: 'soundcloud',
            onSelect: () => a.openUrl(url),
        },
        task.error && {
            id: 'copy-error',
            label: 'Fehlermeldung kopieren',
            icon: AlertTriangle,
            onSelect: () => a.copy(task.error),
        },
    ]);
}

/** a: { refresh, toggleLive } */
export function downloadViewMenuItems({ live }, a) {
    return [
        { id: 'refresh', label: 'Aktualisieren', icon: RefreshCw, onSelect: a.refresh },
        {
            id: 'toggle-live',
            label: live ? 'Liste pausieren' : 'Live-Aktualisierung',
            icon: live ? Pause : Play,
            onSelect: a.toggleLive,
        },
    ];
}

// ── SoundCloud downloader ────────────────────────────────────────────────────

/** a: { copy, openUrl, reuse(url) } */
export function scTaskMenuItems(task, a) {
    const url = task.url || '';
    return normalizeItems([
        url && { id: 'copy-url', label: 'Copy URL', icon: Copy, onSelect: () => a.copy(url) },
        url && {
            id: 'open-url',
            label: 'Open on SoundCloud',
            icon: ExternalLink,
            tone: 'soundcloud',
            onSelect: () => a.openUrl(url),
        },
        url && {
            id: 'reuse-url',
            label: 'Put URL into the download field',
            icon: Upload,
            onSelect: () => a.reuse(url),
        },
    ]);
}

/** a: { openUrl, login } */
export function scViewMenuItems({ loggedIn, loggingIn }, a) {
    return [
        {
            id: 'open-soundcloud',
            label: 'Open SoundCloud',
            icon: ExternalLink,
            tone: 'soundcloud',
            onSelect: () => a.openUrl('https://soundcloud.com'),
        },
        {
            id: 'login',
            label: loggedIn ? 'Reconnect account' : 'Login with SoundCloud',
            icon: LogIn,
            disabled: loggingIn,
            onSelect: a.login,
        },
    ];
}

// ── USB export ───────────────────────────────────────────────────────────────

/**
 * state: { connected, registered, selected }. a: { select, copy, rename, eject,
 * deleteProfile } — rename / eject act on this device, not only on the selected one.
 */
export function usbDeviceMenuItems(device, state, a) {
    return normalizeItems([
        !state.selected && {
            id: 'select',
            label: 'Show details',
            icon: HardDrive,
            onSelect: () => a.select(device.device_id),
        },
        device.drive && {
            id: 'copy-drive',
            label: 'Copy drive path',
            icon: Copy,
            onSelect: () => a.copy(device.drive),
        },
        sep,
        state.connected && {
            id: 'rename',
            label: 'Rename drive…',
            icon: Edit2,
            onSelect: () => a.rename(device),
        },
        state.connected && {
            id: 'eject',
            label: 'Eject…',
            icon: Upload,
            onSelect: () => a.eject(device),
        },
        sep,
        state.registered && {
            id: 'delete-profile',
            label: 'Delete device profile…',
            icon: Trash2,
            danger: true,
            onSelect: () => a.deleteProfile(device.device_id),
        },
    ]);
}

/** a: { scan, syncAll } */
export function usbViewMenuItems({ scanning, syncing, connectedProfiles }, a) {
    return [
        {
            id: 'scan',
            label: 'Scan for devices',
            icon: RefreshCw,
            disabled: scanning,
            onSelect: a.scan,
        },
        {
            id: 'sync-all',
            label: 'Update all',
            icon: RotateCw,
            disabled: syncing || connectedProfiles === 0,
            onSelect: a.syncAll,
        },
    ];
}

// ── Duplicate finder ─────────────────────────────────────────────────────────

const pathsOf = (group) => (group?.duplicates || []).map((t) => t.path).filter(Boolean);

/** a: { open, copy } */
export function duplicateGroupMenuItems(group, a) {
    const paths = pathsOf(group);
    return normalizeItems([
        { id: 'open', label: 'Show group', icon: ListMusic, onSelect: a.open },
        paths.length > 0 && {
            id: 'copy-paths',
            label: `Copy ${paths.length} paths`,
            icon: Copy,
            onSelect: () => a.copy(paths.join('\n')),
        },
    ]);
}

/**
 * state: { isMaster, willRemove, live?, merged? }. a: { keep, toggleRemove?, copy, reveal }.
 * "Remove on merge" (live library: "Merge into the kept track", nothing is removed)
 * mirrors the card's tick; the master and a merged duplicate have none.
 */
export function duplicateTrackMenuItems(track, state, a) {
    const path = track.path || '';
    return normalizeItems([
        {
            id: 'keep',
            label: 'Keep this one',
            icon: CheckCircle2,
            disabled: state.isMaster || Boolean(state.merged),
            onSelect: a.keep,
        },
        !state.isMaster &&
            !state.merged &&
            a.toggleRemove && {
                id: 'remove-on-merge',
                label: state.live ? 'Merge into the kept track' : 'Remove on merge',
                checked: Boolean(state.willRemove),
                onSelect: a.toggleRemove,
            },
        sep,
        path && {
            id: 'reveal',
            label: 'Show in Explorer',
            icon: FolderOpen,
            onSelect: () => a.reveal(path),
        },
        path && { id: 'copy-path', label: 'Copy path', icon: Copy, onSelect: () => a.copy(path) },
    ]);
}

/** state: { scanning, cancelling, canCancel }. a: { scan, cancel? } */
export function duplicateViewMenuItems({ scanning, cancelling, canCancel }, a) {
    if (scanning && a.cancel) {
        return [
            {
                id: 'cancel',
                label: 'Cancel scan',
                icon: X,
                disabled: !canCancel || cancelling,
                onSelect: a.cancel,
            },
        ];
    }
    return [
        {
            id: 'scan',
            label: 'Scan library',
            icon: RefreshCw,
            disabled: scanning,
            onSelect: a.scan,
        },
    ];
}

// ── Format converter ─────────────────────────────────────────────────────────

/** state: { canDryRun, batchId, manifestPath }. a: { dryRun, reloadManifests, copy } */
export function formatConverterMenuItems(state, a) {
    return normalizeItems([
        {
            id: 'dry-run',
            label: 'Dry-run preview',
            icon: FileOutput,
            disabled: !state.canDryRun,
            onSelect: a.dryRun,
        },
        {
            id: 'reload-manifests',
            label: 'Reload rollback list',
            icon: Undo2,
            onSelect: a.reloadManifests,
        },
        sep,
        state.batchId && {
            id: 'copy-batch',
            label: 'Copy batch ID',
            icon: Copy,
            onSelect: () => a.copy(state.batchId),
        },
        state.manifestPath && {
            id: 'copy-manifest',
            label: 'Copy manifest path',
            icon: Copy,
            onSelect: () => a.copy(state.manifestPath),
        },
    ]);
}

/** One file of the dry-run list. a: { copy, reveal } */
export function formatConverterFileMenuItems(file, a) {
    const path = file.source || '';
    return normalizeItems([
        path && {
            id: 'reveal',
            label: 'Show in Explorer',
            icon: FolderOpen,
            onSelect: () => a.reveal(path),
        },
        path && { id: 'copy-path', label: 'Copy path', icon: Copy, onSelect: () => a.copy(path) },
    ]);
}

// ── Audio import ─────────────────────────────────────────────────────────────

/** state: { importing }. a: { remove(id), openInEditor(trackId), copy } */
export function importFileMenuItems(file, state, a) {
    return normalizeItems([
        file.status === 'success' &&
            file.trackId != null && {
                id: 'open-editor',
                label: 'Open in editor',
                icon: Scissors,
                onSelect: () => a.openInEditor(file.trackId),
            },
        file.status === 'error' &&
            file.error && {
                id: 'copy-error',
                label: 'Copy error',
                icon: AlertTriangle,
                onSelect: () => a.copy(file.error),
            },
        file.name && {
            id: 'copy-name',
            label: 'Copy file name',
            icon: Copy,
            onSelect: () => a.copy(file.name),
        },
        sep,
        file.status === 'pending' &&
            !state.importing && {
                id: 'remove',
                label: 'Remove from list',
                icon: Trash2,
                danger: true,
                onSelect: () => a.remove(file.id),
            },
    ]);
}

/** a: { browseFiles, browseFolder, start } */
export function importViewMenuItems({ importing, fileCount }, a) {
    return normalizeItems([
        { id: 'browse-files', label: 'Browse files…', icon: FilePlus, onSelect: a.browseFiles },
        {
            id: 'browse-folder',
            label: 'Browse folder…',
            icon: FolderOpen,
            onSelect: a.browseFolder,
        },
        sep,
        fileCount > 0 && {
            id: 'start',
            label: 'Process & Analyze',
            icon: Play,
            disabled: importing,
            onSelect: a.start,
        },
    ]);
}

// ── XML import + cleaner ─────────────────────────────────────────────────────

/** state: { hasFile, scanning, hasResult, error }. a: { choose, scan, reset, copy } */
export function xmlImportMenuItems(state, a) {
    return normalizeItems([
        !state.hasResult && {
            id: 'choose',
            label: state.hasFile ? 'Choose another XML file…' : 'Choose XML file…',
            icon: Upload,
            disabled: state.scanning,
            onSelect: a.choose,
        },
        state.hasFile &&
            !state.hasResult && {
                id: 'scan',
                label: 'Load library',
                icon: Zap,
                disabled: state.scanning,
                onSelect: a.scan,
            },
        state.hasResult && {
            id: 'reset',
            label: 'Load a different file',
            icon: RotateCw,
            onSelect: a.reset,
        },
        sep,
        state.error && {
            id: 'copy-error',
            label: 'Copy error',
            icon: AlertTriangle,
            onSelect: () => a.copy(state.error),
        },
    ]);
}

/**
 * XML Cleaner, page or one finding.
 * state: { busy, hasReport, copyPath, error, row: { path, label, picked, fixable } | null }
 * a: { choose, write, reset, toggleRow, copy }
 */
export function xmlCleanMenuItems(state, a) {
    const { row } = state;
    return normalizeItems([
        row?.fixable && {
            id: 'toggle-row',
            label: row.picked ? 'Leave this as it is' : 'Fix this',
            icon: row.picked ? X : Check,
            disabled: state.busy,
            onSelect: a.toggleRow,
        },
        row?.path && {
            id: 'copy-row-path',
            label: 'Copy file path',
            icon: Copy,
            onSelect: () => a.copy(row.path),
        },
        sep,
        state.hasReport && {
            id: 'write',
            label: 'Write clean copy',
            icon: FileCheck,
            disabled: state.busy,
            onSelect: a.write,
        },
        state.copyPath && {
            id: 'copy-path',
            label: 'Copy path of the clean copy',
            icon: Copy,
            onSelect: () => a.copy(state.copyPath),
        },
        {
            id: 'choose',
            label: state.hasReport ? 'Check another XML file…' : 'Choose XML file…',
            icon: Upload,
            disabled: state.busy,
            onSelect: state.hasReport ? a.reset : a.choose,
        },
        sep,
        state.error && {
            id: 'copy-error',
            label: 'Copy error',
            icon: AlertTriangle,
            onSelect: () => a.copy(state.error),
        },
    ]);
}
