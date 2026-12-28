const GREEN = 'text-emerald-400 bg-emerald-400/10 border-emerald-400/40';

/** Colours of a confidence band, shared by the EXT mark, the dialog and the overview. */
export const BAND_STYLE = {
    confirmed: GREEN, // only the EXT mark: the user confirmed a version
    high: GREEN,
    medium: 'text-yellow-400 bg-yellow-400/10 border-yellow-400/40',
    low: 'text-ink-muted bg-mx-card border-line-subtle',
};
