/**
 * Insights dashboard numbers, derived from the library track list
 * (`GET /api/library/tracks?light=true`). No aggregated insights route exists.
 */

export function deriveStatsFromTracks(tracks) {
    const totalTracks = tracks.length;
    const bpms = tracks.map((t) => parseFloat(t.AverageBpm || t.BPM || 0)).filter((b) => b > 0);
    const avgBpm = bpms.length ? Math.round(bpms.reduce((s, b) => s + b, 0) / bpms.length) : 0;

    // Genre stats
    const genreCounts = {};
    for (const t of tracks) {
        const g = (t.Genre || 'Unknown').trim() || 'Unknown';
        genreCounts[g] = (genreCounts[g] || 0) + 1;
    }
    const genreStats = Object.entries(genreCounts)
        .sort(([, a], [, b]) => b - a)
        .slice(0, 10)
        .map(([name, count]) => ({ name, count, pct: Math.round((count / totalTracks) * 100) }));

    // Key stats
    const keyCounts = {};
    for (const t of tracks) {
        const k = (t.Tonality || t.Key || '').trim();
        if (k) keyCounts[k] = (keyCounts[k] || 0) + 1;
    }
    const uniqueKeys = Object.keys(keyCounts).length;
    // Most common first, all keys: the grid used to show the first 24 in track order,
    // which hid 18 of 42 keys on a real library (the top key 6A among them).
    const keyDistribution = Object.entries(keyCounts)
        .map(([key, count]) => ({ key, count }))
        .sort((a, b) => b.count - a.count);

    // BPM histogram (5 BPM bins, 60-200)
    const bins = {};
    for (const b of bpms) {
        const bin = Math.floor(b / 5) * 5;
        bins[bin] = (bins[bin] || 0) + 1;
    }
    const bpmHistogram = Object.entries(bins)
        .map(([bin, count]) => ({ label: `${bin}`, value: count }))
        .sort((a, b) => parseInt(a.label) - parseInt(b.label));

    // Top played
    const topPlayed = [...tracks]
        .filter((t) => parseInt(t.PlayCount || 0) > 0)
        .sort((a, b) => parseInt(b.PlayCount || 0) - parseInt(a.PlayCount || 0))
        .slice(0, 10)
        .map((t) => ({
            title: t.Title || 'Untitled',
            artist: t.Artist || 'Unknown',
            plays: parseInt(t.PlayCount || 0),
            bpm: parseFloat(t.AverageBpm || t.BPM || 0),
            key: t.Tonality || t.Key || '',
        }));

    return {
        totalTracks,
        avgBpm,
        uniqueKeys,
        topGenre: genreStats[0]?.name || '—',
        bpmHistogram,
        keyDistribution,
        genreStats,
        topPlayed,
    };
}
