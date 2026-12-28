import { appToast } from '../utils/appToast';
import { ToastHost } from './ToastHost';

export const useToast = () => appToast;

/** Holds the one toast host of the app. No state here: a toast must not re-render the app. */
export const ToastProvider = ({ children }) => (
    <>
        <ToastHost />
        {children}
    </>
);
