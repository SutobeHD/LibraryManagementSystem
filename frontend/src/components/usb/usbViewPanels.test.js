/**
 * Which cards the USB view shows for a connected and for an absent stick: the real UsbView,
 * rendered to HTML. Only the HTTP client is a stand-in.
 *
 *   node --test frontend/src/components/usb/usbViewPanels.test.js
 */
import { after, before, test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

import { createServer } from 'vite';

// Effects do not run on the server, so the state they would load is handed in: UsbView's first
// three useState calls are devices, profiles and the selected id. Patched before Vite loads React.
const React = createRequire(import.meta.url)('react');
const realUseState = React.useState;
let seeds = [];
React.useState = (initial) => realUseState(seeds.length ? seeds.shift() : initial);

const STICK = {
    device_id: 'USB_TEST',
    label: 'TESTSTICK',
    drive: 'Q:',
    is_rekordbox: true,
    sync_playlists: ['1'],
};

let vite;
let render;

before(async () => {
    vite = await createServer({
        root: fileURLToPath(new URL('../../../', import.meta.url)),
        configFile: false,
        logLevel: 'error',
        appType: 'custom',
        server: { middlewareMode: true, hmr: false, ws: false, watch: null },
        optimizeDeps: { noDiscovery: true },
        esbuild: { jsx: 'automatic' },
        css: { postcss: {} },
        plugins: [
            {
                name: 'api-stub',
                enforce: 'pre',
                resolveId: (id) => (/\/api\/api(\.js)?$/.test(id) ? '\0api-stub' : null),
                load: (id) => (id === '\0api-stub' ? 'export default {};' : null),
            },
        ],
    });
    const { renderToStaticMarkup } = await import('react-dom/server');
    const { default: UsbView } = await vite.ssrLoadModule('/src/components/UsbView.jsx');
    render = (devices, profiles) => {
        seeds = [devices, profiles, STICK.device_id];
        return renderToStaticMarkup(React.createElement(UsbView));
    };
});

after(async () => {
    React.useState = realUseState;
    await vite?.close();
});

const count = (html, text) => html.split(text).length - 1;

test('an absent stick shows the playlist picker once and no USB library', () => {
    const html = render([], [STICK]);
    assert.ok(html.includes('Stick not connected'), 'the profile is selected and absent');
    assert.equal(count(html, 'Select Playlists'), 1);
    assert.equal(count(html, 'USB Library'), 0);
    assert.equal(count(html, 'Run sync to populate'), 0);
    assert.equal(count(html, 'RB DB'), 0);
});

test('a connected stick shows the playlist picker and the USB library once each', () => {
    const html = render([STICK], [STICK]);
    assert.ok(!html.includes('Stick not connected'), 'the stick is connected');
    assert.equal(count(html, 'Select Playlists'), 1);
    assert.equal(count(html, 'USB Library'), 1);
    assert.equal(count(html, 'RB DB'), 1);
});

test('the Sync card counts the ticked playlists for every USB type', () => {
    for (const type of ['Collection', 'MainCollection', 'PartCollection', 'SetStick']) {
        const stick = { ...STICK, type };
        const html = render([stick], [stick]);
        assert.ok(html.includes('1 playlists selected'), type);
        assert.ok(!html.includes('Full Collection'), type);
    }
});
