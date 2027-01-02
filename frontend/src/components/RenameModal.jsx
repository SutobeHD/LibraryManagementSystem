import React, { useState, useEffect, useCallback, useRef } from 'react';
import { X, Check } from 'lucide-react';
import { useDialogFocus } from '../utils/dialogFocus';

const RenameDialog = ({ onClose, onConfirm, initialValue, title }) => {
    const [value, setValue] = useState(initialValue || '');

    const inputRef = useRef(null);
    const dialogRef = useRef(null);

    useEffect(() => {
        setValue(initialValue || '');
    }, [initialValue]);

    const handleConfirm = useCallback(() => onConfirm(value), [onConfirm, value]);
    useDialogFocus(dialogRef, { onConfirm: handleConfirm, onCancel: onClose });

    useEffect(() => inputRef.current?.focus(), []);

    return (
        <div className="fixed inset-0 z-[200] flex items-center justify-center bg-black/60 backdrop-blur-sm animate-fade-in">
            <div
                ref={dialogRef}
                role="dialog"
                aria-modal="true"
                aria-label={title}
                className="bg-mx-shell border border-white/10 rounded-xl p-6 w-96 shadow-2xl scale-100 animate-in fade-in zoom-in duration-200"
            >
                <div className="flex justify-between items-center mb-4">
                    <h3 className="text-lg font-bold text-white">{title}</h3>
                    <button onClick={onClose} className="text-ink-secondary hover:text-white">
                        <X size={20} />
                    </button>
                </div>
                <input
                    ref={inputRef}
                    value={value}
                    onChange={(e) => setValue(e.target.value)}
                    className="input-glass w-full mb-6 font-medium text-lg"
                    placeholder="Enter new name..."
                />
                <div className="flex justify-end gap-3">
                    <button
                        onClick={onClose}
                        className="px-4 py-2 text-sm font-medium text-ink-secondary hover:text-white transition-colors"
                    >
                        Cancel
                    </button>
                    <button
                        onClick={handleConfirm}
                        className="px-4 py-2 text-sm font-medium bg-amber2 hover:bg-amber2 text-white rounded-lg transition-colors flex items-center gap-2"
                    >
                        <Check size={16} /> Save
                    </button>
                </div>
            </div>
        </div>
    );
};

const RenameModal = ({ isOpen, title = 'Rename', ...rest }) =>
    isOpen ? <RenameDialog title={title} {...rest} /> : null;

export default RenameModal;
