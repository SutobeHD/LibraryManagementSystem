/** What `useToast()` returns: short names on top of react-hot-toast, shown by `ToastHost`. */
import toast from 'react-hot-toast';

/**
 * @param {string} message
 * @param {'success'|'info'|'warning'|'error'} type
 * @param {number} [duration] milliseconds; without it the level decides
 */
const addToast = (message, type = 'info', duration) => {
    const options = duration === undefined ? {} : { duration };
    if (type === 'success' || type === 'error') return toast[type](message, options);
    return toast(message, { ...options, level: type });
};

// One object for the whole app: a new one per render would re-render every consumer
// (PlaylistBrowser -> the whole TrackTable).
export const appToast = {
    addToast,
    success: (message) => addToast(message, 'success'),
    error: (message) => addToast(message, 'error'),
    info: (message) => addToast(message, 'info'),
    warning: (message) => addToast(message, 'warning'),
};
