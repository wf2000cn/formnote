'use strict';

const { describe, test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const url = require('node:url');
const zlib = require('node:zlib');

const ROOT = path.resolve(__dirname, '..');
const INDEX_HTML = path.join(ROOT, 'index.html');
const VERSION_FILE = path.join(ROOT, 'VERSION');
const SEMVER_RE = /^v\d+\.\d+\.\d+$/;
const EXPECTED_VERSION = fs.readFileSync(VERSION_FILE, 'utf8').trim();
assert.match(EXPECTED_VERSION, SEMVER_RE, `Invalid VERSION content: ${JSON.stringify(EXPECTED_VERSION)}`);

// Minimal CRC32 + ZIP builder (supports store method=0 and raw deflate method=8) for 3MF fixtures.
const CRC_TABLE = (() => {
  const t = new Uint32Array(256);
  for (let i = 0; i < 256; i++) {
    let c = i;
    for (let k = 0; k < 8; k++) c = (c & 1) ? (0xedb88320 ^ (c >>> 1)) : (c >>> 1);
    t[i] = c >>> 0;
  }
  return t;
})();

function crc32(buf) {
  let c = 0xffffffff;
  for (let i = 0; i < buf.length; i++) c = CRC_TABLE[(c ^ buf[i]) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

function buildZip(entries) {
  const localParts = [];
  const centralParts = [];
  let offset = 0;
  for (const { name, data, method = 0, rawCompressed = null, overrideSize = null } of entries) {
    const nameBuf = Buffer.from(name, 'utf8');
    const rawBuf = Buffer.isBuffer(data) ? data : Buffer.from(String(data), 'utf8');
    const packed = rawCompressed
      ? rawCompressed
      : method === 8
        ? zlib.deflateRawSync(rawBuf)
        : rawBuf;
    const uncompSize = overrideSize != null ? overrideSize : rawBuf.length;
    const crc = crc32(rawBuf);

    const lh = Buffer.alloc(30);
    lh.writeUInt32LE(0x04034b50, 0);
    lh.writeUInt16LE(20, 4);
    lh.writeUInt16LE(0, 6);
    lh.writeUInt16LE(method, 8);
    lh.writeUInt16LE(0, 10);
    lh.writeUInt16LE(0, 12);
    lh.writeUInt32LE(crc, 14);
    lh.writeUInt32LE(packed.length, 18);
    lh.writeUInt32LE(uncompSize, 22);
    lh.writeUInt16LE(nameBuf.length, 26);
    lh.writeUInt16LE(0, 28);
    localParts.push(lh, nameBuf, packed);

    const ch = Buffer.alloc(46);
    ch.writeUInt32LE(0x02014b50, 0);
    ch.writeUInt16LE(20, 4);
    ch.writeUInt16LE(20, 6);
    ch.writeUInt16LE(0, 8);
    ch.writeUInt16LE(method, 10);
    ch.writeUInt16LE(0, 12);
    ch.writeUInt16LE(0, 14);
    ch.writeUInt32LE(crc, 16);
    ch.writeUInt32LE(packed.length, 20);
    ch.writeUInt32LE(uncompSize, 24);
    ch.writeUInt16LE(nameBuf.length, 28);
    ch.writeUInt16LE(0, 30);
    ch.writeUInt16LE(0, 32);
    ch.writeUInt16LE(0, 34);
    ch.writeUInt16LE(0, 36);
    ch.writeUInt32LE(0, 38);
    ch.writeUInt32LE(offset, 42);
    centralParts.push(ch, nameBuf);

    offset += lh.length + nameBuf.length + packed.length;
  }
  const centralBuf = Buffer.concat(centralParts);
  const eocd = Buffer.alloc(22);
  eocd.writeUInt32LE(0x06054b50, 0);
  eocd.writeUInt16LE(0, 4);
  eocd.writeUInt16LE(0, 6);
  eocd.writeUInt16LE(entries.length, 8);
  eocd.writeUInt16LE(entries.length, 10);
  eocd.writeUInt32LE(centralBuf.length, 12);
  eocd.writeUInt32LE(offset, 16);
  eocd.writeUInt16LE(0, 20);
  return Buffer.concat([...localParts, centralBuf, eocd]);
}

function makeBinaryStl(triCount, { mutate = null, header = 'FormNote test binary STL' } = {}) {
  const buf = Buffer.alloc(84 + 50 * triCount);
  buf.write(header, 0, Math.min(80, header.length), 'utf8');
  buf.writeUInt32LE(triCount, 80);
  for (let i = 0; i < triCount; i++) {
    const base = 84 + i * 50;
    // normal (0,0,1)
    buf.writeFloatLE(0, base);
    buf.writeFloatLE(0, base + 4);
    buf.writeFloatLE(1, base + 8);
    // triangle vertices
    const x = (i % 100) * 0.1;
    buf.writeFloatLE(x, base + 12); buf.writeFloatLE(0, base + 16); buf.writeFloatLE(0, base + 20);
    buf.writeFloatLE(x + 1, base + 24); buf.writeFloatLE(0, base + 28); buf.writeFloatLE(0, base + 32);
    buf.writeFloatLE(x, base + 36); buf.writeFloatLE(1, base + 40); buf.writeFloatLE(0, base + 44);
  }
  if (mutate) mutate(buf);
  return buf;
}

function make3mfXml({ objectName = 'Cube', vertices, triangles, doctype = '' }) {
  const vXml = vertices.map(([x, y, z]) => `<vertex x="${x}" y="${y}" z="${z}"/>`).join('');
  const tXml = triangles.map(([a, b, c]) => `<triangle v1="${a}" v2="${b}" v3="${c}"/>`).join('');
  return `<?xml version="1.0" encoding="UTF-8"?>${doctype}<model unit="millimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"><resources><object id="1" name="${objectName}" type="model"><mesh><vertices>${vXml}</vertices><triangles>${tXml}</triangles></mesh></object></resources><build><item objectid="1"/></build></model>`;
}

class BrowserHarness {
  constructor() {
    this.profile = fs.mkdtempSync(path.join(os.tmpdir(), 'formnote-i18n-drawer-'));
    this.seq = 0;
    this.session = undefined;
    this.buffer = '';
    this.pending = new Map();
    this.onLoad = null;
    this.chrome = null;
  }

  async start() {
    this.chrome = spawn(
      process.env.CHROME || 'google-chrome',
      [
        '--headless',
        '--no-sandbox',
        '--disable-dev-shm-usage',
        '--use-angle=swiftshader',
        '--enable-unsafe-swiftshader',
        '--remote-debugging-pipe',
        '--user-data-dir=' + this.profile,
        '--window-size=1280,900',
      ],
      { stdio: ['ignore', 'ignore', 'ignore', 'pipe', 'pipe'] }
    );
    this.chrome.stdio[4].setEncoding('utf8').on('data', chunk => {
      this.buffer += chunk;
      let end;
      while ((end = this.buffer.indexOf('\0')) >= 0) {
        const msg = JSON.parse(this.buffer.slice(0, end));
        this.buffer = this.buffer.slice(end + 1);
        if (msg.method === 'Page.loadEventFired') this.onLoad?.();
        if (msg.id) {
          const p = this.pending.get(msg.id);
          this.pending.delete(msg.id);
          msg.error ? p.reject(new Error(msg.error.message)) : p.resolve(msg.result);
        }
      }
    });

    const { targetId } = await this.send('Target.createTarget', { url: 'about:blank' }, undefined);
    this.session = (await this.send('Target.attachToTarget', { targetId, flatten: true }, undefined)).sessionId;
    await this.send('Page.enable');
    await this.send('Runtime.enable');
    await this.navigate(url.pathToFileURL(INDEX_HTML).href);
    await this.paint();
  }

  send(method, params = {}, sessionId = this.session) {
    return new Promise((resolve, reject) => {
      const id = ++this.seq;
      this.pending.set(id, { resolve, reject });
      this.chrome.stdio[3].write(JSON.stringify({ id, method, params, sessionId }) + '\0');
    });
  }

  async navigate(href) {
    const loaded = new Promise(r => { this.onLoad = r; });
    await this.send('Page.navigate', { url: href });
    await loaded;
  }

  async evaluate(expression) {
    const r = await this.send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
    if (r.exceptionDetails) {
      throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
    }
    return r.result.value;
  }

  paint() {
    return this.evaluate('new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))');
  }

  async setViewport(width, height) {
    await this.send('Emulation.setDeviceMetricsOverride', {
      width,
      height,
      deviceScaleFactor: 1,
      mobile: width <= 720,
    });
    await this.paint();
  }

  async importFile(inputId, filename, contentBuf, mime = 'application/octet-stream') {
    const b64 = Buffer.isBuffer(contentBuf)
      ? contentBuf.toString('base64')
      : Buffer.from(String(contentBuf), 'utf8').toString('base64');
    await this.evaluate(`(async () => {
      const bin = atob(${JSON.stringify(b64)});
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      const file = new File([bytes], ${JSON.stringify(filename)}, { type: ${JSON.stringify(mime)} });
      const dt = new DataTransfer();
      dt.items.add(file);
      const input = document.getElementById(${JSON.stringify(inputId)});
      input.files = dt.files;
      input.dispatchEvent(new Event('change', { bubbles: true }));
      await new Promise(r => setTimeout(r, 80));
    })()`);
    await this.paint();
    return this.evaluate(`({
      status: document.getElementById('status').textContent,
      statusRole: document.getElementById('status').getAttribute('role'),
      statusIsError: document.getElementById('status').classList.contains('error'),
      hud: document.getElementById('hud').textContent,
      partNames: Array.from(document.querySelectorAll('#parts .part span')).map(s => s.textContent),
      xss: window.__xss ?? null
    })`);
  }

  async close() {
    if (this.chrome) {
      const exited = new Promise(resolve => this.chrome.once('exit', resolve));
      this.chrome.kill();
      await Promise.race([exited, new Promise(resolve => setTimeout(resolve, 1500))]);
    }
    try {
      fs.rmSync(this.profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 50 });
    } catch {}
  }
}

describe('FormNote Viewer: i18n, narrow-screen drawer, and malformed/XSS model inputs', () => {
  const browser = new BrowserHarness();

  before(async () => {
    await browser.start();
  });

  after(async () => {
    await browser.close();
  });

  test('1. Bilingual catalog completeness, live switching (toolbar/panels/editor/measure/error/aria-label/title) and 70/20/10 dark palette', async () => {
    // Verify 70/20/10 dark layering palette tokens in source CSS/JS.
    const htmlSource = fs.readFileSync(INDEX_HTML, 'utf8');
    for (const color of ['#101719', '#151e21', '#212e32', '#364449', '#a1ebce', '#ff9a79', '#9affca', '#ffe690', '#ff6969', '#51dc88', '#65a8ff']) {
      assert.ok(htmlSource.includes(color), `Missing 70/20/10 palette token ${color}`);
    }

    // Create a measurement & note in review mode so dynamic labels and pin aria-labels/titles are populated.
    await browser.evaluate(`(() => {
      const mode = document.getElementById('mode');
      mode.value = 'measure';
      mode.dispatchEvent(new Event('change', { bubbles: true }));
      const cv = document.getElementById('cv');
      const r = cv.getBoundingClientRect();
      const clickAt = (fx, fy) => {
        const x = r.left + r.width * fx, y = r.top + r.height * fy;
        cv.dispatchEvent(new PointerEvent('pointerdown', { pointerId: 1, button: 0, clientX: x, clientY: y, bubbles: true }));
        cv.dispatchEvent(new PointerEvent('pointerup', { pointerId: 1, button: 0, clientX: x, clientY: y, bubbles: true }));
      };
      clickAt(0.45, 0.5);
      clickAt(0.55, 0.5);
      mode.value = 'pin';
      mode.dispatchEvent(new Event('change', { bubbles: true }));
      clickAt(0.5, 0.5);
    })()`);
    await browser.paint();

    // Verify default Chinese state.
    const zhSnap = await browser.evaluate(`({
      lang: document.documentElement.lang,
      title: document.title,
      langBtn: document.getElementById('language').textContent,
      langAria: document.getElementById('language').getAttribute('aria-label'),
      appVersionText: document.getElementById('appVersion').textContent,
      appVersionTitle: document.getElementById('appVersion').getAttribute('title'),
      undo: document.getElementById('undo').textContent,
      solidToggle: document.getElementById('solidToggle').textContent,
      railAria: document.getElementById('railToggle').getAttribute('aria-label'),
      asideAria: document.getElementById('toolPanel').getAttribute('aria-label'),
      cvAria: document.getElementById('cv').getAttribute('aria-label'),
      axesAria: document.getElementById('axes').getAttribute('aria-label'),
      minusAria: document.getElementById('minus').getAttribute('aria-label'),
      plusAria: document.getElementById('plus').getAttribute('aria-label'),
      dims: document.getElementById('dims').textContent,
      hud: document.getElementById('hud').textContent,
      partBtnArias: Array.from(document.querySelectorAll('#parts button')).map(b => b.getAttribute('aria-label')),
      pinTitles: Array.from(document.querySelectorAll('#pins .pin')).map(b => ({ title: b.title, aria: b.getAttribute('aria-label') })),
      measureList: document.getElementById('measureList').textContent,
    })`);
    assert.equal(zhSnap.lang, 'zh-CN');
    assert.equal(zhSnap.title, 'FormNote · 装配审阅台 Plus');
    assert.equal(zhSnap.langBtn, 'English');
    assert.equal(zhSnap.langAria, 'Switch to English');
    assert.match(zhSnap.appVersionText, SEMVER_RE);
    assert.equal(zhSnap.appVersionText, EXPECTED_VERSION);
    assert.equal(zhSnap.appVersionTitle, '当前系统版本');
    assert.equal(zhSnap.undo, '撤销');
    assert.equal(zhSnap.solidToggle, '进入编辑工作台');
    assert.equal(zhSnap.railAria, '打开工具面板');
    assert.equal(zhSnap.asideAria, '审阅与编辑面板');
    assert.match(zhSnap.dims, /原网格包围盒/);
    assert.match(zhSnap.hud, /个零件/);
    assert.ok(zhSnap.partBtnArias.some(s => s.startsWith('隐藏 · ')));
    assert.ok(zhSnap.partBtnArias.some(s => s.startsWith('独显 · ')));

    // Switch to English and check zero leaked Chinese characters across toolbar, panels, aria-label, title, placeholder.
    await browser.evaluate(`document.getElementById('language').click()`);
    await browser.paint();

    const enReviewAudit = await browser.evaluate(`(() => {
      const cjk = /[\u4e00-\u9fff]/;
      const leaks = [];
      for (const el of document.querySelectorAll('header *, main *, footer *')) {
        if (el.id === 'language') continue; // intentional '中文' toggle button
        for (const node of el.childNodes) {
          if (node.nodeType === 3 && cjk.test(node.data)) {
            leaks.push({ tag: el.tagName, id: el.id, text: node.data.trim() });
          }
        }
        for (const attr of ['aria-label', 'title', 'placeholder']) {
          const val = el.getAttribute(attr);
          if (val && cjk.test(val)) leaks.push({ tag: el.tagName, id: el.id, attr, val });
        }
      }
      return {
        lang: document.documentElement.lang,
        title: document.title,
        langBtn: document.getElementById('language').textContent,
        langAria: document.getElementById('language').getAttribute('aria-label'),
        appVersionText: document.getElementById('appVersion').textContent,
        appVersionTitle: document.getElementById('appVersion').getAttribute('title'),
        railAria: document.getElementById('railToggle').getAttribute('aria-label'),
        asideAria: document.getElementById('toolPanel').getAttribute('aria-label'),
        status: document.getElementById('status').textContent,
        leaks
      };
    })()`);
    assert.equal(enReviewAudit.lang, 'en');
    assert.equal(enReviewAudit.title, 'FormNote · Assembly Review Plus');
    assert.equal(enReviewAudit.langBtn, '中文');
    assert.equal(enReviewAudit.langAria, '切换到中文');
    assert.equal(enReviewAudit.appVersionText, EXPECTED_VERSION);
    assert.equal(enReviewAudit.appVersionTitle, 'Current system version');
    assert.equal(enReviewAudit.railAria, 'Open tools panel');
    assert.equal(enReviewAudit.asideAria, 'Review and edit panel');
    assert.deepEqual(enReviewAudit.leaks, [], `Untranslated Chinese leaked in English review mode: ${JSON.stringify(enReviewAudit.leaks)}`);

    // Enter Single-Part Editor while in English and check editor UI & SVG handle titles.
    await browser.evaluate(`document.getElementById('solidToggle').click()`);
    await browser.paint();
    const enEditorAudit = await browser.evaluate(`(() => {
      const cjk = /[\u4e00-\u9fff]/;
      const leaks = [];
      for (const el of document.querySelectorAll('#solidPanel *, #axes title')) {
        for (const node of el.childNodes) {
          if (node.nodeType === 3 && cjk.test(node.data)) leaks.push({ tag: el.tagName, id: el.id, text: node.data.trim() });
        }
        for (const attr of ['aria-label', 'title', 'placeholder']) {
          const val = el.getAttribute(attr);
          if (val && cjk.test(val)) leaks.push({ tag: el.tagName, id: el.id, attr, val });
        }
      }
      return {
        toggleText: document.getElementById('solidToggle').textContent,
        status: document.getElementById('status').textContent,
        svgTitles: Array.from(document.querySelectorAll('#axes title')).map(t => t.textContent),
        leaks
      };
    })()`);
    assert.equal(enEditorAudit.toggleText, 'Back to review');
    assert.ok(enEditorAudit.svgTitles.some(t => t.startsWith('Move ')));
    assert.ok(enEditorAudit.svgTitles.some(t => t.startsWith('Rotate ')));
    assert.deepEqual(enEditorAudit.leaks, [], `Untranslated Chinese leaked in English editor mode: ${JSON.stringify(enEditorAudit.leaks)}`);

    // Switch back to Chinese inside editor and check real-time re-translation of editor & SVG titles.
    await browser.evaluate(`document.getElementById('language').click()`);
    await browser.paint();
    const zhEditorAudit = await browser.evaluate(`({
      toggleText: document.getElementById('solidToggle').textContent,
      status: document.getElementById('status').textContent,
      svgTitles: Array.from(document.querySelectorAll('#axes title')).map(t => t.textContent),
      applyBtn: document.getElementById('solidApply').textContent,
      opOptions: Array.from(document.getElementById('solidOp').options).map(o => o.textContent),
    })`);
    assert.equal(zhEditorAudit.toggleText, '返回审阅');
    assert.match(zhEditorAudit.status, /正在编辑独立副本/);
    assert.ok(zhEditorAudit.svgTitles.some(t => t.startsWith('移动 ')));
    assert.ok(zhEditorAudit.svgTitles.some(t => t.startsWith('旋转 ')));
    assert.equal(zhEditorAudit.applyBtn, '应用至当前零件');
    assert.deepEqual(zhEditorAudit.opOptions, ['切除', '加料']);

    // Exit editor back to review mode, then verify error banner/status switches live between zh and en.
    await browser.evaluate(`document.getElementById('solidToggle').click()`);
    await browser.paint();
    const errZh = await browser.importFile('jf', 'bad.json', '{not valid json', 'application/json');
    assert.equal(errZh.statusIsError, true);
    assert.equal(errZh.statusRole, 'alert');
    assert.match(errZh.status, /读取失败：审阅 JSON 格式无效/);

    await browser.evaluate(`document.getElementById('language').click()`);
    await browser.paint();
    const errEn = await browser.evaluate(`({
      text: document.getElementById('status').textContent,
      role: document.getElementById('status').getAttribute('role'),
      isErr: document.getElementById('status').classList.contains('error'),
    })`);
    assert.equal(errEn.isErr, true);
    assert.equal(errEn.role, 'alert');
    assert.equal(errEn.text, 'Read failed: Invalid review JSON format');

    // Switch back to zh for subsequent tests.
    await browser.evaluate(`document.getElementById('language').click()`);
    await browser.paint();
  });

  test('2. Narrow-screen drawer state machine, backdrop click, Escape dismiss, focus management, and canvas resize adaptation', async () => {
    // Capture wide viewport canvas width first.
    await browser.setViewport(1280, 900);
    const wideRect = await browser.evaluate(`(() => {
      const r = document.getElementById('cv').getBoundingClientRect();
      return { w: Math.round(r.width), cw: document.getElementById('cv').width };
    })()`);
    assert.ok(wideRect.w > 850, `Expected wide canvas width > 850, got ${wideRect.w}`);

    // Switch to narrow viewport (480x800).
    await browser.setViewport(480, 800);
    const narrowInitial = await browser.evaluate(`(() => {
      const main = document.querySelector('main');
      const toggle = document.getElementById('railToggle');
      const panel = document.getElementById('toolPanel');
      const backdrop = document.getElementById('drawerBackdrop');
      const stage = document.getElementById('stage');
      const r = document.getElementById('cv').getBoundingClientRect();
      return {
        toggleVisible: getComputedStyle(toggle).display !== 'none',
        expanded: toggle.getAttribute('aria-expanded'),
        hasDrawerClass: main.classList.contains('drawer'),
        panelDisplay: getComputedStyle(panel).display,
        panelRole: panel.getAttribute('role'),
        backdropHidden: backdrop.hidden,
        stageInert: stage.inert,
        canvasW: Math.round(r.width),
      };
    })()`);
    assert.equal(narrowInitial.toggleVisible, true);
    assert.equal(narrowInitial.expanded, 'false');
    assert.equal(narrowInitial.hasDrawerClass, false);
    assert.equal(narrowInitial.panelDisplay, 'none');
    assert.equal(narrowInitial.panelRole, null);
    assert.equal(narrowInitial.backdropHidden, true);
    assert.equal(narrowInitial.stageInert, false);
    assert.ok(narrowInitial.canvasW < wideRect.w, `Expected canvas to adapt smaller on narrow screen (${narrowInitial.canvasW} < ${wideRect.w})`);

    // Open drawer via #railToggle -> check state, aria-modal, inert stage, and focus moved into drawer.
    await browser.evaluate(`document.getElementById('railToggle').click()`);
    await browser.paint();
    const opened = await browser.evaluate(`(() => {
      const main = document.querySelector('main');
      const toggle = document.getElementById('railToggle');
      const panel = document.getElementById('toolPanel');
      const backdrop = document.getElementById('drawerBackdrop');
      const stage = document.getElementById('stage');
      return {
        expanded: toggle.getAttribute('aria-expanded'),
        ariaLabel: toggle.getAttribute('aria-label'),
        hasDrawerClass: main.classList.contains('drawer'),
        panelDisplay: getComputedStyle(panel).display,
        panelRole: panel.getAttribute('role'),
        panelModal: panel.getAttribute('aria-modal'),
        backdropHidden: backdrop.hidden,
        backdropDisplay: getComputedStyle(backdrop).display,
        stageInert: stage.inert,
        focusInsidePanel: panel.contains(document.activeElement),
      };
    })()`);
    assert.equal(opened.expanded, 'true');
    assert.equal(opened.ariaLabel, '关闭工具面板');
    assert.equal(opened.hasDrawerClass, true);
    assert.notEqual(opened.panelDisplay, 'none');
    assert.equal(opened.panelRole, 'dialog');
    assert.equal(opened.panelModal, 'true');
    assert.equal(opened.backdropHidden, false);
    assert.equal(opened.backdropDisplay, 'block');
    assert.equal(opened.stageInert, true);
    assert.equal(opened.focusInsidePanel, true);

    // Click backdrop to dismiss drawer -> verify closed and focus returned to #railToggle.
    await browser.evaluate(`document.getElementById('drawerBackdrop').click()`);
    await browser.paint();
    const afterBackdrop = await browser.evaluate(`({
      expanded: document.getElementById('railToggle').getAttribute('aria-expanded'),
      hasDrawerClass: document.querySelector('main').classList.contains('drawer'),
      backdropHidden: document.getElementById('drawerBackdrop').hidden,
      stageInert: document.getElementById('stage').inert,
      panelRole: document.getElementById('toolPanel').getAttribute('role'),
      activeId: document.activeElement?.id,
    })`);
    assert.equal(afterBackdrop.expanded, 'false');
    assert.equal(afterBackdrop.hasDrawerClass, false);
    assert.equal(afterBackdrop.backdropHidden, true);
    assert.equal(afterBackdrop.stageInert, false);
    assert.equal(afterBackdrop.panelRole, null);
    assert.equal(afterBackdrop.activeId, 'railToggle');

    // Reopen drawer and dismiss via real Escape key -> verify closed and focus returned to #railToggle.
    await browser.evaluate(`document.getElementById('railToggle').click()`);
    await browser.paint();
    await browser.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
    await browser.send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
    await browser.paint();
    const afterEsc = await browser.evaluate(`({
      expanded: document.getElementById('railToggle').getAttribute('aria-expanded'),
      hasDrawerClass: document.querySelector('main').classList.contains('drawer'),
      activeId: document.activeElement?.id,
    })`);
    assert.equal(afterEsc.expanded, 'false');
    assert.equal(afterEsc.hasDrawerClass, false);
    assert.equal(afterEsc.activeId, 'railToggle');

    // Entering editor on narrow screen auto-opens drawer; leaving auto-closes it.
    await browser.evaluate(`document.getElementById('solidToggle').click()`);
    await browser.paint();
    assert.equal(await browser.evaluate(`document.querySelector('main').classList.contains('drawer')`), true);
    await browser.evaluate(`document.getElementById('solidToggle').click()`);
    await browser.paint();
    assert.equal(await browser.evaluate(`document.querySelector('main').classList.contains('drawer')`), false);

    // Open drawer in narrow mode, then resize back to wide desktop -> drawer resets cleanly & canvas resizes back.
    await browser.evaluate(`document.getElementById('railToggle').click()`);
    await browser.paint();
    await browser.setViewport(1280, 900);
    const backWide = await browser.evaluate(`(() => {
      const r = document.getElementById('cv').getBoundingClientRect();
      return {
        hasDrawerClass: document.querySelector('main').classList.contains('drawer'),
        expanded: document.getElementById('railToggle').getAttribute('aria-expanded'),
        panelRole: document.getElementById('toolPanel').getAttribute('role'),
        backdropHidden: document.getElementById('drawerBackdrop').hidden,
        stageInert: document.getElementById('stage').inert,
        canvasW: Math.round(r.width),
      };
    })()`);
    assert.equal(backWide.hasDrawerClass, false);
    assert.equal(backWide.expanded, 'false');
    assert.equal(backWide.panelRole, null);
    assert.equal(backWide.backdropHidden, true);
    assert.equal(backWide.stageInert, false);
    assert.ok(Math.abs(backWide.canvasW - wideRect.w) <= 2, `Expected canvas width restored to ~${wideRect.w}, got ${backWide.canvasW}`);
  });

  test('3. STL (ASCII/Binary), OBJ, and 3MF malformed/oversized input rejection preserves existing scene', async () => {
    // Ensure clean state with default Jade/Amber demo.
    await browser.navigate(url.pathToFileURL(INDEX_HTML).href);
    await browser.paint();
    const baselineParts = await browser.evaluate(`Array.from(document.querySelectorAll('#parts .part span')).map(s => s.textContent)`);
    assert.deepEqual(baselineParts, ['Jade', 'Amber']);

    const cases = [
      {
        label: 'Truncated binary STL',
        name: 'trunc.stl',
        data: (() => {
          const b = Buffer.alloc(100);
          b.writeUInt32LE(10, 80);
          return b;
        })(),
        expectedPattern: /二进制 STL 无效或不完整/,
      },
      {
        label: 'Truncated binary STL disguised with "solid" header and invalid UTF-8',
        name: 'solid-bin-trunc.stl',
        data: (() => {
          const b = Buffer.alloc(100);
          b.write('solid fake', 0, 'ascii');
          b[50] = 0xff;
          b[51] = 0xfe;
          b.writeUInt32LE(5, 80);
          return b;
        })(),
        expectedPattern: /二进制 STL 无效或不完整/,
      },
      {
        label: 'Empty binary STL (0 triangles)',
        name: 'empty-bin.stl',
        data: makeBinaryStl(0),
        expectedPattern: /没有三角面/,
      },
      {
        label: 'Binary STL with NaN vertex',
        name: 'nan-bin.stl',
        data: makeBinaryStl(1, { mutate: b => b.writeFloatLE(Number.NaN, 96) }),
        expectedPattern: /坐标无效或过大/,
      },
      {
        label: 'Truncated ASCII STL',
        name: 'trunc-ascii.stl',
        data: 'solid box\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\n',
        expectedPattern: /ASCII STL 不完整/,
      },
      {
        label: 'Empty ASCII STL',
        name: 'empty-ascii.stl',
        data: 'solid empty\nendsolid empty\n',
        expectedPattern: /没有三角面/,
      },
      {
        label: 'ASCII STL with NaN vertex',
        name: 'nan-ascii.stl',
        data: 'solid bad\nfacet normal 0 0 1\nouter loop\nvertex NaN 0 0\nvertex 1 0 0\nvertex 0 1 0\nendloop\nendfacet\nendsolid bad\n',
        expectedPattern: /模型数值无效/,
      },
      {
        label: 'Empty OBJ (vertices only, no faces)',
        name: 'empty.obj',
        data: '# comment\nv 0 0 0\nv 1 0 0\nv 0 1 0\n',
        expectedPattern: /没有三角面/,
      },
      {
        label: 'OBJ with NaN vertex',
        name: 'nan.obj',
        data: 'v NaN 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n',
        expectedPattern: /模型数值无效/,
      },
      {
        label: 'OBJ with out-of-range face index',
        name: 'oob.obj',
        data: 'v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 99\n',
        expectedPattern: /缺少 OBJ 顶点/,
      },
      {
        label: 'Truncated / corrupt 3MF archive',
        name: 'corrupt.3mf',
        data: Buffer.from('PK\x03\x04truncated-garbage'),
        expectedPattern: /3MF 文件无效/,
      },
      {
        label: '3MF with corrupted DEFLATE stream',
        name: 'bad-deflate.3mf',
        data: buildZip([{
          name: '3D/3dmodel.model',
          data: '<model/>',
          method: 8,
          rawCompressed: Buffer.from([0xff, 0xff, 0xff, 0xff, 0x00]),
          overrideSize: 64,
        }]),
        expectedPattern: /3MF ZIP 压缩流已损坏/,
      },
      {
        label: '3MF with XXE DOCTYPE/ENTITY payload',
        name: 'xxe.3mf',
        data: buildZip([{
          name: '3D/3dmodel.model',
          data: make3mfXml({
            doctype: '<!DOCTYPE model [<!ENTITY xxe "evil">]>',
            vertices: [[0, 0, 0], [1, 0, 0], [0, 1, 0]],
            triangles: [[0, 1, 2]],
          }),
        }]),
        expectedPattern: /不支持 XML 实体或文档类型声明/,
      },
      {
        label: '3MF with empty mesh',
        name: 'empty.3mf',
        data: buildZip([{
          name: '3D/3dmodel.model',
          data: make3mfXml({ vertices: [[0, 0, 0]], triangles: [] }),
        }]),
        expectedPattern: /3MF 网格为空/,
      },
      {
        label: '3MF with NaN vertex coordinate',
        name: 'nan.3mf',
        data: buildZip([{
          name: '3D/3dmodel.model',
          data: make3mfXml({
            vertices: [['NaN', 0, 0], [1, 0, 0], [0, 1, 0]],
            triangles: [[0, 1, 2]],
          }),
        }]),
        expectedPattern: /模型数值无效/,
      },
    ];

    for (const c of cases) {
      const res = await browser.importFile('mf', c.name, c.data);
      assert.equal(res.statusIsError, true, `${c.label}: expected error status class`);
      assert.equal(res.statusRole, 'alert', `${c.label}: expected role="alert"`);
      assert.match(res.status, c.expectedPattern, `${c.label}: unexpected status "${res.status}"`);
      assert.deepEqual(res.partNames, ['Jade', 'Amber'], `${c.label}: existing scene should remain intact`);
    }

    // Oversized binary STL (>1,000,000 triangles) and >128 MiB file rejection (constructed in-page to avoid large CDP payloads).
    const over1m = await browser.evaluate(`(async () => {
      const tris = 1000001;
      const buf = new ArrayBuffer(84 + 50 * tris);
      new DataView(buf).setUint32(80, tris, true);
      const dt = new DataTransfer();
      dt.items.add(new File([buf], 'over1m.stl', { type: 'model/stl' }));
      const mf = document.getElementById('mf');
      mf.files = dt.files;
      mf.dispatchEvent(new Event('change', { bubbles: true }));
      await new Promise(r => setTimeout(r, 120));
      return {
        status: document.getElementById('status').textContent,
        role: document.getElementById('status').getAttribute('role'),
        isErr: document.getElementById('status').classList.contains('error'),
        partNames: Array.from(document.querySelectorAll('#parts .part span')).map(s => s.textContent),
      };
    })()`);
    assert.equal(over1m.isErr, true);
    assert.equal(over1m.role, 'alert');
    assert.match(over1m.status, /STL 超过 1,000,000 个三角面/);
    assert.deepEqual(over1m.partNames, ['Jade', 'Amber']);

    const over128m = await browser.evaluate(`(async () => {
      const chunk = new Uint8Array(1024 * 1024);
      const parts = Array.from({ length: 129 }, () => chunk);
      const dt = new DataTransfer();
      dt.items.add(new File(parts, 'over128m.stl', { type: 'model/stl' }));
      const mf = document.getElementById('mf');
      mf.files = dt.files;
      mf.dispatchEvent(new Event('change', { bubbles: true }));
      await new Promise(r => setTimeout(r, 80));
      return {
        status: document.getElementById('status').textContent,
        role: document.getElementById('status').getAttribute('role'),
        isErr: document.getElementById('status').classList.contains('error'),
        partNames: Array.from(document.querySelectorAll('#parts .part span')).map(s => s.textContent),
      };
    })()`);
    assert.equal(over128m.isErr, true);
    assert.equal(over128m.role, 'alert');
    assert.match(over128m.status, /请选择不超过 128 MiB 的非空模型/);
    assert.deepEqual(over128m.partNames, ['Jade', 'Amber']);
  });

  test('4. Malicious filename and part-name XSS payloads across STL, OBJ, and 3MF never execute or inject HTML', async () => {
    const xssFixtures = [
      {
        label: 'ASCII STL with XSS filename and solid name',
        filename: '"><img src=x onerror="window.__xss=1">.stl',
        expectedPart: '<img src=x onerror="window.__xss=2">',
        data: 'solid <img src=x onerror="window.__xss=2">\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 10 0 0\nvertex 0 10 0\nendloop\nendfacet\nendsolid\n',
      },
      {
        label: 'OBJ with XSS filename and object name',
        filename: '<svg onload="window.__xss=3">.obj',
        expectedPart: '"><svg onload="window.__xss=4">',
        data: 'o "><svg onload="window.__xss=4">\nv 0 0 0\nv 10 0 0\nv 0 10 0\nf 1 2 3\n',
      },
      {
        label: '3MF with XSS filename and object name',
        filename: '<script>window.__xss=5</script>.3mf',
        expectedPart: '<img src=x onerror="window.__xss=6">',
        data: buildZip([{
          name: '3D/3dmodel.model',
          data: make3mfXml({
            objectName: '&lt;img src=x onerror=&quot;window.__xss=6&quot;&gt;',
            vertices: [[0, 0, 0], [10, 0, 0], [0, 10, 0]],
            triangles: [[0, 1, 2]],
          }),
        }]),
      },
    ];

    for (const fx of xssFixtures) {
      const res = await browser.importFile('mf', fx.filename, fx.data);
      assert.equal(res.statusIsError, false, `${fx.label}: valid geometry should load cleanly (got: ${res.status})`);
      assert.equal(res.xss, null, `${fx.label}: XSS payload must never execute`);
      assert.ok(res.hud.includes(fx.filename), `${fx.label}: filename should render as plain text in HUD`);
      assert.deepEqual(res.partNames, [fx.expectedPart], `${fx.label}: part name should render as plain text`);

      // Also enter single-part editor to verify #solidTarget and #solidParts remain XSS-safe.
      await browser.evaluate(`document.getElementById('solidToggle').click()`);
      await browser.paint();
      const editorCheck = await browser.evaluate(`({
        injectedImgs: document.querySelectorAll('img').length,
        injectedOnload: document.querySelectorAll('[onload],[onerror]').length,
        solidPartText: Array.from(document.querySelectorAll('#solidParts span')).map(s => s.textContent),
        solidTargetText: Array.from(document.getElementById('solidTarget').options).map(o => o.textContent),
        xss: window.__xss ?? null
      })`);
      assert.equal(editorCheck.injectedImgs, 0, `${fx.label}: no <img> node injected`);
      assert.equal(editorCheck.injectedOnload, 0, `${fx.label}: no onload/onerror attribute injected`);
      assert.equal(editorCheck.xss, null, `${fx.label}: XSS must not fire in editor`);
      assert.deepEqual(editorCheck.solidPartText, [fx.expectedPart]);
      assert.deepEqual(editorCheck.solidTargetText, [fx.expectedPart]);

      // Leave editor before next fixture.
      await browser.evaluate(`document.getElementById('solidToggle').click()`);
      await browser.paint();
    }
  });

  test('5. Top-left #brandLogo inline SVG, #appVersion badge bilingual switching, and <=720px narrow-screen header layout', async () => {
    await browser.setViewport(1280, 900);
    await browser.navigate(url.pathToFileURL(INDEX_HTML).href);
    await browser.paint();

    const inspectBrandAndHeader = () => browser.evaluate(`(() => {
      const header = document.querySelector('header');
      const logo = document.getElementById('brandLogo');
      const title = header.querySelector('b');
      const ver = document.getElementById('appVersion');
      const cv = document.getElementById('cv');
      const hRect = header.getBoundingClientRect();
      const lRect = logo.getBoundingClientRect();
      const tRect = title.getBoundingClientRect();
      const vRect = ver.getBoundingClientRect();
      const cRect = cv.getBoundingClientRect();
      const intersects = (a, b) => !(a.right <= b.left + 0.5 || b.right <= a.left + 0.5 || a.bottom <= b.top + 0.5 || b.bottom <= a.top + 0.5);
      const cjk = /[\\u4e00-\\u9fff]/;
      const headerLeaks = [];
      for (const el of header.querySelectorAll('*')) {
        if (el.id === 'language') continue;
        for (const node of el.childNodes) {
          if (node.nodeType === 3 && cjk.test(node.data)) {
            headerLeaks.push({ tag: el.tagName, id: el.id, text: node.data.trim() });
          }
        }
        for (const attr of ['aria-label', 'title', 'placeholder']) {
          const val = el.getAttribute(attr);
          if (val && cjk.test(val)) headerLeaks.push({ tag: el.tagName, id: el.id, attr, val });
        }
      }
      return {
        lang: document.documentElement.lang,
        logoFirstChild: header.firstElementChild === logo,
        logoTag: logo.tagName.toLowerCase(),
        logoAriaHidden: logo.getAttribute('aria-hidden'),
        logoPolygons: logo.querySelectorAll('polygon').length,
        logoFlexShrink: getComputedStyle(logo).flexShrink,
        logoRect: { left: lRect.left, top: lRect.top, right: lRect.right, bottom: lRect.bottom, width: lRect.width, height: lRect.height },
        titleRect: { left: tRect.left, top: tRect.top, right: tRect.right, bottom: tRect.bottom, width: tRect.width, height: tRect.height },
        verText: ver.textContent.trim(),
        verTitle: ver.getAttribute('title'),
        verFlexShrink: getComputedStyle(ver).flexShrink,
        verRect: { left: vRect.left, top: vRect.top, right: vRect.right, bottom: vRect.bottom, width: vRect.width, height: vRect.height },
        headerRect: { left: hRect.left, top: hRect.top, right: hRect.right, bottom: hRect.bottom, width: hRect.width, height: hRect.height },
        headerScrollWidth: header.scrollWidth,
        docScrollWidth: document.documentElement.scrollWidth,
        innerWidth: window.innerWidth,
        cvHeight: Math.round(cRect.height),
        logoOverlapsTitle: intersects(lRect, tRect),
        logoOverlapsVer: intersects(lRect, vRect),
        titleOverlapsVer: intersects(tRect, vRect),
        headerLeaks,
      };
    })()`);

    // 1) Desktop zh-CN baseline: #brandLogo non-zero SVG at top-left, #appVersion badge text & title.
    const zhDesk = await inspectBrandAndHeader();
    assert.equal(zhDesk.lang, 'zh-CN');
    assert.equal(zhDesk.logoFirstChild, true, '#brandLogo should be the first element in <header>');
    assert.equal(zhDesk.logoTag, 'svg');
    assert.equal(zhDesk.logoAriaHidden, 'true');
    assert.ok(zhDesk.logoPolygons >= 6, `Expected inline SVG polygons >= 6, got ${zhDesk.logoPolygons}`);
    assert.equal(zhDesk.logoFlexShrink, '0');
    assert.ok(zhDesk.logoRect.width >= 20 && zhDesk.logoRect.height >= 20, `Expected non-zero #brandLogo size, got ${zhDesk.logoRect.width}x${zhDesk.logoRect.height}`);
    assert.ok(zhDesk.logoRect.left <= zhDesk.titleRect.left, '#brandLogo should appear to the left of title');
    assert.match(zhDesk.verText, SEMVER_RE);
    assert.equal(zhDesk.verText, EXPECTED_VERSION);
    assert.equal(zhDesk.verTitle, '当前系统版本');
    assert.equal(zhDesk.verFlexShrink, '0');
    assert.ok(zhDesk.verRect.width > 0 && zhDesk.verRect.height > 0, `Expected non-zero #appVersion size, got ${zhDesk.verRect.width}x${zhDesk.verRect.height}`);
    assert.equal(zhDesk.logoOverlapsTitle, false);
    assert.equal(zhDesk.logoOverlapsVer, false);
    assert.equal(zhDesk.titleOverlapsVer, false);

    // 2) Switch to English: verify #appVersion attribute translation, preserved version text, and zero Chinese leakage in header.
    await browser.evaluate(`document.getElementById('language').click()`);
    await browser.paint();
    const enDesk = await inspectBrandAndHeader();
    assert.equal(enDesk.lang, 'en');
    assert.equal(enDesk.verText, EXPECTED_VERSION);
    assert.equal(enDesk.verTitle, 'Current system version');
    assert.ok(enDesk.logoRect.width >= 20 && enDesk.logoRect.height >= 20);
    assert.deepEqual(enDesk.headerLeaks, [], `Untranslated Chinese leaked in English header: ${JSON.stringify(enDesk.headerLeaks)}`);

    // Enter editor in English: #brandLogo and #appVersion remain visible with zero Chinese leakage.
    await browser.evaluate(`document.getElementById('solidToggle').click()`);
    await browser.paint();
    const enEditor = await inspectBrandAndHeader();
    assert.ok(enEditor.logoRect.width >= 20 && enEditor.logoRect.height >= 20, '#brandLogo should stay visible in editor');
    assert.ok(enEditor.verRect.width > 0 && enEditor.verRect.height > 0, '#appVersion should stay visible in editor');
    assert.equal(enEditor.verText, EXPECTED_VERSION);
    assert.equal(enEditor.verTitle, 'Current system version');
    assert.deepEqual(enEditor.headerLeaks, [], `Untranslated Chinese leaked in English editor header: ${JSON.stringify(enEditor.headerLeaks)}`);

    // Exit editor and switch back to Chinese -> verify #appVersion title restores.
    await browser.evaluate(`document.getElementById('solidToggle').click()`);
    await browser.paint();
    await browser.evaluate(`document.getElementById('language').click()`);
    await browser.paint();
    const zhRestored = await inspectBrandAndHeader();
    assert.equal(zhRestored.lang, 'zh-CN');
    assert.equal(zhRestored.verTitle, '当前系统版本');
    assert.equal(zhRestored.verText, EXPECTED_VERSION);

    // 3) <=720px narrow-screen header layout checks (720px breakpoint and 480px narrow viewport).
    for (const [w, h] of [[720, 800], [480, 800]]) {
      await browser.setViewport(w, h);
      const narrow = await inspectBrandAndHeader();
      assert.ok(narrow.logoRect.width >= 20 && narrow.logoRect.height >= 20, `${w}px: #brandLogo must keep non-zero size, got ${narrow.logoRect.width}x${narrow.logoRect.height}`);
      assert.ok(narrow.verRect.width > 0 && narrow.verRect.height > 0, `${w}px: #appVersion must keep non-zero size, got ${narrow.verRect.width}x${narrow.verRect.height}`);
      assert.equal(narrow.verText, EXPECTED_VERSION);
      assert.ok(narrow.headerScrollWidth <= narrow.innerWidth + 1, `${w}px: header should not overflow horizontally (${narrow.headerScrollWidth} > ${narrow.innerWidth})`);
      assert.ok(narrow.docScrollWidth <= narrow.innerWidth + 1, `${w}px: document should not overflow horizontally (${narrow.docScrollWidth} > ${narrow.innerWidth})`);
      assert.ok(narrow.logoRect.left >= narrow.headerRect.left - 1 && narrow.logoRect.right <= narrow.headerRect.right + 1, `${w}px: #brandLogo must stay inside header bounds`);
      assert.ok(narrow.verRect.left >= narrow.headerRect.left - 1 && narrow.verRect.right <= narrow.headerRect.right + 1, `${w}px: #appVersion must stay inside header bounds`);
      assert.equal(narrow.logoOverlapsTitle, false, `${w}px: #brandLogo must not overlap title`);
      assert.equal(narrow.logoOverlapsVer, false, `${w}px: #brandLogo must not overlap #appVersion`);
      assert.equal(narrow.titleOverlapsVer, false, `${w}px: title must not overlap #appVersion`);
      assert.ok(narrow.cvHeight > 200, `${w}px: viewport canvas height should remain usable (${narrow.cvHeight}px)`);
    }

    // Restore wide desktop viewport.
    await browser.setViewport(1280, 900);
  });

  test('6. #open/#load open bilingual <dialog id="fileModal"> without closedby/showPicker race, transparent overlay #mf/#jf (pure ext accept), deferred value clear, in-modal #fileModalMsg, drag-drop, and #restoreDemo', async () => {
    await browser.setViewport(1280, 900);
    await browser.navigate(url.pathToFileURL(INDEX_HTML).href);
    await browser.paint();

    // 1) Verify no closedby attribute, pure extension accept, and native <label for> wrapping #mf/#jf.
    const wiring = await browser.evaluate(`(() => {
      const modal = document.getElementById('fileModal');
      const mf = document.getElementById('mf');
      const jf = document.getElementById('jf');
      const mLabel = document.getElementById('pickModelLabel');
      const jLabel = document.getElementById('pickReviewLabel');
      const msg = document.getElementById('fileModalMsg');
      return {
        modalTag: modal?.tagName.toLowerCase(),
        modalInMain: document.querySelector('main')?.contains(modal),
        modalClosedBy: modal?.getAttribute('closedby'),
        mfHiddenAttr: mf.hasAttribute('hidden'),
        jfHiddenAttr: jf.hasAttribute('hidden'),
        mfAccept: mf.getAttribute('accept'),
        jfAccept: jf.getAttribute('accept'),
        mLabelFor: mLabel.getAttribute('for'),
        jLabelFor: jLabel.getAttribute('for'),
        mLabelControlIsMf: mLabel.control === mf,
        jLabelControlIsJf: jLabel.control === jf,
        mLabelContainsMf: mLabel.contains(mf),
        jLabelContainsJf: jLabel.contains(jf),
        msgHidden: msg?.hidden,
      };
    })()`);
    assert.equal(wiring.modalTag, 'dialog');
    assert.equal(wiring.modalInMain, true);
    assert.equal(wiring.modalClosedBy, null);
    assert.equal(wiring.mfHiddenAttr, false);
    assert.equal(wiring.jfHiddenAttr, false);
    assert.equal(wiring.mfAccept, '.stl,.obj,.3mf');
    assert.equal(wiring.jfAccept, '.json');
    assert.equal(wiring.mLabelFor, 'mf');
    assert.equal(wiring.jLabelFor, 'jf');
    assert.equal(wiring.mLabelControlIsMf, true);
    assert.equal(wiring.jLabelControlIsJf, true);
    assert.equal(wiring.mLabelContainsMf, true);
    assert.equal(wiring.jLabelContainsJf, true);
    assert.equal(wiring.msgHidden, true);

    // 2) Clicking #open opens #fileModal cleanly (no programmatic showPicker/click race) and #mf/#jf transparently cover their buttons for direct clicks.
    const openState = await browser.evaluate(`(() => {
      const mf = document.getElementById('mf');
      const jf = document.getElementById('jf');
      const mLabel = document.getElementById('pickModelLabel');
      const jLabel = document.getElementById('pickReviewLabel');
      let mfTriggered = 0;
      const origClick = mf.click.bind(mf);
      const origPicker = mf.showPicker ? mf.showPicker.bind(mf) : null;
      mf.click = () => { mfTriggered++; };
      if (origPicker) mf.showPicker = () => { mfTriggered++; };
      document.getElementById('open').click();
      mf.click = origClick;
      if (origPicker) mf.showPicker = origPicker;
      const mfStyle = getComputedStyle(mf);
      const jfStyle = getComputedStyle(jf);
      const mfRect = mf.getBoundingClientRect();
      const mLabelRect = mLabel.getBoundingClientRect();
      const jfRect = jf.getBoundingClientRect();
      const jLabelRect = jLabel.getBoundingClientRect();
      const hitMf = document.elementFromPoint(mLabelRect.left + mLabelRect.width / 2, mLabelRect.top + mLabelRect.height / 2) === mf;
      const hitJf = document.elementFromPoint(jLabelRect.left + jLabelRect.width / 2, jLabelRect.top + jLabelRect.height / 2) === jf;
      return {
        open: document.getElementById('fileModal').open,
        mfTriggered,
        modelPrimary: mLabel.classList.contains('primary'),
        reviewPrimary: jLabel.classList.contains('primary'),
        mfDisplay: mfStyle.display,
        mfOpacity: mfStyle.opacity,
        mfPosition: mfStyle.position,
        jfDisplay: jfStyle.display,
        jfOpacity: jfStyle.opacity,
        jfPosition: jfStyle.position,
        mfCoversBtn: Math.abs(mfRect.width - mLabelRect.width) <= 2 && Math.abs(mfRect.height - mLabelRect.height) <= 2 && mfRect.width > 40,
        jfCoversBtn: Math.abs(jfRect.width - jLabelRect.width) <= 2 && Math.abs(jfRect.height - jLabelRect.height) <= 2 && jfRect.width > 40,
        hitMf,
        hitJf,
      };
    })()`);
    assert.equal(openState.open, true);
    assert.equal(openState.mfTriggered, 0, 'Clicking #open should not trigger programmatic showPicker/click race');
    assert.equal(openState.modelPrimary, true);
    assert.equal(openState.reviewPrimary, false);
    assert.notEqual(openState.mfDisplay, 'none');
    assert.equal(openState.mfOpacity, '0');
    assert.equal(openState.mfPosition, 'absolute');
    assert.notEqual(openState.jfDisplay, 'none');
    assert.equal(openState.jfOpacity, '0');
    assert.equal(openState.jfPosition, 'absolute');
    assert.equal(openState.mfCoversBtn, true, '#mf should cover #pickModelLabel');
    assert.equal(openState.jfCoversBtn, true, '#jf should cover #pickReviewLabel');
    assert.equal(openState.hitMf, true, 'Direct click on #pickModelLabel center should hit #mf');
    assert.equal(openState.hitJf, true, 'Direct click on #pickReviewLabel center should hit #jf');

    // Escape closes #fileModal.
    await browser.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
    await browser.send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
    await browser.paint();
    assert.equal(await browser.evaluate(`document.getElementById('fileModal').open`), false);

    // 3) Clicking #load opens #fileModal with review primary and no programmatic picker race.
    const loadState = await browser.evaluate(`(() => {
      const jf = document.getElementById('jf');
      let jfTriggered = 0;
      const origClick = jf.click.bind(jf);
      const origPicker = jf.showPicker ? jf.showPicker.bind(jf) : null;
      jf.click = () => { jfTriggered++; };
      if (origPicker) jf.showPicker = () => { jfTriggered++; };
      document.getElementById('load').click();
      jf.click = origClick;
      if (origPicker) jf.showPicker = origPicker;
      return {
        open: document.getElementById('fileModal').open,
        jfTriggered,
        modelPrimary: document.getElementById('pickModelLabel').classList.contains('primary'),
        reviewPrimary: document.getElementById('pickReviewLabel').classList.contains('primary'),
      };
    })()`);
    assert.equal(loadState.open, true);
    assert.equal(loadState.jfTriggered, 0, 'Clicking #load should not trigger programmatic showPicker/click race');
    assert.equal(loadState.modelPrimary, false);
    assert.equal(loadState.reviewPrimary, true);

    // 4) Failed parse keeps #fileModal open, defers input.value='' until finally, and displays bilingual error in #fileModalMsg.
    const badInModal = await browser.evaluate(`(async () => {
      const jf = document.getElementById('jf');
      const dt = new DataTransfer();
      dt.items.add(new File(['{bad json'], 'broken.json', { type: 'application/json' }));
      jf.files = dt.files;
      jf.dispatchEvent(new Event('change', { bubbles: true }));
      const valueDuringAsync = jf.value;
      await new Promise(r => setTimeout(r, 80));
      const msg = document.getElementById('fileModalMsg');
      const zh = {
        modalOpen: document.getElementById('fileModal').open,
        valueDuringAsync,
        valueAfterFinally: jf.value,
        msgHidden: msg.hidden,
        msgError: msg.classList.contains('error'),
        msgRole: msg.getAttribute('role'),
        msgText: msg.textContent,
      };
      document.getElementById('language').click();
      const enText = msg.textContent;
      document.getElementById('language').click();
      return { ...zh, enText };
    })()`);
    assert.equal(badInModal.modalOpen, true, '#fileModal must stay open on parse failure');
    assert.notEqual(badInModal.valueDuringAsync, '', 'input.value must not be cleared synchronously before await completes');
    assert.equal(badInModal.valueAfterFinally, '', 'input.value must be cleared in finally after await completes');
    assert.equal(badInModal.msgHidden, false);
    assert.equal(badInModal.msgError, true);
    assert.equal(badInModal.msgRole, 'alert');
    assert.equal(badInModal.msgText, '读取失败：审阅 JSON 格式无效');
    assert.equal(badInModal.enText, 'Read failed: Invalid review JSON format');

    // 5) Interception (dirty review canceled by confirm) keeps #fileModal open and displays bilingual hint in #fileModalMsg.
    const cancelRes = await browser.evaluate(`(async () => {
      // Mark review dirty via undoable part move.
      document.getElementById('deltaX').value = 1;
      document.getElementById('applyMove').click();
      const origConfirm = window.confirm;
      window.confirm = () => false;
      const mf = document.getElementById('mf');
      const dt = new DataTransfer();
      dt.items.add(new File(['o Ignored\\nv 0 0 0\\nv 10 0 0\\nv 0 10 0\\nf 1 2 3\\n'], 'cancel.obj'));
      mf.files = dt.files;
      mf.dispatchEvent(new Event('change', { bubbles: true }));
      await new Promise(r => setTimeout(r, 80));
      window.confirm = origConfirm;
      const msg = document.getElementById('fileModalMsg');
      const zhText = msg.textContent;
      document.getElementById('language').click();
      const enText = msg.textContent;
      document.getElementById('language').click();
      // Undo the dirty move so subsequent drag-drop does not trigger confirm.
      document.getElementById('undo').click();
      return {
        modalOpen: document.getElementById('fileModal').open,
        msgHidden: msg.hidden,
        zhText,
        enText,
        valueAfterFinally: mf.value,
      };
    })()`);
    assert.equal(cancelRes.modalOpen, true, '#fileModal should stay open when replacement is canceled');
    assert.equal(cancelRes.msgHidden, false);
    assert.equal(cancelRes.zhText, '已取消替换');
    assert.equal(cancelRes.enText, 'Replacement canceled');
    assert.equal(cancelRes.valueAfterFinally, '');

    // 6) Drag-and-drop an OBJ onto #fileDrop loads it, clears #fileModalMsg, and closes #fileModal.
    const dropModalRes = await browser.evaluate(`(async () => {
      const origConfirm = window.confirm;
      window.confirm = () => true;
      const drop = document.getElementById('fileDrop');
      const file = new File(['o DropPart\\nv 0 0 0\\nv 10 0 0\\nv 0 10 0\\nf 1 2 3\\n'], 'dropped.obj', { type: 'model/obj' });
      const dt = new DataTransfer();
      dt.items.add(file);
      drop.dispatchEvent(new DragEvent('dragenter', { bubbles: true, cancelable: true, dataTransfer: dt }));
      const overActive = drop.classList.contains('dragover');
      drop.dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: dt }));
      await new Promise(r => setTimeout(r, 80));
      window.confirm = origConfirm;
      return {
        overActive,
        overCleared: !drop.classList.contains('dragover'),
        modalOpen: document.getElementById('fileModal').open,
        msgHidden: document.getElementById('fileModalMsg').hidden,
        hud: document.getElementById('hud').textContent,
        parts: Array.from(document.querySelectorAll('#parts .part span')).map(s => s.textContent),
      };
    })()`);
    assert.equal(dropModalRes.overActive, true);
    assert.equal(dropModalRes.overCleared, true);
    assert.equal(dropModalRes.modalOpen, false);
    assert.equal(dropModalRes.msgHidden, true);
    assert.ok(dropModalRes.hud.includes('dropped.obj'));
    assert.deepEqual(dropModalRes.parts, ['DropPart']);

    // 7) Drag-and-drop an ASCII STL directly onto #stage loads it and clears dragover hint.
    const dropStageRes = await browser.evaluate(`(async () => {
      const stage = document.getElementById('stage');
      const stl = 'solid StagePart\\nfacet normal 0 0 1\\nouter loop\\nvertex 0 0 0\\nvertex 20 0 0\\nvertex 0 20 0\\nendloop\\nendfacet\\nendsolid StagePart\\n';
      const file = new File([stl], 'stage-drop.stl', { type: 'model/stl' });
      const dt = new DataTransfer();
      dt.items.add(file);
      stage.dispatchEvent(new DragEvent('dragenter', { bubbles: true, cancelable: true, dataTransfer: dt }));
      const stageOver = stage.classList.contains('dragover');
      stage.dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: dt }));
      await new Promise(r => setTimeout(r, 80));
      return {
        stageOver,
        stageCleared: !stage.classList.contains('dragover'),
        hud: document.getElementById('hud').textContent,
        parts: Array.from(document.querySelectorAll('#parts .part span')).map(s => s.textContent),
      };
    })()`);
    assert.equal(dropStageRes.stageOver, true);
    assert.equal(dropStageRes.stageCleared, true);
    assert.ok(dropStageRes.hud.includes('stage-drop.stl'));
    assert.deepEqual(dropStageRes.parts, ['StagePart']);

    // 8) Reopen #fileModal and click #restoreDemo to restore ['Jade', 'Amber'].
    const restoreRes = await browser.evaluate(`(() => {
      document.getElementById('open').click();
      document.getElementById('restoreDemo').click();
      return {
        modalOpen: document.getElementById('fileModal').open,
        hud: document.getElementById('hud').textContent,
        status: document.getElementById('status').textContent,
        parts: Array.from(document.querySelectorAll('#parts .part span')).map(s => s.textContent),
      };
    })()`);
    assert.equal(restoreRes.modalOpen, false);
    assert.ok(restoreRes.hud.includes('FormNote Demo'));
    assert.equal(restoreRes.status, '已恢复示例模型');
    assert.deepEqual(restoreRes.parts, ['Jade', 'Amber']);
  });

  test('7. High-poly (>32,000 triangles) import auto-switches to Three.js WebGL, supports rotation & direct STL export, and restricts only #solidApply boolean to <=32,000', async () => {
    await browser.setViewport(1280, 900);
    await browser.navigate(url.pathToFileURL(INDEX_HTML).href);
    await browser.paint();

    // Start in Canvas mode.
    assert.equal(await browser.evaluate(`document.getElementById('canvasMode').getAttribute('aria-pressed')`), 'true');
    assert.equal(await browser.evaluate(`document.getElementById('threeMode').getAttribute('aria-pressed')`), 'false');

    // Import a 35,000-triangle binary STL directly via #mf (in-page buffer construction).
    const imported = await browser.evaluate(`(async () => {
      const tris = 35000;
      const buf = new ArrayBuffer(84 + 50 * tris);
      const dv = new DataView(buf);
      dv.setUint32(80, tris, true);
      for (let i = 0; i < tris; i++) {
        const base = 84 + i * 50;
        const x = (i % 200) * 0.5, y = Math.floor(i / 200) * 0.5;
        dv.setFloat32(base + 8, 1, true);
        dv.setFloat32(base + 12, x, true); dv.setFloat32(base + 16, y, true); dv.setFloat32(base + 20, 0, true);
        dv.setFloat32(base + 24, x + 0.4, true); dv.setFloat32(base + 28, y, true); dv.setFloat32(base + 32, 0, true);
        dv.setFloat32(base + 36, x, true); dv.setFloat32(base + 40, y + 0.4, true); dv.setFloat32(base + 44, 0, true);
      }
      const dt = new DataTransfer();
      dt.items.add(new File([buf], 'highpoly35k.stl', { type: 'model/stl' }));
      const mf = document.getElementById('mf');
      mf.files = dt.files;
      mf.dispatchEvent(new Event('change', { bubbles: true }));
      await new Promise(r => setTimeout(r, 150));
      const zhStatus = document.getElementById('status').textContent;
      document.getElementById('language').click();
      const enStatus = document.getElementById('status').textContent;
      document.getElementById('language').click();
      return {
        zhStatus,
        enStatus,
        isErr: document.getElementById('status').classList.contains('error'),
        threePressed: document.getElementById('threeMode').getAttribute('aria-pressed'),
        canvasPressed: document.getElementById('canvasMode').getAttribute('aria-pressed'),
        glHidden: document.getElementById('gl').hidden,
        hud: document.getElementById('hud').textContent,
        parts: Array.from(document.querySelectorAll('#parts .part span')).map(s => s.textContent),
      };
    })()`);
    await browser.paint();

    assert.equal(imported.isErr, false);
    assert.equal(imported.threePressed, 'true', '>32,000 triangles must auto-switch to Three.js');
    assert.equal(imported.canvasPressed, 'false');
    assert.equal(imported.glHidden, false);
    assert.equal(imported.zhStatus, '模型超过 32,000 个三角面，已自动切换至 Three.js · WebGL');
    assert.equal(imported.enStatus, 'Model exceeds 32,000 triangles — switched to Three.js · WebGL');
    assert.ok(imported.hud.includes('highpoly35k.stl'));
    assert.deepEqual(imported.parts, ['highpoly35k.stl']);

    // Enter Single-Part Editor, rotate via X ring handle, verify direct STL export works, and #solidApply rejects >32,000.
    await browser.evaluate(`document.getElementById('solidToggle').click()`);
    await browser.paint();

    const editorOps = await browser.evaluate(`(async () => {
      const axes = document.getElementById('axes');
      const ring = axes.querySelector('[data-kind="rotate"][data-axis="0"]');
      const rect = ring.getBoundingClientRect();
      const cx = rect.left + rect.width / 2, cy = rect.top + rect.height / 2;
      const sx = rect.right - 2, sy = cy;
      const ex = cx, ey = rect.top + 2;
      ring.dispatchEvent(new PointerEvent('pointerdown', { pointerId: 11, button: 0, clientX: sx, clientY: sy, bubbles: true }));
      axes.dispatchEvent(new PointerEvent('pointermove', { pointerId: 11, button: 0, clientX: ex, clientY: ey, bubbles: true }));
      const rotStatus = document.getElementById('status').textContent;
      axes.dispatchEvent(new PointerEvent('pointerup', { pointerId: 11, button: 0, clientX: ex, clientY: ey, bubbles: true }));

      // Intercept URL.createObjectURL to inspect the exported binary STL blob directly.
      let exportedBlob = null;
      const origCreate = URL.createObjectURL;
      URL.createObjectURL = blob => { exportedBlob = blob; return 'blob:test-highpoly'; };
      document.getElementById('solidSTL').click();
      URL.createObjectURL = origCreate;
      const stlStatus = document.getElementById('status').textContent;
      const stlIsErr = document.getElementById('status').classList.contains('error');
      const stlBuf = exportedBlob ? await exportedBlob.arrayBuffer() : null;
      const stlTriCount = stlBuf ? new DataView(stlBuf).getUint32(80, true) : 0;

      // Attempt boolean #solidApply -> must be rejected cleanly with bilingual error.
      document.getElementById('solidApply').click();
      await new Promise(r => setTimeout(r, 30));
      const boolZh = document.getElementById('status').textContent;
      const boolErr = document.getElementById('status').classList.contains('error');
      const boolRole = document.getElementById('status').getAttribute('role');
      document.getElementById('language').click();
      const boolEn = document.getElementById('status').textContent;
      document.getElementById('language').click();

      return {
        rotStatus,
        undoEnabled: !document.getElementById('solidUndo').disabled,
        stlStatus,
        stlIsErr,
        stlByteLength: stlBuf?.byteLength ?? 0,
        stlTriCount,
        boolZh,
        boolEn,
        boolErr,
        boolRole,
      };
    })()`);

    assert.match(editorOps.rotStatus, /旋转 X · /);
    assert.equal(editorOps.undoEnabled, true, 'High-poly rotation must record undoable edit');
    assert.equal(editorOps.stlIsErr, false, `High-poly STL export must succeed (got: ${editorOps.stlStatus})`);
    assert.equal(editorOps.stlByteLength, 84 + 35000 * 50, 'Exported binary STL byte length must match 35,000 triangles');
    assert.equal(editorOps.stlTriCount, 35000, 'Exported binary STL header triangle count must be 35,000');
    assert.equal(editorOps.boolErr, true);
    assert.equal(editorOps.boolRole, 'alert');
    assert.equal(editorOps.boolZh, '运算未应用：布尔运算仅支持不超过 32,000 个三角面的零件。');
    assert.equal(editorOps.boolEn, 'Operation not applied: Boolean operations are limited to parts with at most 32,000 triangles.');
  });
});
