import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import ReactDOM from 'react-dom';
import { Check, ChevronRight, Copy } from 'lucide-react';
import { copyText } from './menuActions';
import {
    SEPARATOR,
    filterSubmenu,
    isEditableTarget,
    normalizeItems,
    selectionAt,
} from './contextMenuModel';

// App-wide right-click menu. Every surface that reacts to a right-click renders
// this instead of letting the WebView show its browser menu (Reload / Inspect /
// Save image… never make sense inside the app). The look is the Library track
// menu's.
//
// item shape:
//   { id, label, icon: LucideIcon, onSelect, disabled, danger, hint, title,
//     tone: 'ok' | 'info' | 'soundcloud', checked: bool (check mark),
//     keepOpen: bool (stays open after select, e.g. column toggles),
//     children: [items] (flyout submenu), searchable, searchPlaceholder, emptyLabel }
//   { separator: true }

const MENU_MARGIN = 8;
const SUBMENU_CLOSE_DELAY_MS = 250;
// Match the flyout's min-w-[200px] / max-h-[320px]: used to decide which side it opens on.
const SUBMENU_MIN_WIDTH_PX = 200;
const SUBMENU_MAX_HEIGHT_PX = 320;

const TONE_CLASS = {
    default: 'hover:bg-mx-hover hover:text-amber2',
    danger: 'hover:bg-bad/10 hover:text-bad',
    ok: 'hover:bg-mx-hover hover:text-ok',
    info: 'hover:bg-mx-hover hover:text-info',
    soundcloud: 'hover:bg-[#ff5500]/10 hover:text-[#ff5500]',
};

const itemClass = (item) =>
    `w-full flex items-center gap-3 px-4 py-2 text-[12px] text-left text-ink-secondary transition-colors disabled:opacity-30 disabled:cursor-default ${
        TONE_CLASS[item.danger ? 'danger' : item.tone] || TONE_CLASS.default
    }`;

const ItemContent = ({ item, trailing }) => {
    const Icon = item.icon;
    return (
        <>
            {Icon ? (
                <Icon size={14} className="shrink-0" />
            ) : (
                <span className="w-[14px] shrink-0" />
            )}
            <span className="flex-1 truncate">{item.label}</span>
            {item.hint && <span className="mx-caption shrink-0">{item.hint}</span>}
            {typeof item.checked === 'boolean' && (
                <Check
                    size={12}
                    className={`shrink-0 text-amber2 ${item.checked ? '' : 'invisible'}`}
                />
            )}
            {trailing}
        </>
    );
};

const SubmenuItem = ({ item, onClose }) => {
    const [open, setOpen] = useState(false);
    const [query, setQuery] = useState('');
    const [side, setSide] = useState({ right: true, down: true });
    const anchorRef = useRef(null);
    const closeTimer = useRef(null);

    const cancelClose = useCallback(() => {
        if (closeTimer.current) clearTimeout(closeTimer.current);
        closeTimer.current = null;
    }, []);
    const show = () => {
        cancelClose();
        setOpen(true);
    };
    // Delayed, so the cursor can travel from the row into the flyout.
    const hideSoon = () => {
        cancelClose();
        closeTimer.current = setTimeout(() => setOpen(false), SUBMENU_CLOSE_DELAY_MS);
    };
    useEffect(() => cancelClose, [cancelClose]);

    // Open towards the side with room; near the right / bottom edge the flyout flips.
    useLayoutEffect(() => {
        const el = anchorRef.current;
        if (!open || !el) return;
        const r = el.getBoundingClientRect();
        setSide({
            right: r.right + SUBMENU_MIN_WIDTH_PX + MENU_MARGIN <= window.innerWidth,
            down: r.top + SUBMENU_MAX_HEIGHT_PX + MENU_MARGIN <= window.innerHeight,
        });
    }, [open]);

    const children = filterSubmenu(item.children, item.searchable ? query : '');
    return (
        <div ref={anchorRef} className="relative" onMouseEnter={show} onMouseLeave={hideSoon}>
            <button
                type="button"
                role="menuitem"
                aria-haspopup="menu"
                aria-expanded={open}
                data-menu-item={item.id}
                disabled={item.disabled}
                title={item.title}
                onClick={() => setOpen((v) => !v)}
                className={itemClass(item)}
            >
                <ItemContent
                    item={item}
                    trailing={<ChevronRight size={12} className="shrink-0 text-ink-muted" />}
                />
            </button>
            {open && !item.disabled && (
                <div
                    role="menu"
                    data-submenu={item.id}
                    className={`absolute ${side.right ? 'left-full -ml-px' : 'right-full -mr-px'} ${
                        side.down ? 'top-0' : 'bottom-0'
                    } z-[210] bg-mx-panel border border-line-default rounded-mx-md shadow-mx-lg py-1 min-w-[200px] max-w-[320px] max-h-[320px] overflow-y-auto`}
                    onMouseEnter={show}
                    onMouseLeave={hideSoon}
                >
                    {item.searchable && (
                        <input
                            type="text"
                            value={query}
                            onChange={(e) => setQuery(e.target.value)}
                            placeholder={item.searchPlaceholder || 'Search…'}
                            autoFocus
                            className="w-full px-3 py-1.5 mb-1 bg-mx-card border-b border-line-subtle text-[11px] text-ink-primary focus:outline-none"
                        />
                    )}
                    {children.length ? (
                        children.map((child, i) => (
                            <ContextMenuItem
                                key={child.id || `sep-${i}`}
                                item={child}
                                onClose={onClose}
                            />
                        ))
                    ) : (
                        <div className="px-4 py-1.5 text-[11px] text-ink-muted">
                            {item.emptyLabel || 'Nothing found'}
                        </div>
                    )}
                </div>
            )}
        </div>
    );
};

const ContextMenuItem = ({ item, onClose }) => {
    if (item.separator) return <div role="separator" className="h-px bg-line-subtle my-1" />;
    if (item.children) return <SubmenuItem item={item} onClose={onClose} />;
    const checkable = typeof item.checked === 'boolean';
    return (
        <button
            type="button"
            role={checkable ? 'menuitemcheckbox' : 'menuitem'}
            aria-checked={checkable ? item.checked : undefined}
            data-menu-item={item.id}
            disabled={item.disabled}
            title={item.title}
            onClick={() => {
                if (item.disabled) return;
                if (!item.keepOpen) onClose();
                item.onSelect?.();
            }}
            className={itemClass(item)}
        >
            <ItemContent item={item} />
        </button>
    );
};

export const ContextMenu = ({ x, y, items, header, onClose }) => {
    const ref = useRef(null);
    const [pos, setPos] = useState({ top: y, left: x });

    // Clamp into the viewport once the real size is known — a menu opened near
    // the bottom/right edge would otherwise render half off-screen.
    useLayoutEffect(() => {
        const el = ref.current;
        if (!el) return;
        const { width, height } = el.getBoundingClientRect();
        const left = Math.max(MENU_MARGIN, Math.min(x, window.innerWidth - width - MENU_MARGIN));
        const top = Math.max(MENU_MARGIN, Math.min(y, window.innerHeight - height - MENU_MARGIN));
        setPos((prev) => (prev.top === top && prev.left === left ? prev : { top, left }));
    }, [x, y, items]);

    useEffect(() => {
        const onKey = (e) => {
            if (e.key === 'Escape') onClose();
        };
        const onDown = (e) => {
            if (!ref.current?.contains(e.target)) onClose();
        };
        // The flyout list scrolls inside the menu; only an outside scroll moves the anchor.
        const onScroll = (e) => {
            if (!ref.current?.contains(e.target)) onClose();
        };
        window.addEventListener('keydown', onKey);
        window.addEventListener('mousedown', onDown, true);
        window.addEventListener('blur', onClose);
        window.addEventListener('resize', onClose);
        document.addEventListener('scroll', onScroll, true);
        return () => {
            window.removeEventListener('keydown', onKey);
            window.removeEventListener('mousedown', onDown, true);
            window.removeEventListener('blur', onClose);
            window.removeEventListener('resize', onClose);
            document.removeEventListener('scroll', onScroll, true);
        };
    }, [onClose]);

    const visible = normalizeItems(items);
    if (!visible.length) return null;

    return ReactDOM.createPortal(
        <div
            ref={ref}
            data-context-menu="true"
            role="menu"
            className="fixed z-[200] bg-mx-panel border border-line-default rounded-mx-md shadow-mx-lg min-w-[220px] max-w-[320px] py-1 animate-fade-in"
            style={{ top: pos.top, left: pos.left }}
            // React bubbles portal events up the component tree: a right-click inside
            // the menu must not reach the view behind it and open that view's menu.
            onContextMenu={(e) => {
                e.preventDefault();
                e.stopPropagation();
            }}
        >
            {header && (
                <div className="mx-caption px-3 py-2 border-b border-line-subtle truncate">
                    {header}
                </div>
            )}
            {visible.map((item, i) => (
                <ContextMenuItem key={item.id || `sep-${i}`} item={item} onClose={onClose} />
            ))}
        </div>,
        document.body
    );
};

const currentSelection = () => (typeof window !== 'undefined' ? window.getSelection?.() : null);

/**
 * State holder for a single context menu per component.
 *
 *   const ctx = useContextMenu();
 *   <tr onContextMenu={(e) => ctx.open(e, buildItems(row), row.name)} />
 *   {ctx.node}
 *
 * Items that must follow later state (check marks, the latest handlers) are built at
 * render time instead: open with the row as payload and render with a builder.
 *
 *   <tr onContextMenu={(e) => ctx.open(e, row, row.name)} />
 *   {ctx.render((row) => buildItems(row))}
 *
 * `open` steps aside (returns false, event untouched) on a text field, so the
 * app-wide input menu keeps it, and when an item list is empty, so an outer
 * surface's menu can take the click. A right-click inside a text selection adds
 * "Auswahl kopieren" on top.
 */
export function useContextMenu() {
    const [state, setState] = useState(null);
    const close = useCallback(() => setState(null), []);
    const open = useCallback((e, itemsOrPayload, header) => {
        if (isEditableTarget(e.target)) return false;
        if (Array.isArray(itemsOrPayload) && !normalizeItems(itemsOrPayload).length) return false;
        e.preventDefault();
        e.stopPropagation();
        setState({
            x: e.clientX,
            y: e.clientY,
            payload: itemsOrPayload,
            header,
            selection: selectionAt(currentSelection(), e.target),
        });
        return true;
    }, []);

    const render = (build) => {
        if (!state) return null;
        const built = build ? build(state.payload) : state.payload;
        if (!Array.isArray(built)) return null;
        const items = state.selection
            ? [
                  {
                      id: 'copy-selection',
                      label: 'Auswahl kopieren',
                      icon: Copy,
                      onSelect: () => copyText(state.selection),
                  },
                  SEPARATOR,
                  ...built,
              ]
            : built;
        return (
            <ContextMenu
                x={state.x}
                y={state.y}
                items={items}
                header={state.header}
                onClose={close}
            />
        );
    };

    return { open, close, render, node: render(), isOpen: !!state };
}

export default ContextMenu;
