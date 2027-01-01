import { useEffect, useState } from 'react';
import { BOOT_ESCAPE_DELAY_MS } from '../config/constants';

/**
 * Start screen: covers the app until it is decided whether the remembered
 * library mode opens or the user picks one (utils/rememberedMode.js). After
 * BOOT_ESCAPE_DELAY_MS it offers the mode choice, so a backend that never
 * answers does not lock the user in. `children` are the backdrop and the window
 * bar that all full-screen overlays share.
 */
const BootScreen = ({ onChooseMode, children }) => {
    const [showEscape, setShowEscape] = useState(false);

    useEffect(() => {
        const timer = setTimeout(() => setShowEscape(true), BOOT_ESCAPE_DELAY_MS);
        return () => clearTimeout(timer);
    }, []);

    return (
        <div className="fixed inset-0 z-[110] bg-mx-deepest flex flex-col items-center justify-center p-8 font-sans">
            {children}
            <div className="relative z-10 flex flex-col items-center max-w-md w-full">
                {/* Bar-graph logo, animated like on the loading overlay */}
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
                    Starting
                </h1>
                <p role="status" className="mx-caption">
                    Waiting for the backend
                </p>
                {/* Fixed height: the button must not shift the logo when it appears. */}
                <div className="mt-8 h-8 flex items-center">
                    {showEscape && (
                        <button
                            onClick={onChooseMode}
                            className="text-[10px] text-ink-muted hover:text-ink-secondary underline transition-colors uppercase tracking-widest font-semibold"
                        >
                            Choose a mode
                        </button>
                    )}
                </div>
            </div>
        </div>
    );
};

export default BootScreen;
