// Headless Chromium dual-renderer integration test for Seam 3:
// Tool 3D wireframe preview topology, semantic colors, pixel-level alignment between Canvas 2D
// and Three.js WebGL, live interaction updates, invalid-input guards, and pick-path safety.
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const url = require('node:url');
const assert = require('node:assert/strict');

const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'formnote-preview-test-'));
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
const pageExceptions = [];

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
    if (m.method === 'Runtime.exceptionThrown') {
      pageExceptions.push(m.params?.exceptionDetails?.exception?.description || m.params?.exceptionDetails?.text || 'Runtime exception');
    }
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

(async () => {
  const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
  session = (await send('Target.attachToTarget', { targetId, flatten: true })).sessionId;
  await send('Page.enable');
  await send('Runtime.enable');

  const navigate = async targetUrl => {
    const loaded = new Promise(resolve => (onLoad = resolve));
    await send('Page.navigate', { url: targetUrl });
    await loaded;
  };

  // Instrument a temporary copy of index.html ONLY to record read-only drawToolWireframe telemetry
  // and expose render(true) pick verification while executing unmodified application logic.
  const rootIndex = path.join(__dirname, '..', 'index.html');
  const rootUrl = url.pathToFileURL(rootIndex).href;
  const src = fs.readFileSync(rootIndex, 'utf8');
  const drawToken = 'function drawToolWireframe(partId,op,shape,center,size){';
  const initToken = 'languageUI();new ResizeObserver';
  assert.ok(src.includes(drawToken), 'drawToolWireframe must exist in index.html');
  assert.ok(src.includes(initToken), 'init hook token must exist in index.html');

  const instrumented = src
    .replace('<header>', `<base href="${rootUrl}"><header>`)
    .replace(
      drawToken,
      `window.__wireLog=[];
function drawToolWireframe(partId,op,shape,center,size){
  const rec={partId,op,shape,center:center.slice(),size:size.slice(),usingGPU,moveTo:0,lineTo:0,closePath:0,stroke:0,arc:0,fill:0,strokeStyle:''};
  const origMove=ctx.moveTo,origLine=ctx.lineTo,origClose=ctx.closePath,origStroke=ctx.stroke,origArc=ctx.arc,origFill=ctx.fill;
  ctx.moveTo=function(...a){rec.moveTo++;return origMove.apply(this,a)};
  ctx.lineTo=function(...a){rec.lineTo++;return origLine.apply(this,a)};
  ctx.closePath=function(...a){rec.closePath++;return origClose.apply(this,a)};
  ctx.stroke=function(...a){rec.stroke++;rec.strokeStyle=this.strokeStyle;return origStroke.apply(this,a)};
  ctx.arc=function(...a){rec.arc++;return origArc.apply(this,a)};
  ctx.fill=function(...a){rec.fill++;return origFill.apply(this,a)};
  try{ return __drawToolWireframeInner(partId,op,shape,center,size); }
  finally{
    ctx.moveTo=origMove;ctx.lineTo=origLine;ctx.closePath=origClose;ctx.stroke=origStroke;ctx.arc=origArc;ctx.fill=origFill;
    window.__wireLog.push(rec);
  }
}
function __drawToolWireframeInner(partId,op,shape,center,size){`
    )
    .replace(
      initToken,
      `window.__previewProbe={
        clearLog(){window.__wireLog.length=0},
        lastLog(){return window.__wireLog.at(-1)||null},
        logCount(){return window.__wireLog.length},
        state(){return {usingGPU,review:!!review,w:cv.width,h:cv.height,glHidden:gl.hidden}},
        triggerPick(){render(true);return owner.some(v=>v>=0)},
        captureOverlayMask(){
          const d=ctx.getImageData(0,0,cv.width,cv.height).data;
          let minX=cv.width,minY=cv.height,maxX=-1,maxY=-1,count=0,cut=0,add=0;
          const pts=[];
          for(let y=0;y<cv.height;y++)for(let x=0;x<cv.width;x++){
            const i=(y*cv.width+x)*4,r=d[i],g=d[i+1],b=d[i+2],a=d[i+3];
            if(a>120){
              count++;
              if(x<minX)minX=x;if(x>maxX)maxX=x;if(y<minY)minY=y;if(y>maxY)maxY=y;
              if(Math.abs(r-255)+Math.abs(g-154)+Math.abs(b-121)<45)cut++;
              if(Math.abs(r-154)+Math.abs(g-255)+Math.abs(b-202)<45)add++;
              pts.push(y*cv.width+x);
            }
          }
          return {minX,minY,maxX,maxY,count,cut,add,pts};
        },
        captureCanvasRgba(){
          return Array.from(ctx.getImageData(0,0,cv.width,cv.height).data);
        },
        diffMask(a,b){
          const w=cv.width,h=cv.height;
          let minX=w,minY=h,maxX=-1,maxY=-1,count=0;
          const pts=[];
          for(let y=0;y<h;y++)for(let x=0;x<w;x++){
            const i=(y*w+x)*4;
            if(Math.abs(a[i]-b[i])+Math.abs(a[i+1]-b[i+1])+Math.abs(a[i+2]-b[i+2])+Math.abs(a[i+3]-b[i+3])>20){
              count++;
              if(x<minX)minX=x;if(x>maxX)maxX=x;if(y<minY)minY=y;if(y>maxY)maxY=y;
              pts.push(y*w+x);
            }
          }
          return {minX,minY,maxX,maxY,count,pts};
        }
      };${initToken}`
    );

  const tempHtml = path.join(profile, 'index-preview.html');
  fs.writeFileSync(tempHtml, instrumented);

  await navigate(url.pathToFileURL(tempHtml).href);
  await paint();

  // 1. In review mode (review === null), tool wireframe must NEVER be drawn.
  assert.equal(await evaluate('window.__previewProbe.logCount()'), 0, 'review mode must not draw tool wireframe');
  await click('threeMode');
  assert.equal(await evaluate('window.__previewProbe.logCount()'), 0, 'review mode in threeMode must not draw tool wireframe');
  await click('canvasMode');

  // 2. Enter single-part solid editor; verify exact topology & semantic colors in both renderers.
  await click('solidToggle');
  const setTool = async (op, shape, center, size) => {
    await evaluate(`
      window.__previewProbe.clearLog();
      solidOp.value = ${JSON.stringify(op)};
      solidOp.dispatchEvent(new Event('change'));
      solidShape.value = ${JSON.stringify(shape)};
      solidShape.dispatchEvent(new Event('change'));
      solidCenterX.value = ${center[0]};
      solidCenterY.value = ${center[1]};
      solidCenterZ.value = ${center[2]};
      solidCenter.dispatchEvent(new Event('input'));
      solidSizeX.value = ${size[0]};
      solidSizeY.value = ${size[1]};
      solidSizeZ.value = ${size[2]};
      solidSize.dispatchEvent(new Event('input'));
    `);
    await paint();
  };

  const initCenter = await evaluate('[+solidCenterX.value, +solidCenterY.value, +solidCenterZ.value]');

  for (const renderer of ['canvasMode', 'threeMode']) {
    await click(renderer);
    const st = await evaluate('window.__previewProbe.state()');
    assert.equal(st.usingGPU, renderer === 'threeMode');
    assert.equal(st.glHidden, renderer !== 'threeMode');

    // Box + Cut (#ff9a79): 12 edges + 1 center dot.
    await setTool('cut', 'box', initCenter, [18, 18, 18]);
    const boxCut = await evaluate('window.__previewProbe.lastLog()');
    assert.ok(boxCut, `${renderer}: expected box cut draw call`);
    assert.equal(boxCut.strokeStyle.toLowerCase(), '#ff9a79', `${renderer}: cut color must be #ff9a79`);
    assert.equal(boxCut.moveTo, 12, `${renderer}: box must have 12 edge moveTo calls`);
    assert.equal(boxCut.lineTo, 12, `${renderer}: box must have 12 edge lineTo calls`);
    assert.equal(boxCut.arc, 1, `${renderer}: box must draw center dot`);

    // Box + Add (#9affca).
    await setTool('add', 'box', initCenter, [18, 18, 18]);
    const boxAdd = await evaluate('window.__previewProbe.lastLog()');
    assert.equal(boxAdd.strokeStyle.toLowerCase(), '#9affca', `${renderer}: add color must be #9affca`);
    assert.equal(boxAdd.moveTo, 12);
    assert.equal(boxAdd.lineTo, 12);

    // Cylinder + Cut (#ff9a79): 2 closed 48-segment rings + 8 vertical generatrices (>= 4).
    await setTool('cut', 'cylinder', initCenter, [20, 20, 24]);
    const cylCut = await evaluate('window.__previewProbe.lastLog()');
    assert.equal(cylCut.strokeStyle.toLowerCase(), '#ff9a79');
    assert.equal(cylCut.closePath, 2, `${renderer}: cylinder must draw 2 closed endcap rings`);
    assert.ok(cylCut.moveTo >= 6, `${renderer}: cylinder must draw 2 rings + >=4 vertical generatrices, got moveTo=${cylCut.moveTo}`);
    assert.equal(cylCut.moveTo, 10, `${renderer}: expected 2 rings + 8 generatrices (48/6)`);
    assert.equal(cylCut.lineTo, 2 * 47 + 8, `${renderer}: expected 48-segment rings + 8 generatrices`);
    assert.equal(cylCut.arc, 1);

    // Cylinder + Add (#9affca).
    await setTool('add', 'cylinder', initCenter, [20, 20, 24]);
    const cylAdd = await evaluate('window.__previewProbe.lastLog()');
    assert.equal(cylAdd.strokeStyle.toLowerCase(), '#9affca');
    assert.equal(cylAdd.closePath, 2);

    // Invalid / non-positive size & NaN center must silently skip without throwing.
    await evaluate('window.__previewProbe.clearLog()');
    await setTool('cut', 'box', initCenter, [0, 18, 18]);
    assert.equal(await evaluate('window.__previewProbe.logCount()'), 0, `${renderer}: zero size must skip wireframe`);
    await setTool('cut', 'box', initCenter, [-5, 18, 18]);
    assert.equal(await evaluate('window.__previewProbe.logCount()'), 0, `${renderer}: negative size must skip wireframe`);
    await evaluate(`window.__previewProbe.clearLog(); solidCenterX.value=''; solidCenter.dispatchEvent(new Event('input'));`);
    await paint();
    assert.equal(await evaluate('window.__previewProbe.logCount()'), 0, `${renderer}: empty/NaN center must skip wireframe`);

    // Restore valid tool, test preview checkbox toggle & hidden part guard.
    await setTool('cut', 'box', initCenter, [18, 18, 18]);
    await evaluate('window.__previewProbe.clearLog(); solidPreview.checked=false; solidPreview.dispatchEvent(new Event("change"));');
    await paint();
    assert.equal(await evaluate('window.__previewProbe.logCount()'), 0, `${renderer}: unchecked solidPreview must skip wireframe`);
    await evaluate('solidPreview.checked=true; solidPreview.dispatchEvent(new Event("change"));');
    await paint();
    assert.ok((await evaluate('window.__previewProbe.logCount()')) >= 1);

    await evaluate('window.__previewProbe.clearLog(); solidParts.children[solidTarget.selectedIndex].firstChild.click();');
    await paint();
    assert.equal(await evaluate('window.__previewProbe.logCount()'), 0, `${renderer}: hidden part must skip wireframe`);
    await evaluate('solidParts.children[solidTarget.selectedIndex].firstChild.click();');
    await paint();
    assert.ok((await evaluate('window.__previewProbe.logCount()')) >= 1);

    // Verify render(true) surface pick path does not break overlay or throw.
    const pickedSurface = await evaluate('window.__previewProbe.triggerPick()');
    assert.equal(pickedSurface, true, `${renderer}: render(true) pick buffer must find visible surface`);
    await paint();
    if (renderer === 'threeMode') {
      const afterPickMask = await evaluate('window.__previewProbe.captureOverlayMask()');
      assert.ok(afterPickMask.cut > 20, 'threeMode: wireframe must remain intact after render(true) pick');
    }
    console.log(`PASS [${renderer}]: tool wireframe topology, semantic colors, invalid-input guards & pick-path safety verified`);
  }

  // 3. Pixel-level alignment check between Three.js WebGL overlay and Canvas 2D overlay.
  for (const [op, shape, size] of [
    ['cut', 'box', [20, 20, 20]],
    ['add', 'cylinder', [22, 22, 26]],
  ]) {
    await setTool(op, shape, initCenter, size);

    // Capture pure 2D overlay mask in Three.js mode.
    await click('threeMode');
    const threeMask = await evaluate('window.__previewProbe.captureOverlayMask()');
    assert.ok(threeMask.count > 40, `threeMode ${op}/${shape}: expected >40 overlay pixels, got ${threeMask.count}`);
    if (op === 'cut') assert.ok(threeMask.cut > 20);
    else assert.ok(threeMask.add > 20);

    // Capture Canvas 2D diff mask (preview on vs preview off) at the exact same camera & tool state.
    await click('canvasMode');
    await evaluate('window.__canvasOn = window.__previewProbe.captureCanvasRgba(); solidPreview.checked = false; solidPreview.dispatchEvent(new Event("change"));');
    await paint();
    const canvasMask = await evaluate(`(()=>{
      const off = window.__previewProbe.captureCanvasRgba();
      return window.__previewProbe.diffMask(window.__canvasOn, off);
    })()`);
    await evaluate('solidPreview.checked = true; solidPreview.dispatchEvent(new Event("change"));');
    await paint();

    // Bounding boxes of the projected wireframe must match within 1 pixel across both renderers.
    for (const key of ['minX', 'minY', 'maxX', 'maxY']) {
      assert.ok(
        Math.abs(canvasMask[key] - threeMask[key]) <= 1,
        `${op}/${shape}: renderer misalignment on ${key}: canvas=${canvasMask[key]} vs three=${threeMask[key]}`
      );
    }
    // Check pixel-set overlap between Three.js overlay pixels and Canvas 2D diff pixels.
    const canvasSet = new Set(canvasMask.pts);
    let overlap = 0;
    for (const p of threeMask.pts) if (canvasSet.has(p)) overlap++;
    const overlapRatio = overlap / threeMask.pts.length;
    assert.ok(
      overlapRatio >= 0.95,
      `${op}/${shape}: expected >=95% pixel alignment between Canvas 2D and Three.js overlays, got ${(overlapRatio * 100).toFixed(2)}%`
    );
    console.log(
      `PASS [pixel-align ${op}/${shape}]: bbox delta <= 1px, overlap=${(overlapRatio * 100).toFixed(2)}% (${overlap}/${threeMask.pts.length} px)`
    );
  }

  // 4. Verify live wireframe shift when part moves via solidMove.
  await click('threeMode');
  await setTool('cut', 'box', initCenter, [18, 18, 18]);
  const beforeMove = await evaluate('window.__previewProbe.captureOverlayMask()');
  await evaluate('solidOffsetX.value = 15; solidMove.click();');
  await paint();
  const afterMove = await evaluate('window.__previewProbe.captureOverlayMask()');
  assert.notEqual(beforeMove.minX, afterMove.minX, 'threeMode: moving part must shift wireframe projection in real time');

  assert.equal(pageExceptions.length, 0, `Unexpected page exceptions: ${pageExceptions.join('; ')}`);
  console.log('PASS: dual-renderer tool wireframe preview integration suite completed with 0 runtime errors');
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
