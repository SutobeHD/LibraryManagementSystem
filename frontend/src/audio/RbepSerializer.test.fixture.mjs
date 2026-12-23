/**
 * Shared by the tests that read .rbep text in Node: a DOMParser stand-in (installed on import)
 * and one project file. Used by `RbepSerializer.test.js` and `daw/dawProjectFlow.test.js`.
 *
 * The fixture has the layout Rekordbox writes (songgrid/orggrid, mastergrid, one-decimal
 * beats, prepared stubs) with made-up metadata.
 */

// Node has no DOMParser: enough of one for the selectors parseRbep uses ("a", "a > b").
class El {
    constructor(name, attrs, parent) {
        this.name = name;
        this.attrs = attrs;
        this.parent = parent;
        this.children = [];
        this.text = '';
    }
    getAttribute(k) {
        return k in this.attrs ? this.attrs[k] : null;
    }
    hasAttribute(k) {
        return k in this.attrs;
    }
    get textContent() {
        return this.text + this.children.map((c) => c.textContent).join('');
    }
    *walk() {
        for (const c of this.children) {
            yield c;
            yield* c.walk();
        }
    }
    querySelectorAll(sel) {
        const parts = sel.split('>').map((s) => s.trim());
        const name = parts[parts.length - 1];
        const parentName = parts.length > 1 ? parts[parts.length - 2] : null;
        return [...this.walk()].filter(
            (e) => e.name === name && (!parentName || e.parent?.name === parentName)
        );
    }
    querySelector(sel) {
        return this.querySelectorAll(sel)[0] || null;
    }
}
const ENTITIES = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'" };
const unescape = (s) =>
    s.replace(/&(amp|lt|gt|quot|apos|#\d+);/g, (_, e) =>
        e[0] === '#' ? String.fromCodePoint(Number(e.slice(1))) : ENTITIES[e]
    );
globalThis.DOMParser = class {
    parseFromString(xml) {
        const root = new El('#document', {}, null);
        let cur = root;
        const re =
            /<\?[^>]*\?>|<\/([\w:-]+)\s*>|<([\w:-]+)((?:\s+[\w:-]+="[^"]*")*)\s*(\/?)>|([^<]+)/g;
        let m;
        while ((m = re.exec(xml))) {
            if (m[1]) cur = cur.parent;
            else if (m[2]) {
                const attrs = {};
                for (const a of m[3].matchAll(/([\w:-]+)="([^"]*)"/g)) attrs[a[1]] = unescape(a[2]);
                const el = new El(m[2], attrs, cur);
                cur.children.push(el);
                if (!m[4]) cur = el;
            } else if (m[5] && cur !== root) cur.text += unescape(m[5]);
        }
        return root;
    }
};

export const MS_PER_BEAT = 60000 / 128;
// Rekordbox's number format: "20.0", "488.75".
const rb = (v) => (Number.isInteger(v) ? v.toFixed(1) : String(v));
const beats = (n, firstMs, indent) =>
    Array.from(
        { length: n },
        (_, i) =>
            `${indent}<beat index="${i}" bpm="128.0" position="${rb(firstMs + i * MS_PER_BEAT)}"/>`
    ).join('\n');

// 64-beat song (first beat 20 ms); edit: beats 0-16, 8-16 again, then 16-64 -> 72 beats.
// Layout, number format, entities, <prepared> cue and trailing elements as Rekordbox writes them.
export const FIXTURE = `<?xml version="1.0" encoding="UTF-8"?>

<project>
  <info>
    <app>rekordbox</app>
    <version>1</version>
  </info>
  <tracks>
    <track trackid="1">
      <song id="1001" uuid="00000000-0000-4000-8000-000000000001">
        <title>Test &amp; Wavegro&#223;</title>
        <artist>Test Artist</artist>
        <album>Test Album</album>
        <filepath>C:/Music/test.flac</filepath>
      </song>
      <edit>
        <position>
          <data>
            <section start="0.0" end="16.0" songstart="0.0" songend="16.0"/>
            <section start="16.0" end="24.0" songstart="8.0" songend="16.0"/>
            <section start="24.0" end="72.0" songstart="16.0" songend="64.0"/>
          </data>
        </position>
        <volume>
          <data>
            <section start="0.0" end="72.0" vol="0.75"/>
          </data>
        </volume>
        <bpm>
          <data>
            <section start="0.0" end="72.0" bpm="128.0"/>
          </data>
        </bpm>
        <prepared>
          <hotcue>
            <data>
              <element cueid="0" loop="0" in="33.0" out="-1.797693134862316e308">
                <appended cueid="-1037917393" status="1" color="-1" looplennumer="0" looplendenom="0"
                          colortable="0">
                  <comment></comment>
                </appended>
              </element>
            </data>
          </hotcue>
          <memorycue>
            <data/>
          </memorycue>
          <activecensor>
            <data/>
          </activecensor>
        </prepared>
      </edit>
      <songgrid length="30000" bpm="128.0" indexoffset="1">
        <orggrid indexoffset="3">
          <data>
${beats(64, 20, '            ')}
          </data>
        </orggrid>
      </songgrid>
    </track>
  </tracks>
  <mastergrid indexoffset="2">
    <data>
${beats(72, 0, '      ')}
    </data>
  </mastergrid>
  <palettes/>
  <settings quantizebeat="0"/>
</project>
`;
