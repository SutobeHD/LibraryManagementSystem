import React, {
    useState,
    useMemo,
    Component,
    useEffect,
    useCallback,
    useRef,
    useSyncExternalStore,
    Suspense,
    lazy,
} from 'react';
import { invoke } from '@tauri-apps/api/core'; // Tauri Invoke
import ReactDOM from 'react-dom/client';
import {
    Music,
    Cloud,
    Download,
    Settings,
    Folder,
    Wrench,
    Zap,
    FileCode,
    AlertTriangle,
    Upload,
    X,
    Minus,
    Square,
    Unplug,
    ArrowRightLeft,
    RotateCw,
    Activity,
    BarChart3,
    HardDrive,
    Loader2,
    Sparkles,
    Copy,
    Layers,
    FilePlus,
    FolderOpen,
    ArrowLeft,
    Sliders,
    List,
    User,
    Tag,
    Disc,
    Flag,
    RefreshCw,
    TrendingDown,
    PlayCircle,
    ImageOff,
    Library,
    BadgeCheck,
    Wand2,
    MessageSquare,
} from 'lucide-react';
import './index.css';
import './themes/rekordbox.css';
import { applyTheme, getStoredTheme } from './utils/theme';
import { ToastProvider } from './components/ToastContext';
import { Toaster } from 'react-hot-toast';
import toast from 'react-hot-toast';
import { ConfirmModalRoot, confirmModal } from './components/ConfirmModal';
import { PromptModalRoot, promptModal } from './components/PromptModal';
import { AssignArtistModalRoot } from './components/artistHub/AssignArtistModal';
import GlobalContextMenu from './components/shared/GlobalContextMenu';
import { sameStatus, startStatusPoll } from './utils/libraryStatusPoll';
import { log } from './utils/log';
import {
    createScAccount,
    SC_CHECKING,
    SC_LOGIN_EXPIRED,
    SC_SIGNED_OUT,
    SC_UNAVAILABLE,
} from './utils/scAccount';
import { LIBRARY_NOTICE_TOAST_MS, XML_IMPORT_TIMEOUT_MS } from './config/constants';

// SPEED: Lazy-load heavy views — only the active view is loaded into the bundle
// const WaveformEditor = lazy(() => import('./components/WaveformEditor')); // Replaced by DjEditDaw
const DjEditDaw = lazy(() => import('./components/daw/DjEditDaw'));
const SettingsView = lazy(() => import('./components/SettingsView'));
const TrackEditorView = lazy(() => import('./components/trackEditor/TrackEditorView'));
const RankingView = lazy(() => import('./components/RankingView'));
const XmlImportView = lazy(() => import('./components/XmlImportView'));
const MetadataView = lazy(() => import('./components/MetadataView'));
const ArtistHubView = lazy(() => import('./components/ArtistHubView'));
const ImportView = lazy(() => import('./components/ImportView'));
const UsbView = lazy(() => import('./components/UsbView'));
const UsbSettingsView = lazy(() => import('./components/UsbSettingsView'));
const SoundCloudView = lazy(() => import('./components/SoundCloudView'));
const SoundCloudSyncView = lazy(() => import('./components/SoundCloudSyncView'));
const DownloadManagerView = lazy(() => import('./components/DownloadManagerView'));
import ImportProgressBanner from './components/ImportProgressBanner';
import BootScreen from './components/BootScreen';
const PhraseGeneratorView = lazy(() => import('./components/PhraseGeneratorView'));
const DuplicateView = lazy(() => import('./components/DuplicateView'));
const UtilitiesView = lazy(() => import('./components/UtilitiesView'));
const InsightsView = lazy(() => import('./components/InsightsView'));
const QualityAuditView = lazy(() => import('./components/QualityAuditView'));

import api, { scAuthTokenBody, scLogin } from './api/api';
import { flushBeforeClose } from './utils/closeFlush';
import { waitForBackend } from './api/backendRestart';
import { watchLibraryRestore, withPageCount } from './api/restoreLibrary';
import { connectTaskPolling } from './hooks/useTaskPolling';
import useBackendLifecycle from './hooks/useBackendLifecycle';
import useLibraryNotices from './hooks/useLibraryNotices';
import { openRememberedMode } from './utils/rememberedMode';
import { followLibrary, libraryKeyOf } from './components/trackEditor/editorModel';
import { onOpenTrackEditor } from './components/trackEditor/openTrackEditor';
import { onLibrarySwitched, onLibraryTracksChanged } from './utils/libraryEvents';
import useLibraryTrack from './utils/useLibraryTrack';
import { isForeignMode, isStatusFinal, nextLibraryStatus } from './utils/libraryStatus';
import { refreshTrack } from './utils/trackRefresh';
import {
    createEmptyLibrary,
    libraryErrorText,
    openStandaloneLibrary,
    switchToXmlMode,
} from './utils/xmlLibrary';

// Error Boundary Configuration
class ErrorBoundary extends Component {
    constructor(props) {
        super(props);
        this.state = { hasError: false, error: null };
    }
    static getDerivedStateFromError(error) {
        return { hasError: true, error };
    }
    componentDidCatch(error, errorInfo) {
        console.error('View Error:', error, errorInfo);
    }
    render() {
        if (this.state.hasError) {
            return (
                <div className="flex flex-col items-center justify-center h-full text-center p-8 glass-panel m-8 rounded-2xl">
                    <div className="bg-red-500/20 p-4 rounded-full mb-4 animate-bounce">
                        <AlertTriangle size={48} className="text-red-500" />
                    </div>
                    <h2 className="text-2xl font-bold mb-2 text-white">Something went wrong</h2>
                    <p className="text-slate-400 mb-6 max-w-md">
                        {this.state.error?.message || 'An unexpected error occurred in this view.'}
                    </p>
                    <button
                        onClick={() => this.setState({ hasError: false })}
                        className="btn-primary"
                    >
                        Try Again
                    </button>
                </div>
            );
        }
        return this.props.children;
    }
}

/**
 * Workspace groups — Blender-style. The unified TopBar switches between
 * these and lists the active workspace's views. The XML Automator only
 * appears while a library is loaded in XML mode.
 */
const buildWorkspaces = (libraryStatus) => [
    {
        id: 'library',
        label: 'Library',
        // The library's metadata modes are the workspace's views (lifted up from
        // MetadataView's own header). activeTab is 'lib-<mode>'.
        items: [
            { tab: 'lib-playlists', label: 'Playlists', icon: List },
            { tab: 'lib-artists', label: 'Artists', icon: User },
            { tab: 'lib-labels', label: 'Labels', icon: Tag },
            { tab: 'lib-albums', label: 'Albums', icon: Disc },
        ],
    },
    {
        id: 'import',
        label: 'Audio Import',
        items: [{ tab: 'import', label: 'Audio Import', icon: Upload }],
    },
    {
        id: 'ranking',
        label: 'Ranking',
        items: [{ tab: 'ranking', label: 'Ranking Mode', icon: Zap }],
    },
    {
        id: 'editor',
        label: 'Editor',
        items: [
            { tab: 'editor', label: 'Studio', icon: Activity },
            { tab: 'track-editor', label: 'Track-Editor', icon: Flag },
            ...(libraryStatus?.mode === 'xml'
                ? [{ tab: 'xml', label: 'XML Automator', icon: FileCode }]
                : []),
        ],
    },
    {
        id: 'usb',
        label: 'USB',
        items: [
            { tab: 'usb', label: 'USB Export', icon: HardDrive },
            { tab: 'usb-settings', label: 'USB Settings', icon: Sliders },
        ],
    },
    {
        id: 'soundcloud',
        label: 'SoundCloud',
        items: [
            { tab: 'soundcloud', label: 'Download', icon: Cloud },
            { tab: 'sc-sync', label: 'Library', icon: Library },
            { tab: 'downloads', label: 'DownloadManager', icon: Download },
        ],
    },
    {
        id: 'utilities',
        label: 'Utilities',
        // Tools + Library-Health filters are dissolved into individual flat tabs
        // (no inner grid/toggle); each is a `util-<mode>` view.
        items: [
            { tab: 'util-phrase', label: 'Phrase Cues', icon: Layers },
            { tab: 'util-duplicates', label: 'Duplicates', icon: Copy },
            { tab: 'util-xml', label: 'XML Cleaner', icon: FileCode },
            { tab: 'util-converter', label: 'Converter', icon: RefreshCw },
            { tab: 'util-rename', label: 'Smart Rename', icon: Wand2 },
            { tab: 'util-comments', label: 'Batch Comment', icon: MessageSquare },
            { tab: 'util-fixer', label: 'Name Fixer', icon: Wand2 },
            { tab: 'util-low_quality', label: 'Low Quality', icon: TrendingDown },
            { tab: 'util-lost', label: 'Lost', icon: PlayCircle },
            { tab: 'util-no_artwork', label: 'No Cover', icon: ImageOff },
            { tab: 'quality-audit', label: 'Quality A-D', icon: BadgeCheck },
            { tab: 'insights', label: 'Insights', icon: BarChart3 },
        ],
    },
];

/** tab id → workspace id (XML resolves to the editor workspace). */
const TAB_WORKSPACE = {
    'lib-playlists': 'library',
    'lib-artists': 'library',
    'lib-labels': 'library',
    'lib-albums': 'library',
    import: 'import',
    ranking: 'ranking',
    editor: 'editor',
    'track-editor': 'editor',
    xml: 'editor',
    usb: 'usb',
    'usb-settings': 'usb',
    soundcloud: 'soundcloud',
    'sc-sync': 'soundcloud',
    downloads: 'soundcloud',
    'util-phrase': 'utilities',
    'util-duplicates': 'utilities',
    'util-xml': 'utilities',
    'util-converter': 'utilities',
    'util-rename': 'utilities',
    'util-comments': 'utilities',
    'util-fixer': 'utilities',
    'util-low_quality': 'utilities',
    'util-lost': 'utilities',
    'util-no_artwork': 'utilities',
    'quality-audit': 'utilities',
    insights: 'utilities',
};

/** tab id → content view (all non-artist library tabs share MetadataView). */
const viewOfTab = (tab) =>
    tab === 'lib-artists' ? 'artists' : tab.startsWith('lib-') ? 'library' : tab;

/**
 * Views holding state the backend cannot hand back: the library browse
 * position, artist-hub drafts, the DAW project (DawEngine is disposed on
 * unmount), the staged import queue, the ranking session (queue position +
 * unsaved edits), the open track of the Track-Editor and the SoundCloud playlist list (a live SC fetch, no backend
 * cache). They mount on first visit, then stay mounted but hidden while another
 * tab is active. Every other view mounts only while its tab is active, so boot
 * loads a single view chunk and a view's effects and pollers stop on tab leave.
 */
const KEEP_ALIVE_VIEWS = new Set([
    'library',
    'artists',
    'editor',
    'track-editor',
    'import',
    'ranking',
    'sc-sync',
]);

const IS_TAURI =
    typeof window !== 'undefined' &&
    !!(window.__TAURI_INTERNALS__ || window.__TAURI__ || window.__TAURI_METADATA__);

// Frameless window (decorations:false): we draw our own minimize / maximize /
// close controls. Close pings the sidecar shutdown route first (Bearer
// auto-attached by the api.js interceptor) before tearing the window down.
const winCtl = async (action) => {
    if (action === 'close') {
        await flushBeforeClose();
        try {
            await api.post('/api/system/shutdown');
        } catch (e) {
            // Best-effort — backend may already be down by the time this resolves.
            log.debug('shutdown ping failed', e);
        }
    }
    if (!IS_TAURI) {
        if (action === 'close') {
            window.close();
            document.body.innerHTML =
                "<div style='color:white;display:flex;justify-content:center;height:100vh;align-items:center;background:#0f172a;font-family:sans-serif'>Application Closed</div>";
        }
        return;
    }
    try {
        const { getCurrentWindow } = await import('@tauri-apps/api/window');
        const w = getCurrentWindow();
        if (action === 'min') return await w.minimize();
        if (action === 'max') return await w.toggleMaximize();
        if (action === 'close') return await w.close();
    } catch (e) {
        log.debug('window control failed', e);
    }
};

// Frameless drag handle. `data-tauri-drag-region` proved unreliable on
// Windows WebView2 when the draggable strip is split by interactive children,
// so we call startDragging() explicitly on a primary-button press that did not
// land on a control. The second press of a double-click toggles maximize,
// matching a native bar — decided on mousedown (`detail`), like Tauri's own
// drag-region script: startDragging() hands the mouse to the OS move loop,
// which takes the button-up, so a `dblclick` handler cannot be relied on.
const isBarControl = (el) => el?.closest?.('button, a, input, select, textarea, [role="button"]');
const onBarMouseDown = async (e) => {
    if (e.button !== 0 || isBarControl(e.target) || !IS_TAURI) return;
    if (e.detail === 2) {
        winCtl('max');
        return;
    }
    if (e.detail !== 1) return;
    try {
        const { getCurrentWindow } = await import('@tauri-apps/api/window');
        await getCurrentWindow().startDragging();
    } catch (err) {
        log.debug('startDragging failed', err);
    }
};

/** Minimize / maximize / close — stand-ins for the native title-bar buttons. */
const WindowButtons = () => (
    <>
        <button
            onClick={() => winCtl('min')}
            title="Minimize"
            className="flex items-center px-3 border-l border-line-subtle text-ink-secondary hover:text-ink-primary hover:bg-mx-hover transition-colors shrink-0"
        >
            <Minus size={15} />
        </button>
        <button
            onClick={() => winCtl('max')}
            title="Maximize"
            className="flex items-center px-3 border-l border-line-subtle text-ink-secondary hover:text-ink-primary hover:bg-mx-hover transition-colors shrink-0"
        >
            <Square size={12} />
        </button>
        <button
            onClick={() => winCtl('close')}
            title="Close"
            className="flex items-center px-3 border-l border-line-subtle text-ink-secondary hover:text-white hover:bg-bad transition-colors shrink-0"
        >
            <X size={15} />
        </button>
    </>
);

/**
 * Drag strip + window buttons for the full-screen overlays (mode selection,
 * loading). They cover the top bar, so without this the frameless window could
 * not be moved, minimised or closed while one of them is up.
 */
const OverlayWindowBar = () =>
    IS_TAURI ? (
        <div
            onMouseDown={onBarMouseDown}
            className="absolute top-0 inset-x-0 z-20 flex h-10 items-stretch justify-end select-none"
        >
            <WindowButtons />
        </div>
    ) : null;

/**
 * TopBar — single unified app bar. Carries the brand, the Blender-style
 * workspace tabs, the active workspace's view tabs, the library-status
 * indicator and the Settings / Exit actions. Replaces the old split
 * WorkspaceBar + left Sidebar.
 */
const TopBar = ({
    workspaces,
    activeWorkspace,
    activeTab,
    onPickWorkspace,
    setActiveTab,
    libraryStatus,
    onLoadLibrary,
    onUnloadLibrary,
}) => {
    return (
        <div
            onMouseDown={onBarMouseDown}
            className="flex items-stretch h-10 bg-mx-shell border-b border-line-subtle shrink-0 select-none relative z-20"
        >
            {/* Brand */}
            <div className="flex items-center gap-2 px-3.5 border-r border-line-subtle shrink-0">
                <div className="flex items-end gap-[2px]">
                    {[8, 12, 16, 11, 7].map((h, i) => (
                        <div
                            key={i}
                            className="bg-amber2 rounded-[1px]"
                            style={{ width: 2.5, height: h }}
                        />
                    ))}
                </div>
                <span className="text-[12px] font-bold tracking-wide text-ink-primary">LMS</span>
            </div>

            {/* Workspace tabs */}
            {workspaces.map((ws) => {
                const active = ws.id === activeWorkspace;
                return (
                    <button
                        key={ws.id}
                        onClick={() => onPickWorkspace(ws)}
                        className={`px-3.5 text-[10.5px] font-semibold uppercase tracking-[0.08em] border-r border-line-subtle transition-colors shrink-0 ${
                            active
                                ? 'bg-mx-panel text-amber2'
                                : 'text-ink-secondary hover:text-ink-primary hover:bg-mx-hover'
                        }`}
                        style={active ? { boxShadow: 'inset 0 -2px 0 var(--amber)' } : undefined}
                    >
                        {ws.label}
                    </button>
                );
            })}

            <div className="flex-1 min-w-[12px]" />

            {/* Library status */}
            <div className="flex items-center gap-2 px-3 border-l border-line-subtle shrink-0">
                <div
                    className={`w-1.5 h-1.5 rounded-full ${
                        libraryStatus?.loaded
                            ? 'bg-ok shadow-[0_0_6px_#3DD68C]'
                            : 'bg-bad shadow-[0_0_6px_#E85C4A]'
                    }`}
                ></div>
                <div className="flex flex-col leading-none gap-[3px]">
                    <span
                        className={`text-[9px] font-semibold uppercase tracking-wider ${
                            libraryStatus?.loaded ? 'text-ok' : 'text-bad'
                        }`}
                    >
                        {libraryStatus?.loaded ? 'Active' : 'No Library'}
                    </span>
                    {libraryStatus?.loaded && (
                        <span className="text-[9px] font-mono text-ink-muted">
                            {libraryStatus.tracks?.toLocaleString?.() ?? libraryStatus.tracks}{' '}
                            tracks
                        </span>
                    )}
                </div>
                {!libraryStatus?.loaded ? (
                    <button
                        onClick={onLoadLibrary}
                        className="p-1 bg-amber2 hover:bg-amber2-hover text-mx-deepest rounded-mx-sm transition-colors"
                        title="Load default library"
                    >
                        <Zap size={11} />
                    </button>
                ) : (
                    <button
                        onClick={onUnloadLibrary}
                        className="p-1 bg-mx-card hover:bg-bad/15 text-ink-muted hover:text-bad rounded-mx-sm transition-colors border border-line-subtle"
                        title="Unload library"
                    >
                        <Unplug size={11} />
                    </button>
                )}
            </div>

            {/* Settings */}
            <button
                onClick={() => setActiveTab('settings')}
                title="Settings"
                className={`flex items-center px-3 border-l border-line-subtle transition-colors shrink-0 ${
                    activeTab === 'settings'
                        ? 'bg-mx-selected text-amber2'
                        : 'text-ink-secondary hover:text-ink-primary hover:bg-mx-hover'
                }`}
            >
                <Settings size={15} />
            </button>

            {/* Window controls (frameless — replaces the native title bar) */}
            <WindowButtons />
        </div>
    );
};

/**
 * WorkspaceNav — in-content nav for the active workspace's sibling views.
 *
 * Lives at the top of the content area (NOT the global top chrome), so the
 * top bar stays constant across workspaces. Rendered only when a workspace
 * has more than one view — single-view workspaces (e.g. Studio in live mode)
 * stay fully immersive.
 */
const WorkspaceNav = ({ items, activeTab, setActiveTab, rightSlot }) => (
    <div className="flex items-stretch min-h-7 bg-mx-shell/40 border-b border-line-subtle shrink-0 px-2 gap-1 select-none">
        {/* Wraps: the 12 Utilities tabs are 1124 px wide, the last one was out of reach at 1024. */}
        <div className="flex flex-wrap grow min-w-0 gap-x-1">
            {items.map((it) => {
                const Icon = it.icon;
                const active = activeTab === it.tab;
                return (
                    <button
                        key={it.tab}
                        onClick={() => setActiveTab(it.tab)}
                        className={`flex items-center gap-1.5 h-[23px] px-2.5 my-0.5 rounded-sm text-[10px] whitespace-nowrap transition-colors ${
                            active
                                ? 'bg-mx-selected text-ink-primary font-medium'
                                : 'text-ink-secondary hover:text-ink-primary hover:bg-mx-hover'
                        }`}
                    >
                        <Icon size={12} className={active ? 'text-amber2' : 'opacity-70'} />
                        {it.label}
                    </button>
                );
            })}
        </div>
        {rightSlot && <div className="flex items-center pl-1 pr-0.5">{rightSlot}</div>}
    </div>
);

// One per page, not per chip: the chip unmounts with the SoundCloud workspace, and
// "Login expired" needs to know whether somebody was signed in before.
const scAccount = createScAccount({
    fetchUser: async () => (await api.get('/api/soundcloud/me')).data?.user,
    signIn: async () => {
        const tokens = await scLogin();
        await api.post('/api/soundcloud/auth-token', scAuthTokenBody(tokens));
    },
    onSignedIn: () => {
        window.dispatchEvent(new CustomEvent('sc:auth-changed'));
        toast.success('SoundCloud login successful');
    },
    onSignInFailed: (err) => toast.error(`SoundCloud login failed: ${err?.message ?? err}`),
});

const SC_CHIP_TEXT = {
    [SC_CHECKING]: 'Checking SoundCloud…',
    [SC_SIGNED_OUT]: 'Not connected',
    [SC_LOGIN_EXPIRED]: 'Login expired',
    [SC_UNAVAILABLE]: 'SoundCloud unavailable',
};

/**
 * ScAccountChip — compact "logged in as" indicator for the SoundCloud
 * workspace, pinned to the right of the WorkspaceNav row so it shows across
 * the SoundCloud / Library / Downloads views. Pulls the account once from the
 * keyring-backed /api/soundcloud/me proxy and re-pulls on the shared
 * sc:auth-changed window event — no polling. The states: utils/scAccount.js.
 */
const ScAccountChip = () => {
    const { status, user, loggingIn } = useSyncExternalStore(
        scAccount.subscribe,
        scAccount.getState
    );

    useEffect(() => {
        window.addEventListener('sc:auth-changed', scAccount.changed);
        window.addEventListener('sc:auth-expired', scAccount.expired);
        scAccount.load();
        return () => {
            window.removeEventListener('sc:auth-changed', scAccount.changed);
            window.removeEventListener('sc:auth-expired', scAccount.expired);
        };
    }, []);

    if (!user) {
        return (
            <span className="flex items-center gap-1.5 px-2 text-[10px] text-ink-muted whitespace-nowrap">
                <Cloud size={12} className="opacity-60" />
                {SC_CHIP_TEXT[status]}
                {(status === SC_SIGNED_OUT || status === SC_LOGIN_EXPIRED) && (
                    <button
                        onClick={scAccount.logIn}
                        disabled={loggingIn}
                        className="px-1.5 py-0.5 rounded-sm font-semibold text-amber2 hover:bg-mx-hover disabled:opacity-50 transition-colors"
                    >
                        {loggingIn ? 'Logging in…' : 'Log in'}
                    </button>
                )}
            </span>
        );
    }

    return (
        <a
            href={user.permalink_url || 'https://soundcloud.com'}
            target="_blank"
            rel="noreferrer"
            title={
                status === SC_UNAVAILABLE
                    ? `Last known login: ${user.username}. SoundCloud is busy or not reachable.`
                    : `Logged in as ${user.username}`
            }
            className="flex items-center gap-1.5 pl-1 pr-2 py-0.5 rounded-full bg-orange-500/10 hover:bg-orange-500/20 border border-orange-500/20 transition-colors"
        >
            {user.avatar_url ? (
                <img
                    src={user.avatar_url.replace('-large', '-t50x50')}
                    alt={user.username}
                    className="w-[18px] h-[18px] rounded-full object-cover ring-1 ring-orange-500/30"
                    onError={(e) => {
                        e.target.style.display = 'none';
                    }}
                />
            ) : (
                <span className="w-[18px] h-[18px] rounded-full bg-orange-500/30 flex items-center justify-center text-[9px] font-black text-orange-300">
                    {(user.username || '?')[0].toUpperCase()}
                </span>
            )}
            <span className="text-[10px] font-semibold text-orange-300 max-w-[130px] truncate">
                {user.username}
            </span>
        </a>
    );
};

// Subtle dot-grid backdrop — sharp, low-contrast, no blur. Sits behind the
// content so the screen feels like an extension of the app shell rather than
// a soft hero gradient.
const DotGridBackdrop = () => (
    <div
        className="absolute inset-0 pointer-events-none"
        style={{
            backgroundImage:
                'radial-gradient(circle at 1px 1px, rgba(232,164,42,0.07) 1px, transparent 1.5px)',
            backgroundSize: '24px 24px',
            maskImage:
                'radial-gradient(ellipse at center, rgba(0,0,0,0.9) 0%, rgba(0,0,0,0.55) 55%, transparent 90%)',
            WebkitMaskImage:
                'radial-gradient(ellipse at center, rgba(0,0,0,0.9) 0%, rgba(0,0,0,0.55) 55%, transparent 90%)',
        }}
    />
);

const XmlSubmodeView = ({ onPick, onBack }) => {
    const cards = [
        {
            id: 'new-empty',
            icon: FilePlus,
            title: 'New Empty',
            desc: 'Create a fresh, empty rekordbox.xml in the app folder.',
        },
        {
            id: 'standalone',
            icon: Sparkles,
            title: 'Standalone',
            desc: 'Pick a custom location and create a new XML there — independent of Rekordbox.',
        },
        {
            id: 'import',
            icon: Upload,
            title: 'Import',
            desc: 'Drop or browse an existing rekordbox.xml export and load it.',
        },
        {
            id: 'defined-path',
            icon: FolderOpen,
            title: 'Defined Path',
            desc: 'Point at an existing XML on disk — edits write back to the same file.',
        },
    ];
    return (
        <div className="fixed inset-0 z-[110] bg-mx-deepest flex flex-col items-center justify-center p-8 animate-fade-in">
            <DotGridBackdrop />
            <OverlayWindowBar />
            <div className="relative z-10 flex flex-col items-center max-w-5xl w-full">
                <div className="flex items-end gap-1 mb-10">
                    {[28, 36, 44, 32, 20].map((h, i) => (
                        <div
                            key={i}
                            className="bg-amber2 rounded-[2px]"
                            style={{ width: 6, height: h }}
                        />
                    ))}
                </div>

                <h1 className="text-3xl font-bold text-ink-primary mb-3 tracking-tight">
                    XML Mode
                </h1>
                <p className="text-ink-secondary text-sm mb-12 text-center max-w-md">
                    Choose how to start the XML library.
                </p>

                <div className="grid grid-cols-1 md:grid-cols-2 gap-5 w-full max-w-4xl">
                    {cards.map(({ id, icon: Icon, title, desc }) => (
                        <button
                            key={id}
                            onClick={() => onPick(id)}
                            className="group relative p-7 mx-card rounded-mx-lg hover:border-amber2 transition-all text-left overflow-hidden shadow-mx-md"
                        >
                            <div className="absolute top-0 right-0 p-6 opacity-5 group-hover:opacity-15 transition-opacity">
                                <Icon size={120} className="text-amber2" />
                            </div>
                            <div
                                className="w-10 h-10 rounded-mx-md flex items-center justify-center mb-5"
                                style={{ background: 'var(--amber-bg)', color: 'var(--amber)' }}
                            >
                                <Icon size={20} />
                            </div>
                            <h3 className="text-lg font-semibold text-ink-primary mb-1.5">
                                {title}
                            </h3>
                            <p className="text-ink-secondary text-tiny leading-relaxed">{desc}</p>
                        </button>
                    ))}
                </div>

                <button
                    onClick={onBack}
                    className="mt-10 flex items-center gap-2 text-[11px] text-ink-muted hover:text-ink-secondary uppercase tracking-widest font-semibold transition-colors"
                >
                    <ArrowLeft size={14} /> Back
                </button>
            </div>
        </div>
    );
};

// Only the content fades in: a fading root let the app shell shine through when
// the start screen handed over (same for the loading overlay below).
const SelectionView = ({ onSelect }) => (
    <div className="fixed inset-0 z-[110] bg-mx-deepest flex flex-col items-center justify-center p-8">
        <DotGridBackdrop />
        <OverlayWindowBar />

        <div className="relative z-10 flex flex-col items-center max-w-4xl w-full animate-fade-in">
            {/* Bar-graph logo, large */}
            <div className="flex items-end gap-1 mb-10">
                {[28, 36, 44, 32, 20].map((h, i) => (
                    <div
                        key={i}
                        className="bg-amber2 rounded-[2px]"
                        style={{ width: 6, height: h }}
                    />
                ))}
            </div>

            <h1 className="text-3xl font-bold text-ink-primary mb-3 tracking-tight">Select Mode</h1>
            <p className="text-ink-secondary text-sm mb-12 text-center max-w-md">
                Choose your library source to continue.
            </p>

            <div className="grid grid-cols-1 md:grid-cols-2 gap-6 w-full max-w-3xl">
                <button
                    onClick={() => onSelect('live')}
                    className="group relative p-7 mx-card rounded-mx-lg hover:border-amber2 transition-all text-left overflow-hidden shadow-mx-md"
                >
                    <div className="absolute top-0 right-0 p-6 opacity-5 group-hover:opacity-15 transition-opacity">
                        <Zap size={120} className="text-amber2" />
                    </div>
                    <div
                        className="w-10 h-10 rounded-mx-md flex items-center justify-center mb-5"
                        style={{ background: 'var(--amber-bg)', color: 'var(--amber)' }}
                    >
                        <Zap size={20} />
                    </div>
                    <h3 className="text-lg font-semibold text-ink-primary mb-1.5">
                        Rekordbox Live
                    </h3>
                    <p className="text-ink-secondary text-tiny leading-relaxed">
                        Direct integration with your <span className="font-mono">master.db</span>.
                        Fast, live edits — Rekordbox keeps its own backups.
                    </p>
                </button>

                <button
                    onClick={() => onSelect('xml')}
                    className="group relative p-7 mx-card rounded-mx-lg hover:border-amber2 transition-all text-left overflow-hidden shadow-mx-md"
                >
                    <div className="absolute top-0 right-0 p-6 opacity-5 group-hover:opacity-15 transition-opacity">
                        <FileCode size={120} className="text-amber2" />
                    </div>
                    <div
                        className="w-10 h-10 rounded-mx-md flex items-center justify-center mb-5"
                        style={{ background: 'var(--amber-bg)', color: 'var(--amber)' }}
                    >
                        <FileCode size={20} />
                    </div>
                    <h3 className="text-lg font-semibold text-ink-primary mb-1.5">XML Snapshot</h3>
                    <p className="text-ink-secondary text-tiny leading-relaxed">
                        Standard XML-based workflow. Best for analyzing and cleaning exports.
                    </p>
                </button>
            </div>
        </div>
    </div>
);

import Player from './components/Player';

// SPEED: Suspense loading fallback for lazy-loaded views
const ViewLoader = () => (
    <div className="flex items-center justify-center h-full">
        <div className="flex flex-col items-center gap-3">
            <Loader2 className="animate-spin text-amber2" size={28} />
            <span className="mx-caption">Loading View</span>
        </div>
    </div>
);

// STABILITY: every view gets its own ErrorBoundary + Suspense, so a crash or a
// chunk still loading for one view never blanks — or re-suspends — the others.
const ViewSlot = ({ children }) => (
    <ErrorBoundary>
        <Suspense fallback={<ViewLoader />}>{children}</Suspense>
    </ErrorBoundary>
);

// Full-height view pane; `active={false}` hides a kept-alive view without
// unmounting it.
const ViewPane = ({ active = true, children }) => (
    <div className={active ? 'h-full' : 'hidden'}>
        <ViewSlot>{children}</ViewSlot>
    </div>
);

const App = () => {
    const [appMode, setAppMode] = useState('choice');
    // True until the auto-init below has decided about the remembered mode.
    const [bootPending, setBootPending] = useState(true);
    const [activeTab, setActiveTab] = useState('lib-playlists');
    // DOM node at the right of the Library WorkspaceNav row; MetadataView portals
    // its refresh + search into it so the content area needs no own toolbar row.
    const [libraryNavSlot, setLibraryNavSlot] = useState(null);
    const [activeWorkspace, setActiveWorkspace] = useState('library');
    // Own state: activeTrack changes on every row click.
    const [editorTrack, setEditorTrack] = useState(null);
    const [libraryStatus, setLibraryStatus] = useState({
        loaded: false,
        mode: 'live',
        tracks: 0,
        playlists: 0,
    });
    const [activeTrack, setActiveTrack, dropActiveTrack, droppedPicks] =
        useLibraryTrack(libraryStatus);
    const [playerTrack, setPlayerTrack] = useLibraryTrack(libraryStatus);
    const [isInitialLoading, setIsInitialLoading] = useState(false);

    // Keep-alive views visited so far (see KEEP_ALIVE_VIEWS). Updated during
    // render, not in an effect, so the first visit mounts the view in the same
    // commit instead of one blank frame later.
    const activeView = viewOfTab(activeTab);
    const [visitedViews, setVisitedViews] = useState(
        () => new Set(KEEP_ALIVE_VIEWS.has(activeView) ? [activeView] : [])
    );
    if (KEEP_ALIVE_VIEWS.has(activeView) && !visitedViews.has(activeView)) {
        setVisitedViews((prev) => new Set(prev).add(activeView));
    }
    // Another library (e.g. an XML import) mounts the views that list it again: they load
    // only once and would keep the playlists and tracks of the old one.
    const [shownLibrary, setShownLibrary] = useState({ last: '', now: '', serial: 0 });
    const libraryKey = libraryKeyOf(libraryStatus);
    if (libraryKey !== shownLibrary.now) setShownLibrary(followLibrary(shownLibrary, libraryKey));
    const isKeptMounted = (view) => view === activeView || visitedViews.has(view);

    // The Artists tab renders ArtistHubView, not MetadataView. MetadataView stays
    // mounted (hidden) for the other library tabs, so it holds the last non-artist
    // mode instead of reloading into 'artists' behind the hub.
    const [metadataMode, setMetadataMode] = useState('playlists');
    useEffect(() => {
        if (activeTab.startsWith('lib-') && activeTab !== 'lib-artists') {
            setMetadataMode(activeTab.replace('lib-', ''));
        }
    }, [activeTab]);

    // The mode on screen when an awaited answer arrives.
    const appModeRef = useRef(appMode);
    useEffect(() => {
        appModeRef.current = appMode;
    }, [appMode]);

    const checkLibraryStatus = useCallback(async () => {
        const mayShow = watchLibraryRestore();
        try {
            const res = await api.get('/api/library/status');
            // A restarted backend speaks of another library until it is put back.
            if (!mayShow() || isForeignMode(appModeRef.current, res.data)) return res.data;
            const status = withPageCount(res.data);
            setLibraryStatus((prev) => sameStatus(prev, nextLibraryStatus(prev, status)));
            if (isStatusFinal(res.data)) {
                setIsInitialLoading(false);
            }
            return res.data;
        } catch (e) {
            console.error('Failed to check library status', e);
            return null;
        }
    }, []);

    // Reload the library after a backend restart; "backend died" hint.
    useBackendLifecycle({ appMode, libraryStatus, setLibraryStatus, checkLibraryStatus });
    useLibraryNotices(appMode === 'xml');

    // Settings > Library switched the mode: show what is open now, which may be nothing (XML
    // file broken or missing). The kept views start afresh: their rows, open playlist and
    // ranking queue belong to the other library, and its track ids mean other tracks here.
    useEffect(
        () =>
            onLibrarySwitched((mode) => {
                setAppMode(mode);
                // Nothing remembered as shown: the library that opens next does not count as
                // one more switch, which would mount the views a second time.
                setShownLibrary(({ serial }) => ({ last: '', now: '', serial: serial + 1 }));
                setLibraryStatus({ loaded: false, mode, tracks: 0, playlists: 0 });
                checkLibraryStatus();
            }),
        [checkLibraryStatus]
    );

    const handleModeSelect = useCallback(async (mode) => {
        if (mode === 'xml') {
            // XML branch shows a submode picker first — no API call yet.
            setAppMode('xml-submode');
            return;
        }
        setAppMode(mode);
        setIsInitialLoading(true);
        // 'library' is a workspace id, NOT a view tab — the content area matches
        // tabs via startsWith('lib-'), so 'library' rendered nothing (blank screen
        // on launch in Rekordbox Live mode). Open the Playlists view directly, and
        // before the wait: a page the user picks while the library loads stays.
        setActiveTab('lib-playlists');
        // The backend stays in its mode, so there is nothing to show for the picked one.
        const backToChoice = (cause) => {
            toast.error(
                `Library not opened: ${libraryErrorText(cause, 'the backend did not switch')}`,
                {
                    duration: LIBRARY_NOTICE_TOAST_MS,
                }
            );
            setIsInitialLoading(false);
            setAppMode('choice');
        };
        try {
            const res = await api.post('/api/library/mode', { mode });
            if (res.data.status !== 'success') backToChoice(res);
        } catch (e) {
            console.error('Mode select failed', e);
            if (e.response) {
                backToChoice(e);
                return;
            }
            // No answer in time: a big library may still be loading, the poll goes on.
            // Nothing else clears this flag on the failure path: the only other
            // clearer is checkLibraryStatus, and its poll is gated on
            // !libraryStatus.loaded. Leaving it set pinned the full-screen overlay
            // up forever.
            setIsInitialLoading(false);
        }
    }, []);

    const handleXmlSubmode = useCallback(
        async (submode) => {
            try {
                await switchToXmlMode((body) =>
                    api.post('/api/library/mode', body, { timeout: XML_IMPORT_TIMEOUT_MS })
                );
            } catch (e) {
                console.error('Failed to switch to xml mode', e);
                toast.error(`XML mode not opened: ${libraryErrorText(e, 'unknown error')}`, {
                    duration: LIBRARY_NOTICE_TOAST_MS,
                });
                return;
            }

            const create = (body) =>
                api.post('/api/library/new', body, { timeout: XML_IMPORT_TIMEOUT_MS });
            const showLibrary = async () => {
                setAppMode('xml');
                setIsInitialLoading(true);
                await checkLibraryStatus();
            };
            const backToChoice = (title, err) => {
                toast.error(`${title}: ${libraryErrorText(err, 'unknown error')}`, {
                    duration: LIBRARY_NOTICE_TOAST_MS,
                });
                setIsInitialLoading(false);
                setAppMode('xml-submode');
            };

            if (submode === 'new-empty') {
                try {
                    const { created, backup } = await createEmptyLibrary({
                        create,
                        confirm: confirmModal,
                    });
                    if (!created) return;
                    if (backup) {
                        toast.success(`The old library is kept as ${backup}`, {
                            duration: LIBRARY_NOTICE_TOAST_MS,
                        });
                    }
                    setActiveTab('lib-playlists');
                    await showLibrary();
                } catch (e) {
                    console.error('Create empty library failed', e);
                    backToChoice('Empty library not created', e);
                }
                return;
            }

            if (submode === 'standalone') {
                // Internal standalone XML: created only when the backend says it is missing
                setAppMode('xml');
                setIsInitialLoading(true);
                setActiveTab('lib-playlists'); // before the wait, as in handleModeSelect
                try {
                    await openStandaloneLibrary({
                        load: (path) =>
                            api.post(
                                '/api/library/load',
                                { path },
                                { timeout: XML_IMPORT_TIMEOUT_MS }
                            ),
                        create,
                        path: 'standalone.xml',
                    });
                    await showLibrary();
                } catch (e) {
                    console.error('Standalone init failed', e);
                    backToChoice('Standalone library not opened', e);
                }
                return;
            }

            if (submode === 'import') {
                // Hand off to XmlImportView — its existing drop-zone handles the upload.
                setAppMode('xml');
                setActiveTab('xml');
                // Don't show the loading splash — the user is about to drop a file.
                return;
            }

            if (submode === 'defined-path') {
                let target = null;
                try {
                    const { open } = await import('@tauri-apps/plugin-dialog');
                    target = await open({
                        title: 'Pick existing XML',
                        multiple: false,
                        filters: [{ name: 'Rekordbox XML', extensions: ['xml'] }],
                    });
                } catch (_) {
                    target = await promptModal({
                        title: 'Existing rekordbox.xml',
                        message: 'Enter the path to an existing rekordbox.xml:',
                    });
                }
                if (!target) return;
                setAppMode('xml');
                setIsInitialLoading(true);
                setActiveTab('lib-playlists'); // before the wait, as in handleModeSelect
                try {
                    const res = await api.post(
                        '/api/library/load',
                        { path: target },
                        { timeout: XML_IMPORT_TIMEOUT_MS }
                    );
                    if (res.data.status !== 'success') {
                        backToChoice('Failed to load XML', res);
                        return;
                    }
                    await checkLibraryStatus();
                } catch (e) {
                    console.error('Defined-path load failed', e);
                    backToChoice('Failed to load XML', e);
                }
            }
        },
        [checkLibraryStatus]
    );

    const handleLoadLibrary = useCallback(async () => {
        const id = toast.loading('Loading library…');
        try {
            const res = await api.post('/api/library/load', null, {
                timeout: XML_IMPORT_TIMEOUT_MS,
            });
            if (res.data.status === 'success') {
                toast.success('Library loaded', { id });
                checkLibraryStatus();
            } else {
                toast.error(`Library not loaded: ${libraryErrorText(res, 'unknown error')}`, {
                    id,
                });
            }
        } catch (e) {
            toast.error(`Library not loaded: ${libraryErrorText(e, 'unknown error')}`, { id });
        }
    }, [checkLibraryStatus]);

    const handleUnloadLibrary = useCallback(async () => {
        if (
            !(await confirmModal({
                title: 'Unload library?',
                message: 'Are you sure you want to unload the library?',
                confirmLabel: 'Unload',
            }))
        )
            return;
        try {
            await api.post('/api/library/unload');
            setAppMode('choice');
            setLibraryStatus({ loaded: false, mode: 'live', tracks: 0, playlists: 0 });
            // Left on purpose: useLibraryTrack alone waits for the next library.
            setPlayerTrack(null);
            dropActiveTrack();
        } catch (e) {
            console.error(e);
        }
    }, [dropActiveTrack, setPlayerTrack]);

    // Not the status itself: a new object per answer would restart the poll below.
    const statusFinal = isStatusFinal(libraryStatus);
    useEffect(() => {
        if ((appMode !== 'xml' && appMode !== 'live') || statusFinal) return undefined;
        return startStatusPoll({ check: checkLibraryStatus, isInitialLoading });
    }, [statusFinal, appMode, isInitialLoading, checkLibraryStatus]);

    // Reveal the Tauri window. Runs ONCE — it used to live in the effect
    // above, whose deps (appMode, libraryStatus.loaded) change during boot,
    // so every change ran the cleanup and cancelled the pending timer before
    // it could fire. The main window is configured `visible: false`, so a
    // cancelled timer means no GUI at all, with the backend running fine
    // behind it. Rust also reveals the window after 10s as a backstop
    // (spawn_window_watchdog), so a failure here degrades to a slow reveal
    // rather than an invisible app. No-op in the browser.
    useEffect(() => {
        if (!window.__TAURI__) return undefined;
        const splashTimer = setTimeout(() => {
            invoke('close_splashscreen').catch((err) =>
                console.error('[boot] close_splashscreen failed', err)
            );
        }, 2000);
        return () => clearTimeout(splashTimer);
    }, []);

    // Auto-load the remembered mode — EXACTLY once.
    //
    // This used to live in the effect above, whose deps include appMode and
    // libraryStatus.loaded. handleModeSelect sets appMode, which re-ran the
    // effect, which called autoInit again — three times on a normal boot. The
    // third run set isInitialLoading back to true after the status poll had
    // already cleared it and reported loaded:true, and at that point nothing
    // could clear it again: the poll is gated on !libraryStatus.loaded and the
    // overlay's escape hatch was gated on the same flag. Result: a full-screen
    // overlay over everything, no way out, reproducing on every restart.
    const autoInitDone = useRef(false);
    useEffect(() => {
        if (autoInitDone.current) return;
        autoInitDone.current = true;
        (async () => {
            try {
                // Waits for the backend first (the desktop sidecar's token comes
                // seconds before it listens). A mode the user picked meanwhile, via
                // the start screen's button, stands.
                await openRememberedMode({
                    waitForBackend,
                    readSettings: async () => (await api.get('/api/settings')).data,
                    currentMode: () => appModeRef.current,
                    open: handleModeSelect,
                    onDecided: () => setBootPending(false),
                });
            } catch (e) {
                console.error('Auto-init failed', e);
            }
        })();
        // handleModeSelect is stable (useCallback with []); the ref guard makes
        // re-runs inert regardless.
    }, [handleModeSelect]);

    // Belt and braces: a loaded library must never leave the overlay up, no
    // matter which path set the flag.
    useEffect(() => {
        if (libraryStatus.loaded) setIsInitialLoading(false);
    }, [libraryStatus.loaded]);

    const handleTrackSelect = useCallback(
        (track) => {
            setActiveTrack(track);
        },
        [setActiveTrack]
    );
    // Fired by the track menus; without clearing it the Player would restart on leaving.
    useEffect(
        () =>
            onOpenTrackEditor((request) => {
                setEditorTrack(request);
                setPlayerTrack(null);
                setActiveTab('track-editor');
            }),
        [setPlayerTrack]
    );
    const clearPlayerTrack = useCallback(() => setPlayerTrack(null), [setPlayerTrack]);

    const handleTrackTaken = useCallback(
        (track) => {
            setActiveTrack((picked) => (picked === track ? null : picked));
        },
        [setActiveTrack]
    );
    const handleTrackEdit = useCallback(
        (track) => {
            setActiveTrack(track);
            setActiveTab('editor');
        },
        [setActiveTrack]
    );
    const handlePlayTrack = useCallback(
        (track) => {
            setPlayerTrack(track);
        },
        [setPlayerTrack]
    );

    // Smart Rename / Batch Comment: the editor and the player keep the selected row.
    useEffect(
        () =>
            onLibraryTracksChanged((changes) => {
                setActiveTrack((track) => refreshTrack(track, changes));
                setPlayerTrack((track) => refreshTrack(track, changes));
            }),
        [setActiveTrack, setPlayerTrack]
    );

    const workspaces = useMemo(() => buildWorkspaces(libraryStatus), [libraryStatus]);
    const currentWorkspace = workspaces.find((w) => w.id === activeWorkspace) || workspaces[0];

    // Keep the workspace tab in sync when the view changes from elsewhere
    // (e.g. "edit track" jumps straight to the editor). Tabs with no workspace
    // — Settings — leave the current workspace untouched.
    useEffect(() => {
        const ws = TAB_WORKSPACE[activeTab];
        if (ws) setActiveWorkspace(ws);
    }, [activeTab]);

    const handleWorkspacePick = useCallback((ws) => {
        setActiveWorkspace(ws.id);
        if (ws.items[0]) setActiveTab(ws.items[0].tab);
    }, []);

    return (
        <div className="flex flex-col h-screen w-screen bg-mx-deepest text-ink-primary overflow-hidden font-sans">
            {appMode === 'choice' &&
                (bootPending ? (
                    <BootScreen onChooseMode={() => setBootPending(false)}>
                        <DotGridBackdrop />
                        <OverlayWindowBar />
                    </BootScreen>
                ) : (
                    <SelectionView onSelect={handleModeSelect} />
                ))}
            {appMode === 'xml-submode' && (
                <XmlSubmodeView onPick={handleXmlSubmode} onBack={() => setAppMode('choice')} />
            )}

            {isInitialLoading && (
                <div className="fixed inset-0 z-[120] bg-mx-deepest flex flex-col items-center justify-center p-8 font-sans">
                    <DotGridBackdrop />
                    <OverlayWindowBar />

                    <div className="relative z-10 flex flex-col items-center max-w-md w-full animate-fade-in">
                        {/* Bar-graph logo, animated */}
                        <div className="flex items-end gap-1 mb-8">
                            {[20, 28, 36, 24, 16].map((h, i) => (
                                <div
                                    key={i}
                                    className="bg-amber2 rounded-[2px] origin-bottom"
                                    style={{
                                        width: 5,
                                        height: h,
                                        animation: `barBounce 0.9s ${i * 0.12}s ease-in-out infinite alternate`,
                                    }}
                                />
                            ))}
                        </div>
                        <h1 className="text-2xl font-semibold text-ink-primary mb-2 tracking-tight">
                            Loading Library
                        </h1>
                        <p className="mx-caption mb-10" style={{ color: 'var(--amber)' }}>
                            LibraryManagementSystem
                        </p>
                        <div className="w-full h-1 bg-line-subtle rounded-full overflow-hidden mb-3">
                            <div
                                className="h-full bg-amber2 transition-all duration-500 ease-out"
                                style={{
                                    width: libraryStatus.loaded
                                        ? '100%'
                                        : libraryStatus.tracks > 0
                                          ? '75%'
                                          : '20%',
                                }}
                            ></div>
                        </div>
                        <div className="flex justify-between w-full px-0.5 mb-8">
                            <span className="mx-caption">Status</span>
                            <span className="mx-caption" style={{ color: 'var(--amber)' }}>
                                {libraryStatus.loaded
                                    ? 'Success'
                                    : `Initializing ${appMode.toUpperCase()}…`}
                            </span>
                        </div>
                        {/* Always reachable. Gating the escape hatch on !libraryStatus.loaded
                hid it in exactly the state that needed it — overlay up while the
                library reports loaded — leaving no way out of a full-screen
                z-[120] panel short of restarting. */}
                        <button
                            onClick={() => setIsInitialLoading(false)}
                            className="mt-8 text-[10px] text-ink-muted hover:text-ink-secondary underline transition-colors uppercase tracking-widest font-semibold"
                        >
                            Manual Bypass
                        </button>
                    </div>
                </div>
            )}

            <TopBar
                workspaces={workspaces}
                activeWorkspace={activeWorkspace}
                activeTab={activeTab}
                onPickWorkspace={handleWorkspacePick}
                setActiveTab={setActiveTab}
                libraryStatus={libraryStatus}
                onLoadLibrary={handleLoadLibrary}
                onUnloadLibrary={handleUnloadLibrary}
            />

            <main className="flex-1 min-h-0 overflow-clip relative z-10 bg-mx-deepest flex flex-col">
                {currentWorkspace.items.length > 1 && (
                    <WorkspaceNav
                        items={currentWorkspace.items}
                        activeTab={activeTab}
                        setActiveTab={setActiveTab}
                        rightSlot={
                            currentWorkspace.id === 'soundcloud' ? (
                                <ScAccountChip />
                            ) : currentWorkspace.id === 'library' ? (
                                <div ref={setLibraryNavSlot} className="flex items-center" />
                            ) : null
                        }
                    />
                )}
                <div className={`flex-1 min-h-0 w-full relative ${playerTrack ? 'pb-20' : ''}`}>
                    {/* Kept-alive views: mounted on first visit, then hidden. */}
                    {isKeptMounted('library') && (
                        <ViewPane
                            key={`eb-library-${shownLibrary.serial}`}
                            active={activeView === 'library'}
                        >
                            <MetadataView
                                mode={metadataMode}
                                navSlot={activeView === 'library' ? libraryNavSlot : null}
                                onSelectTrack={handleTrackSelect}
                                onEditTrack={handleTrackEdit}
                                onPlayTrack={handlePlayTrack}
                                libraryStatus={libraryStatus}
                            />
                        </ViewPane>
                    )}
                    {isKeptMounted('artists') && (
                        <ViewPane
                            key={`eb-artist-hub-${shownLibrary.serial}`}
                            active={activeView === 'artists'}
                        >
                            <ArtistHubView
                                active={activeView === 'artists'}
                                onSelectTrack={handleTrackSelect}
                                onEditTrack={handleTrackEdit}
                                onPlayTrack={handlePlayTrack}
                                libraryStatus={libraryStatus}
                            />
                        </ViewPane>
                    )}
                    {isKeptMounted('import') && (
                        <ViewPane key="eb-import" active={activeView === 'import'}>
                            <ImportView
                                active={activeView === 'import'}
                                onSelectTrack={handleTrackEdit}
                                onImportComplete={checkLibraryStatus}
                                onPlayTrack={handlePlayTrack}
                            />
                        </ViewPane>
                    )}
                    {isKeptMounted('ranking') && (
                        <ViewPane
                            key={`eb-ranking-${shownLibrary.serial}`}
                            active={activeView === 'ranking'}
                        >
                            <RankingView
                                active={activeView === 'ranking'}
                                libraryStatus={libraryStatus}
                                onSelectTrack={handleTrackSelect}
                                onEditTrack={handleTrackEdit}
                            />
                        </ViewPane>
                    )}
                    {isKeptMounted('editor') && (
                        <ViewPane key="eb-editor" active={activeView === 'editor'}>
                            <DjEditDaw
                                track={activeTrack}
                                libraryKey={libraryKey}
                                droppedPicks={droppedPicks}
                                active={activeView === 'editor'}
                                onTrackTaken={handleTrackTaken}
                            />
                        </ViewPane>
                    )}
                    {isKeptMounted('track-editor') && (
                        <ViewPane key="eb-track-editor" active={activeView === 'track-editor'}>
                            <TrackEditorView
                                request={editorTrack}
                                active={activeView === 'track-editor'}
                                libraryStatus={libraryStatus}
                                onOpenStudio={handleTrackEdit}
                                onTakeOver={clearPlayerTrack}
                            />
                        </ViewPane>
                    )}
                    {isKeptMounted('sc-sync') && (
                        <ViewPane key="eb-sc-sync" active={activeView === 'sc-sync'}>
                            <SoundCloudSyncView />
                        </ViewPane>
                    )}

                    {/* Everything else mounts only while its tab is active. */}
                    {activeTab === 'xml' && (
                        <ViewPane key="eb-xml">
                            <XmlImportView onLibraryReplaced={checkLibraryStatus} />
                        </ViewPane>
                    )}
                    {activeTab === 'insights' && (
                        <ViewPane key="eb-insights">
                            <InsightsView libraryStatus={libraryStatus} />
                        </ViewPane>
                    )}
                    {activeTab === 'quality-audit' && (
                        <ViewPane key="eb-quality-audit">
                            <QualityAuditView libraryStatus={libraryStatus} />
                        </ViewPane>
                    )}
                    {activeTab === 'soundcloud' && (
                        <ViewPane key="eb-soundcloud">
                            <SoundCloudView />
                        </ViewPane>
                    )}
                    {activeTab === 'downloads' && (
                        <ViewPane key="eb-downloads">
                            <DownloadManagerView />
                        </ViewPane>
                    )}
                    {activeTab === 'usb' && (
                        <ViewSlot key="eb-usb">
                            <UsbView />
                        </ViewSlot>
                    )}
                    {activeTab === 'usb-settings' && (
                        <ViewSlot key="eb-usb-settings">
                            <UsbSettingsView />
                        </ViewSlot>
                    )}
                    {activeTab.startsWith('util-') && (
                        <ViewSlot key="eb-utilities">
                            <UtilitiesView
                                mode={activeTab.replace('util-', '')}
                                onSelectTrack={handleTrackSelect}
                                onEditTrack={handleTrackEdit}
                                onPlayTrack={(track) => setPlayerTrack(track)}
                                libraryStatus={libraryStatus}
                            />
                        </ViewSlot>
                    )}
                    {activeTab === 'settings' && (
                        <ViewSlot key="eb-settings">
                            <SettingsView />
                        </ViewSlot>
                    )}
                </div>
            </main>

            {/* Hide Player in the Editor workspace's wave views and in Ranking */}
            {!['editor', 'track-editor', 'ranking'].includes(activeTab) && (
                <Player track={playerTrack} onClose={() => setPlayerTrack(null)} />
            )}

            {/* Live import-progress banner (auto-hides when no active task) */}
            <ImportProgressBanner onOpenManager={() => setActiveTab('downloads')} />
        </div>
    );
};
// Global handler for Unhandled Promise Rejections
window.addEventListener('unhandledrejection', (event) => {
    console.error('Unhandled Promise Rejection:', event.reason);
    // Prevent default to avoid crashing the UI thread abruptly
    event.preventDefault();
});

applyTheme(getStoredTheme());
connectTaskPolling(api);

const root = ReactDOM.createRoot(document.getElementById('root'));
root.render(
    <ToastProvider>
        <Toaster
            position="top-center"
            reverseOrder={false}
            toastOptions={{
                duration: 3000,
                style: {
                    background: 'var(--mx-panel)',
                    color: 'var(--ink-primary)',
                    border: '1px solid var(--line-subtle)',
                    fontFamily: 'var(--font-ui)',
                    fontSize: 13,
                    maxWidth: '500px',
                    borderRadius: 6,
                },
                success: { duration: 3000 },
                error: { duration: 4000 },
            }}
        />
        <ConfirmModalRoot />
        <PromptModalRoot />
        <AssignArtistModalRoot />
        <GlobalContextMenu />
        <App />
    </ToastProvider>
);

export default App;
