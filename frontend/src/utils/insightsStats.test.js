import { test } from 'node:test';
import assert from 'node:assert/strict';

import { deriveStatsFromTracks } from './insightsStats.js';

const track = (i, over = {}) => ({ ID: String(i), Title: `T${i}`, Artist: 'A', ...over });

test('key distribution lists every key, most common first', () => {
    // 30 rare keys first in track order, the common key last: the grid used to show
    // the first 24 entries in track order and never reached 6A.
    const tracks = [];
    for (let i = 0; i < 30; i++) tracks.push(track(i, { Key: `K${i}` }));
    for (let i = 30; i < 40; i++) tracks.push(track(i, { Key: '6A' }));
    tracks.push(track(40, { Key: '' }));

    const s = deriveStatsFromTracks(tracks);

    assert.equal(s.uniqueKeys, 31);
    assert.equal(s.keyDistribution.length, 31);
    assert.deepEqual(s.keyDistribution[0], { key: '6A', count: 10 });
    assert.equal(
        s.keyDistribution.reduce((n, k) => n + k.count, 0),
        40,
        'every keyed track is counted once'
    );
});

test('kpis, bpm bins, genres and top played', () => {
    const tracks = [
        track(1, { BPM: 128.4, Genre: 'Techno', PlayCount: 3 }),
        track(2, { BPM: 129.9, Genre: 'Techno', PlayCount: 0 }),
        track(3, { BPM: 0, Genre: '  ', PlayCount: 7 }),
        track(4, { BPM: 151, Genre: '', PlayCount: '2' }),
    ];

    const s = deriveStatsFromTracks(tracks);

    assert.equal(s.totalTracks, 4);
    assert.equal(s.avgBpm, Math.round((128.4 + 129.9 + 151) / 3));
    assert.deepEqual(s.bpmHistogram, [
        { label: '125', value: 2 },
        { label: '150', value: 1 },
    ]);
    assert.deepEqual(
        s.genreStats.map((g) => [g.name, g.count, g.pct]),
        [
            ['Techno', 2, 50],
            ['Unknown', 2, 50],
        ]
    );
    assert.deepEqual(
        s.topPlayed.map((t) => [t.title, t.plays]),
        [
            ['T3', 7],
            ['T1', 3],
            ['T4', 2],
        ]
    );
});
