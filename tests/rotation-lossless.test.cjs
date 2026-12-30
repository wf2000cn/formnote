// Headless Chromium regression test for lossless rotation & boolean base-mesh refresh in index.html.
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const url = require('node:url');
const assert = require('node:assert/strict');

const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'formnote-rot-test-'));
const chrome = spawn(
  process.env.CHROME || 'google-chrome',
  [
    '--headless',
    '--no-sandbox',
    '--disable-dev-shm-usage',
    '--use-angle=swiftshader',
    '--enable-unsafe-swiftshader',
    '--remote-debugging-pipe',
    '--user-data-dir=' + profile,
    '--window-size=1280,900',
  ],
  { stdio: ['ignore', 'ignore', 'ignore', 'pipe', 'pipe'] }
);

let seq = 0, session, buffer = '', onLoad;
const pending = new Map();

function send(method, params = {}, sessionId = session) {
  return new Promise((resolve, reject) => {
    const id = ++seq;
    pending.set(id, { resolve, reject });
    chrome.stdio[3].write(JSON.stringify({ id, method, params, sessionId }) + '\0');
  });
}

chrome.stdio[4].setEncoding('utf8').on('data', chunk => {
  buffer += chunk;
  let end;
  while ((end = buffer.indexOf('\0')) >= 0) {
    const m = JSON.parse(buffer.slice(0, end));
    buffer = buffer.slice(end + 1);
    if (m.method === 'Page.loadEventFired') onLoad?.();
    if (m.id) {
      const p = pending.get(m.id);
      pending.delete(m.id);
      m.error ? p.reject(Error(m.error.message)) : p.resolve(m.result);
    }
  }
});

const evaluate = async expression => {
  const r = await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
  return r.result.value;
};

const paint = () => evaluate('new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(true))))');
const click = async id => { await evaluate(`document.getElementById('${id}').click()`); await paint(); };

// Strict closed-manifold & positive-volume check (catches any 1-ULP shared-edge crack).
function assertClosedManifold(verts, label) {
  assert.ok(verts.length > 0 && verts.length % 9 === 0, `${label}: invalid triangle array length`);
  const directed = new Map();
  let vol = 0;
  const ox = verts[0], oy = verts[1], oz = verts[2];
  const vKey = (x, y, z) => `${Math.fround(x)},${Math.fround(y)},${Math.fround(z)}`;
  for (let i = 0; i < verts.length; i += 9) {
    const ax = verts[i], ay = verts[i + 1], az = verts[i + 2];
    const bx = verts[i + 3], by = verts[i + 4], bz = verts[i + 5];
    const cx = verts[i + 6], cy = verts[i + 7], cz = verts[i + 8];
    const ux = bx - ax, uy = by - ay, uz = bz - az;
    const vx = cx - ax, vy = cy - ay, vz = cz - az;
    const nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx;
    const area2 = Math.hypot(nx, ny, nz);
    assert.ok(area2 > 0, `${label}: degenerate triangle at ${i / 9}`);
    const p0x = ax - ox, p0y = ay - oy, p0z = az - oz;
    const p1x = bx - ox, p1y = by - oy, p1z = bz - oz;
    const p2x = cx - ox, p2y = cy - oy, p2z = cz - oz;
    vol += (p0x * (p1y * p2z - p1z * p2y) + p0y * (p1z * p2x - p1x * p2z) + p0z * (p1x * p2y - p1y * p2x)) / 6;
    const ka = vKey(ax, ay, az), kb = vKey(bx, by, bz), kc = vKey(cx, cy, cz);
    for (const [s, t] of [[ka, kb], [kb, kc], [kc, ka]]) {
      const e = s + '>' + t;
      directed.set(e, (directed.get(e) || 0) + 1);
    }
  }
  assert.ok(vol > 0, `${label}: expected positive volume, got ${vol}`);
  for (const [edge, count] of directed.entries()) {
    assert.equal(count, 1, `${label}: duplicate directed edge ${edge}`);
    const [s, t] = edge.split('>');
    assert.equal(directed.get(t + '>' + s), 1, `${label}: open or cracked shared edge ${edge}`);
  }
  return vol;
}

async function dragRing(k, frac = 0.25) {
  const selector = `[data-kind="rotate"][data-axis="${k}"]`;
  const points = await evaluate(`(()=>{
    for(const h of document.querySelectorAll('#axes ${selector} path[pointer-events="stroke"]')){
      const l=h.getTotalLength(), pt=f=>h.getPointAtLength(l*f).matrixTransform(h.getScreenCTM());
      for(let f=.12; f<.72; f+=.02){
        const p=pt(f), q=pt(f+${frac});
        if(document.elementFromPoint(p.x,p.y)?.closest('${selector}')) return [p.x,p.y,q.x,q.y];
      }
    }
    return null;
  })()`);
  assert.ok(points, 'pickable ring ' + selector);
  const [x, y, X, Y] = points;
  for (const [type, f] of [['mousePressed', 0], ['mouseMoved', 0.5], ['mouseMoved', 1], ['mouseReleased', 1]]) {
    await send('Input.dispatchMouseEvent', {
      type,
      x: x + (X - x) * f,
      y: y + (Y - y) * f,
      button: 'left',
      buttons: type === 'mouseReleased' ? 0 : 1,
      clickCount: 1,
    });
  }
  await paint();
}

async function waitSolidDone() {
  await evaluate(`new Promise(r=>{function check(){if(!solidFields.disabled)r(true);else requestAnimationFrame(check)}check()})`);
  await paint();
}

(async () => {
  const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
  session = (await send('Target.attachToTarget', { targetId, flatten: true })).sessionId;
  await send('Page.enable');

  const navigate = async targetUrl => {
    const loaded = new Promise(resolve => (onLoad = resolve));
    await send('Page.navigate', { url: targetUrl });
    await loaded;
  };

  // Instrument a temporary copy of index.html ONLY to expose read-only inspection of target's internal rotation state
  // (baseMesh, rot, rotPivot) while exercising the exact unmodified index.html logic.
  const rootIndex = path.join(__dirname, '..', 'index.html');
  const rootUrl = url.pathToFileURL(rootIndex).href;
  const src = fs.readFileSync(rootIndex, 'utf8');
  const instrumented = src
    .replace('<header>', `<base href="${rootUrl}"><header>`)
    .replace(
      'function editPanel(){',
      'window.__inspectPart=()=>({sameAsOriginal:target.baseMesh===target.original.a,baseIsA:target.baseMesh===target.a,rot:target.rot.slice(),rotPivot:target.rotPivot.slice(),historyLen:target.history.length,redoLen:target.redo.length});function editPanel(){'
    );
  const tempHtml = path.join(profile, 'index-rot.html');
  fs.writeFileSync(tempHtml, instrumented);

  await navigate(url.pathToFileURL(tempHtml).href);
  await paint();

  // Capture exported STL vertices & binary header/normal integrity without triggering downloads.
  await evaluate(`{
    URL.createObjectURL = blob => {
      if (blob.type !== 'model/stl') throw Error('Expected model/stl MIME type, got ' + blob.type);
      window.exported = blob.arrayBuffer().then(bytes => {
        const d = new DataView(bytes), tris = d.getUint32(80, true), v = [];
        if (bytes.byteLength !== 84 + 50 * tris) throw Error('STL byteLength mismatch: ' + bytes.byteLength + ' vs ' + (84 + 50 * tris));
        for (let t = 0; t < tris; t++) {
          for (let n = 0; n < 3; n++) {
            if (!Number.isFinite(d.getFloat32(84 + 50 * t + n * 4, true))) throw Error('Non-finite STL normal at tri ' + t);
          }
          for (let k = 0; k < 9; k++) v.push(d.getFloat32(96 + 50 * t + k * 4, true));
        }
        return v;
      });
      return 'blob:test';
    };
    HTMLAnchorElement.prototype.click = () => {};
  }`);
  const verts = async () => { await click('solidSTL'); return evaluate('exported'); };

  for (const renderer of ['canvasMode', 'threeMode']) {
    await click(renderer);
    assert.equal(await evaluate(`document.getElementById('${renderer}').getAttribute('aria-pressed')`), 'true');

    await click('solidToggle');
    const baseVerts = await verts();
    const baseVol = assertClosedManifold(baseVerts, `${renderer}: initial base mesh`);
    const initState = await evaluate('window.__inspectPart()');
    assert.deepEqual(initState.rot, [1, 0, 0, 0, 1, 0, 0, 0, 1], `${renderer}: initial rot must be identity`);

    // 1. Perform 24 consecutive multi-axis ring rotations (X, Y, Z cycling).
    for (let step = 0; step < 24; step++) {
      await dragRing(step % 3, 0.22);
    }
    const after24Verts = await verts();
    const after24Vol = assertClosedManifold(after24Verts, `${renderer}: after 24 consecutive rotations`);
    assert.ok(Math.abs(after24Vol - baseVol) / baseVol < 1e-5, `${renderer}: volume drift after 24 rotations: ${after24Vol} vs ${baseVol}`);

    // Verify baseMesh remained identical to original and rot is strictly orthogonal with det = +1.
    const rotState24 = await evaluate(`(()=>{
      const s = window.__inspectPart();
      const m = s.rot;
      let maxOrthoErr = 0;
      for (let r = 0; r < 3; r++) for (let c = 0; c < 3; c++) {
        const dot = m[r*3]*m[c*3] + m[r*3+1]*m[c*3+1] + m[r*3+2]*m[c*3+2];
        maxOrthoErr = Math.max(maxOrthoErr, Math.abs(dot - (r === c ? 1 : 0)));
      }
      const det = m[0]*(m[4]*m[8]-m[5]*m[7]) - m[1]*(m[3]*m[8]-m[5]*m[6]) + m[2]*(m[3]*m[7]-m[4]*m[6]);
      return {
        sameBase: s.sameAsOriginal,
        maxOrthoErr,
        det,
        pivot: s.rotPivot,
        historyLen: s.historyLen
      };
    })()`);
    assert.equal(rotState24.sameBase, true, `${renderer}: baseMesh must remain the undegraded original mesh across rotations`);
    assert.ok(rotState24.maxOrthoErr < 1e-14, `${renderer}: rot matrix orthogonality error too large: ${rotState24.maxOrthoErr}`);
    assert.ok(Math.abs(rotState24.det - 1) < 1e-14, `${renderer}: rot matrix det must be +1, got ${rotState24.det}`);
    assert.equal(rotState24.historyLen, 24);
    console.log(`PASS [${renderer}]: 24 consecutive X/Y/Z rotations — closed manifold, orthoErr=${rotState24.maxOrthoErr.toExponential(2)}, det=${rotState24.det.toFixed(15)}`);

    // 2. Apply boolean cut on the 24x-rotated mesh; verify baseMesh refreshes and rot resets to identity.
    await evaluate(`
      solidOp.value = 'cut';
      solidShape.value = 'cylinder';
      solidCenterX.value = ${rotState24.pivot[0]};
      solidCenterY.value = ${rotState24.pivot[1]};
      solidCenterZ.value = ${rotState24.pivot[2]};
      solidSizeX.value = 12;
      solidSizeY.value = 12;
      solidSizeZ.value = 80;
      solidApply.click();
    `);
    await waitSolidDone();
    const cutVerts = await verts();
    const cutVol = assertClosedManifold(cutVerts, `${renderer}: after boolean cut on 24x-rotated mesh`);
    assert.ok(cutVol < baseVol * 0.99, `${renderer}: expected cut volume < baseVol, got ${cutVol} vs ${baseVol}`);

    const postCutState = await evaluate(`(()=>{
      const s = window.__inspectPart();
      return {
        baseRefreshed: s.baseIsA && !s.sameAsOriginal,
        rot: s.rot,
        pivot: s.rotPivot
      };
    })()`);
    assert.equal(postCutState.baseRefreshed, true, `${renderer}: baseMesh must refresh to boolean result`);
    assert.deepEqual(postCutState.rot, [1, 0, 0, 0, 1, 0, 0, 0, 1], `${renderer}: rot must reset to identity after boolean`);
    console.log(`PASS [${renderer}]: boolean cut on 24x-rotated mesh refreshed baseMesh and reset rot to identity`);

    // 3. Perform 12 more rotations on the post-boolean mesh, then a second boolean (add box).
    for (let step = 0; step < 12; step++) {
      await dragRing((step + 1) % 3, 0.2);
    }
    const postCutRotVerts = await verts();
    const postCutRotVol = assertClosedManifold(postCutRotVerts, `${renderer}: after 12 rotations post-boolean`);
    assert.ok(Math.abs(postCutRotVol - cutVol) / cutVol < 1e-4, `${renderer}: volume drift post-boolean: ${postCutRotVol} vs ${cutVol}`);

    await evaluate(`
      solidOp.value = 'add';
      solidShape.value = 'box';
      solidCenterX.value = ${postCutState.pivot[0] + 10};
      solidCenterY.value = ${postCutState.pivot[1]};
      solidCenterZ.value = ${postCutState.pivot[2]};
      solidSizeX.value = 15;
      solidSizeY.value = 15;
      solidSizeZ.value = 15;
      solidApply.click();
    `);
    await waitSolidDone();
    const addVerts = await verts();
    const addVol = assertClosedManifold(addVerts, `${renderer}: after 2nd boolean (add) on post-boolean rotated mesh`);
    assert.ok(addVol > cutVol, `${renderer}: expected add volume > cutVol, got ${addVol} vs ${cutVol}`);
    console.log(`PASS [${renderer}]: 12 post-boolean rotations + 2nd boolean add remained closed manifold`);

    // 4. Verify Undo / Redo across boolean boundary restores pre-boolean baseMesh & rot cleanly!
    await click('solidUndo'); // back to postCutRotVerts
    assert.deepEqual(await verts(), postCutRotVerts);
    for (let i = 0; i < 12; i++) await click('solidUndo'); // back to cutVerts
    assert.deepEqual(await verts(), cutVerts);
    await click('solidUndo'); // back to after24Verts (pre-boolean!)
    assert.deepEqual(await verts(), after24Verts);
    const restoredPreBool = await evaluate(`(()=>{
      const s = window.__inspectPart();
      return { sameBase: s.sameAsOriginal, isIdent: s.rot.every((v,i)=>v===[1,0,0,0,1,0,0,0,1][i]) };
    })()`);
    assert.equal(restoredPreBool.sameBase, true, `${renderer}: undo across boolean must restore original baseMesh`);
    assert.equal(restoredPreBool.isIdent, false, `${renderer}: undo across boolean must restore non-identity rot`);

    // Redo forward to cutVerts and verify baseMesh/rot state restored.
    await click('solidRedo');
    assert.deepEqual(await verts(), cutVerts);
    const redoneBool = await evaluate(`(()=>{
      const s = window.__inspectPart();
      return { baseIsA: s.baseIsA, rot: s.rot };
    })()`);
    assert.equal(redoneBool.baseIsA, true);
    assert.deepEqual(redoneBool.rot, [1, 0, 0, 0, 1, 0, 0, 0, 1]);

    // 5. Reset part and verify original baseMesh, identity rot, bit-exact geometry, and undo of reset.
    await click('solidReset');
    assert.deepEqual(await verts(), baseVerts);
    const resetState = await evaluate(`(()=>{
      const s = window.__inspectPart();
      return { sameBase: s.sameAsOriginal, rot: s.rot };
    })()`);
    assert.equal(resetState.sameBase, true);
    assert.deepEqual(resetState.rot, [1, 0, 0, 0, 1, 0, 0, 0, 1]);

    await click('solidUndo');
    assert.deepEqual(await verts(), cutVerts);
    // Reset back to clean unmodified state and exit editor for next renderer.
    await click('solidReset');
    assert.deepEqual(await verts(), baseVerts);
    await click('solidToggle');
    console.log(`PASS [${renderer}]: undo/redo across boolean & reset boundaries preserved exact baseMesh and orthogonal rot state`);
  }
})()
  .catch(e => {
    console.error(e);
    process.exitCode = 1;
  })
  .finally(() => send('Browser.close', {}, null).catch(() => chrome.kill()));

chrome.on('exit', () => {
  fs.rm(profile, { recursive: true, force: true, maxRetries: 5 }, err => {
    if (err) console.warn('Temporary browser profile retained:', profile);
  });
});
