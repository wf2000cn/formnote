// Run with node; CHROME may point to a local Chromium binary.
const {spawn}=require('node:child_process'),fs=require('node:fs'),os=require('node:os'),path=require('node:path'),assert=require('node:assert/strict');
const profile=fs.mkdtempSync(path.join(os.tmpdir(),'formnote-test-'));
const chrome=spawn(process.env.CHROME||'google-chrome',['--headless','--no-sandbox','--disable-dev-shm-usage','--use-angle=swiftshader','--enable-unsafe-swiftshader','--remote-debugging-pipe','--user-data-dir='+profile,'--window-size=1280,900'],{stdio:['ignore','ignore','ignore','pipe','pipe']});
let seq=0,session,buffer='',onLoad;const pending=new Map();
function send(method,params={},sessionId=session){return new Promise((resolve,reject)=>{const id=++seq;pending.set(id,{resolve,reject});chrome.stdio[3].write(JSON.stringify({id,method,params,sessionId})+'\0')})}
chrome.stdio[4].setEncoding('utf8').on('data',chunk=>{buffer+=chunk;let end;while((end=buffer.indexOf('\0'))>=0){const m=JSON.parse(buffer.slice(0,end));buffer=buffer.slice(end+1);if(m.method==='Page.loadEventFired')onLoad?.();if(m.id){const p=pending.get(m.id);pending.delete(m.id);m.error?p.reject(Error(m.error.message)):p.resolve(m.result)}}});
const evaluate=async expression=>{const r=await send('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true});if(r.exceptionDetails)throw Error(r.exceptionDetails.exception?.description||r.exceptionDetails.text);return r.result.value};
const paint=()=>evaluate('new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(true))))');
const waitSolidDone=async()=>{await evaluate('new Promise(r=>{function check(){if(!solidFields.disabled)r(true);else requestAnimationFrame(check)}check()})');await paint()};
function assertClosedManifold(verts,label){
 assert.ok(verts.length>0&&verts.length%9===0,`${label}: invalid triangle array length`);
 const directed=new Map();let vol=0;const ox=verts[0],oy=verts[1],oz=verts[2];
 const vKey=(x,y,z)=>`${Math.fround(x)},${Math.fround(y)},${Math.fround(z)}`;
 for(let i=0;i<verts.length;i+=9){
  const ax=verts[i],ay=verts[i+1],az=verts[i+2],bx=verts[i+3],by=verts[i+4],bz=verts[i+5],cx=verts[i+6],cy=verts[i+7],cz=verts[i+8];
  assert.ok([ax,ay,az,bx,by,bz,cx,cy,cz].every(Number.isFinite),`${label}: non-finite vertex at ${i/9}`);
  const ux=bx-ax,uy=by-ay,uz=bz-az,vx=cx-ax,vy=cy-ay,vz=cz-az;
  const nx=uy*vz-uz*vy,ny=uz*vx-ux*vz,nz=ux*vy-uy*vx;
  assert.ok(Math.hypot(nx,ny,nz)>0,`${label}: degenerate triangle at ${i/9}`);
  const p0x=ax-ox,p0y=ay-oy,p0z=az-oz,p1x=bx-ox,p1y=by-oy,p1z=bz-oz,p2x=cx-ox,p2y=cy-oy,p2z=cz-oz;
  vol+=(p0x*(p1y*p2z-p1z*p2y)+p0y*(p1z*p2x-p1x*p2z)+p0z*(p1x*p2y-p1y*p2x))/6;
  const ka=vKey(ax,ay,az),kb=vKey(bx,by,bz),kc=vKey(cx,cy,cz);
  for(const [s,t] of [[ka,kb],[kb,kc],[kc,ka]]){const e=s+'>'+t;directed.set(e,(directed.get(e)||0)+1)}
 }
 assert.ok(vol>0,`${label}: expected positive volume, got ${vol}`);
 for(const [edge,count] of directed.entries()){
  assert.equal(count,1,`${label}: duplicate directed edge ${edge}`);
  const [s,t]=edge.split('>');assert.equal(directed.get(t+'>'+s),1,`${label}: open or cracked shared edge ${edge}`);
 }
 return vol;
}
async function probeWireframeColors(){
 return evaluate(`(()=>{
  const d=cv.getContext('2d').getImageData(0,0,cv.width,cv.height).data;
  let cut=0,add=0,opaque=0,transparent=0,hash=2166136261>>>0;
  for(let i=0;i<d.length;i+=4){
   const r=d[i],g=d[i+1],b=d[i+2],a=d[i+3];
   if(a===0)transparent++;else opaque++;
   if(a>120){
    if(Math.abs(r-255)+Math.abs(g-154)+Math.abs(b-121)<45)cut++;
    if(Math.abs(r-154)+Math.abs(g-255)+Math.abs(b-202)<45)add++;
   }
   if((i&15)===0){hash^=(r^(g<<1)^(b<<2)^(a<<3));hash=Math.imul(hash,16777619)>>>0;}
  }
  return {cut,add,opaque,transparent,hash,glHidden:gl.hidden};
 })()`);
}
async function testToolPreview(renderer){
 assert.equal(await evaluate('solidPreview.checked'),true,`${renderer}: solidPreview should be checked by default`);
 const saved=await evaluate(`({op:solidOp.value,shape:solidShape.value,cx:solidCenterX.value,cy:solidCenterY.value,cz:solidCenterZ.value,sx:solidSizeX.value,sy:solidSizeY.value,sz:solidSizeZ.value})`);
 const setTool=async(op,shape,center,size)=>{
  await evaluate(`solidOp.value=${JSON.stringify(op)};solidOp.dispatchEvent(new Event('change'));solidShape.value=${JSON.stringify(shape)};solidShape.dispatchEvent(new Event('change'));solidCenterX.value=${center[0]};solidCenterY.value=${center[1]};solidCenterZ.value=${center[2]};solidCenter.dispatchEvent(new Event('input'));solidSizeX.value=${size[0]};solidSizeY.value=${size[1]};solidSizeZ.value=${size[2]};solidSize.dispatchEvent(new Event('input'));`);
  await paint();
 };
 const center=[+saved.cx,+saved.cy,+saved.cz];
 await evaluate('solidPreview.checked=false;solidPreview.dispatchEvent(new Event("change"))');await paint();
 const off=await probeWireframeColors();
 if(renderer==='threeMode'){assert.equal(off.glHidden,false,'threeMode: #gl must be visible');assert.equal(off.opaque,0,'threeMode: #cv must be blank when preview is off')}
 await evaluate('solidPreview.checked=true;solidPreview.dispatchEvent(new Event("change"))');await paint();
 await setTool('cut','box',center,[18,18,18]);
 const cutBox=await probeWireframeColors();
 assert.ok(cutBox.cut>20,`${renderer}: expected cut box wireframe pixels (#ff9a79), got ${cutBox.cut}`);
 assert.notEqual(cutBox.hash,off.hash,`${renderer}: cut box wireframe must alter #cv pixels`);
 if(renderer==='threeMode')assert.ok(cutBox.transparent>cutBox.opaque,'threeMode: #cv overlay must keep transparent background');
 await setTool('add','box',center,[18,18,18]);
 const addBox=await probeWireframeColors();
 assert.ok(addBox.add>20,`${renderer}: expected add box wireframe pixels (#9affca), got ${addBox.add}`);
 assert.equal(addBox.cut,0,`${renderer}: cut color should disappear when switched to add`);
 await setTool('add','cylinder',center,[18,18,22]);
 const addCyl=await probeWireframeColors();
 assert.ok(addCyl.add>20,`${renderer}: expected add cylinder wireframe pixels (#9affca), got ${addCyl.add}`);
 assert.notEqual(addCyl.hash,addBox.hash,`${renderer}: cylinder wireframe must differ from box wireframe`);
 await setTool('cut','cylinder',center,[18,18,22]);
 const cutCyl=await probeWireframeColors();
 assert.ok(cutCyl.cut>20,`${renderer}: expected cut cylinder wireframe pixels (#ff9a79), got ${cutCyl.cut}`);
 await setTool('cut','cylinder',[center[0]+6,center[1]-4,center[2]],[24,14,28]);
 const movedCyl=await probeWireframeColors();
 assert.notEqual(movedCyl.hash,cutCyl.hash,`${renderer}: center/size edits must update wireframe in real time`);
 // Non-positive size must silently skip wireframe without throwing.
 await setTool('cut','cylinder',center,[0,18,22]);
 const invalidSize=await probeWireframeColors();
 assert.equal(invalidSize.cut,0,`${renderer}: non-positive size must skip wireframe`);
 assert.equal(invalidSize.hash,off.hash,`${renderer}: non-positive size must match preview-off frame`);
 await setTool('cut','box',center,[18,18,18]);
 // Hiding active part must hide tool wireframe.
 await evaluate('solidParts.children[solidTarget.selectedIndex].firstChild.click()');await paint();
 const hiddenPart=await probeWireframeColors();
 assert.equal(hiddenPart.cut,0,`${renderer}: hidden part must not draw tool wireframe`);
 await evaluate('solidParts.children[solidTarget.selectedIndex].firstChild.click()');await paint();
 const shownAgain=await probeWireframeColors();
 assert.ok(shownAgain.cut>20,`${renderer}: re-showing part must restore tool wireframe`);
 // Restore initial tool inputs.
 await setTool(saved.op,saved.shape,[+saved.cx,+saved.cy,+saved.cz],[+saved.sx,+saved.sy,+saved.sz]);
 console.log(renderer+': tool wireframe preview (box/cylinder, cut/add colors, live update, invalid size skip, visibility & toggle) passed');
}
async function click(id){await evaluate(`document.getElementById('${id}').click()`);await paint()}
async function handleDrag(k,rotate,cross=false){const selector=`[data-kind="${rotate?'rotate':'move'}"][data-axis="${k}"]`;
 const points=await evaluate(`(()=>{for(const h of document.querySelectorAll('#axes ${selector} path[pointer-events="stroke"]')){const l=h.getTotalLength(),point=f=>h.getPointAtLength(l*f).matrixTransform(h.getScreenCTM());for(let f=.15;f<.82;f+=.01){const p=point(f),q=point(f+.17);if(document.elementFromPoint(p.x,p.y)?.closest('${selector}')&&(!${cross}||document.elementsFromPoint(p.x,p.y).some(e=>e.closest('[data-kind="rotate"]'))))return [p.x,p.y,q.x,q.y]}}})()`);assert.ok(points,'pickable '+selector+(cross?' at crossing':''));
 const [x,y,X,Y]=points;await send('Input.dispatchMouseEvent',{type:'mouseMoved',x,y});await paint();assert.equal(await evaluate(`getComputedStyle(document.querySelector('#axes ${selector}:hover .ink')).stroke`),'rgb(255, 255, 255)');for(const [type,f] of [['mousePressed',0],['mouseMoved',.5],['mouseMoved',1],['mouseReleased',1]])await send('Input.dispatchMouseEvent',{type,x:x+(X-x)*f,y:y+(Y-y)*f,button:'left',buttons:type==='mouseReleased'?0:1,clickCount:1});await paint();}
async function testHistory(verts){
 const status=()=>evaluate('[+solidOffsetX.value,solidUndo.disabled,solidRedo.disabled]');
 const move=n=>evaluate(`solidOffsetX.value=${n};solidMove.click()`);
 const select=i=>evaluate(`solidTarget.selectedIndex=${i};solidTarget.dispatchEvent(new Event('change'))`);
 const active=await evaluate('solidTarget.selectedIndex'),base=await verts();
 assert.deepEqual(await status(),[0,true,true]);
 await evaluate('for(let n=1;n<=51;n++){solidOffsetX.value=n;solidMove.click()}');
 const last=await verts();
 for(let n=50;n>=1;n--){await evaluate('solidUndo.click()');assert.deepEqual(await status(),[n,n===1,false])}
 await evaluate('solidUndo.click()');assert.deepEqual(await status(),[1,true,false]);
 for(let n=2;n<=51;n++){await evaluate('solidRedo.click()');assert.deepEqual(await status(),[n,false,n===51])}
 assert.deepEqual(await verts(),last);
 await click('solidUndo');await move(50);await move("''");await click('solidSolo');await click('language');
 assert.equal(await evaluate('solidRedo.textContent'),'重做零件编辑');await click('language');assert.equal(await evaluate('solidRedo.textContent'),'Redo part edit');
 await select(1-active);assert.deepEqual(await status(),[0,true,true]);await move(7);await select(active);assert.deepEqual(await status(),[50,false,false]);
 await move(3);assert.deepEqual(await status(),[3,false,true]);const moved=await verts();
 await evaluate('solidApply.click()');await evaluate('new Promise(r=>{function check(){if(!solidFields.disabled)r(true);else requestAnimationFrame(check)}check()})');
 const cut=await verts();assert.notDeepEqual(cut,moved);await click('solidReset');assert.deepEqual(await verts(),base);
 for(const [button,expected] of [['solidUndo',cut],['solidUndo',moved],['solidRedo',cut],['solidRedo',base]]){await click(button);assert.deepEqual(await verts(),expected)}
 console.log('51 edits: exact 50-step undo/redo bounds, no-op and invalid input, independent branches, bilingual buttons, boolean and reset STL restoration passed');
}
async function testPartsScroll(navigate){
 const file=path.join(__dirname,'index.html'),url=require('node:url').pathToFileURL(file).href;
 const fixture=fs.readFileSync(file,'utf8').replace('<header>',`<base href="${url}"><header>`).replace("setup(DEFAULT,'FormNote Demo')",`setup(Array.from({length:96},(_,i)=>({...DEFAULT[0],id:'part-'+i,name:i===1?'X'.repeat(240):'Part '+(i+1)})),'Scroll test')`).replace('function buildVisibilityList(){','window.rebuildParts=buildVisibilityList;function buildVisibilityList(){');
 const temp=path.join(profile,'parts.html');fs.writeFileSync(temp,fixture);
 for(const [width,height] of [[1280,900],[375,667]]){
  await send('Emulation.setDeviceMetricsOverride',{width,height,deviceScaleFactor:1,mobile:false});await navigate('Page.navigate',{url:require('node:url').pathToFileURL(temp).href});await paint();await click('solidToggle');if(!await evaluate('solidParts.offsetHeight'))await click('railToggle');
  const [x,y,outer]=await evaluate(`{solidParts.focus();solidParts.scrollIntoView({block:'center'});const r=solidParts.getBoundingClientRect();[r.x+20,r.y+r.height/2,toolPanel.scrollTop]}`);
  assert.ok(await evaluate('solidParts.children.length===96 && solidParts.scrollWidth===solidParts.clientWidth && toolPanel.scrollWidth===toolPanel.clientWidth && solidParts.clientHeight<=innerHeight*.24+1'));
  await send('Input.dispatchMouseEvent',{type:'mouseWheel',x,y,deltaX:0,deltaY:180});await paint();assert.ok(await evaluate('solidParts.scrollTop>0'));
  if(width===375){
   await send('Emulation.setTouchEmulationEnabled',{enabled:true});const before=await evaluate('solidParts.scrollTop');
   for(const [type,dy] of [['touchStart',40],['touchMove',10],['touchMove',-30],['touchEnd',0]])await send('Input.dispatchTouchEvent',{type,touchPoints:type==='touchEnd'?[]:[{x,y:y+dy}]});
   await paint();assert.ok(await evaluate('solidParts.scrollTop')>before);await evaluate('solidParts.focus({preventScroll:true})');
  }
  await send('Input.dispatchKeyEvent',{type:'keyDown',key:'End',code:'End',windowsVirtualKeyCode:35});await send('Input.dispatchKeyEvent',{type:'keyUp',key:'End',code:'End',windowsVirtualKeyCode:35});
  assert.ok(await evaluate(`new Promise(resolve=>{let frames=120;function check(){if(solidParts.scrollTop+solidParts.clientHeight>=solidParts.scrollHeight-1)return resolve(true);if(!--frames)return resolve(false);requestAnimationFrame(check)}check()})`));assert.equal(await evaluate('toolPanel.scrollTop'),outer);
  assert.ok(await evaluate(`{const top=solidParts.scrollTop,last=solidParts.lastChild.firstChild;last.focus();last.click();rebuildParts();solidSolo.click();solidAll.click();solidParts.scrollTop===top && document.activeElement===solidParts.lastChild.firstChild && solidParts.lastChild.textContent==='Part 96'}`));
  assert.ok(await evaluate(`{solidSTL.focus();const r=solidSTL.getBoundingClientRect();document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)===solidSTL}`));console.log(`${width}x${height}: 96 parts, independent scrolling, focus retention and export control passed`);
 }
}
(async()=>{const {targetId}=await send('Target.createTarget',{url:'about:blank'});session=(await send('Target.attachToTarget',{targetId,flatten:true})).sessionId;
 await send('Page.enable');const navigate=async(method,params)=>{const loaded=new Promise(resolve=>onLoad=resolve);await send(method,params);await loaded};if(process.argv[2]==='--parts-scroll')return testPartsScroll(navigate);if(process.argv[2]==='--orbit')return require('./orbit-browser.test.cjs')({evaluate,paint,navigate,profile});if(process.argv[2]==='--typing')return require('./typing-browser.test.cjs')({send,evaluate,paint,navigate,profile});await navigate('Page.navigate',{url:require('node:url').pathToFileURL(path.join(__dirname,'index.html')).href});await paint();assert.equal(await evaluate('document.documentElement.lang'),'zh-CN');
 await evaluate(`deltaX.value='12.5';mode.value='measure';mode.dispatchEvent(new Event('change'))`);await click('language');
 assert.deepEqual(await evaluate(`[document.documentElement.lang,deltaX.value,mode.value,document.querySelector('#status').textContent,document.querySelector('#parts button').textContent]`),['en','12.5','measure','Measure · click two surface points','Hide']);
 await navigate('Page.reload');await paint();assert.equal(await evaluate('document.documentElement.lang'),'en');
 await send('Emulation.setDeviceMetricsOverride',{width:375,height:667,deviceScaleFactor:1,mobile:false});await paint();
 assert.ok(await evaluate(`!toolPanel.getClientRects().length && railToggle.offsetWidth && document.documentElement.scrollWidth<=innerWidth`));await click('railToggle');assert.ok(await evaluate(`toolPanel.offsetWidth && toolPanel.getBoundingClientRect().right<=innerWidth`));await click('railToggle');await evaluate(`document.querySelectorAll('#parts .part')[1].querySelector('button').click()`);await click('solidToggle');
 await evaluate(`solidOffsetX.value='12';solidAxis.value='Y'`);await click('solidMove');await evaluate(`solidOffsetX.value='17.5'`);await click('language');
 assert.deepEqual(await evaluate(`[document.documentElement.lang,solidOffsetX.value,solidAxis.value,solidUndo.disabled,solidToggle.textContent,document.querySelector('#axes [data-kind="rotate"][data-axis="0"] title').textContent]`),['zh-CN','17.5','Y',false,'返回审阅','旋转 X']);await click('language');await click('solidUndo');await send('Emulation.clearDeviceMetricsOverride');await paint();assert.ok(await evaluate(`toolPanel.getBoundingClientRect().left>=stage.getBoundingClientRect().right-1`));
 // Capture the vertices submitted by the real STL export button without a download.
 await evaluate(`{URL.createObjectURL=blob=>{window.exported=blob.arrayBuffer().then(bytes=>{const d=new DataView(bytes),tris=d.getUint32(80,true),v=[];if(bytes.byteLength!==84+50*tris)throw Error('STL byteLength mismatch: '+bytes.byteLength+' vs '+(84+50*tris));for(let t=0;t<tris;t++){for(let n=0;n<3;n++)if(!Number.isFinite(d.getFloat32(84+50*t+n*4,true)))throw Error('Non-finite STL normal');for(let k=0;k<9;k++)v.push(d.getFloat32(96+50*t+k*4,true))}return v});return 'blob:test'};HTMLAnchorElement.prototype.click=()=>{}}`);
 const verts=async()=>{await click('solidSTL');return evaluate('exported')};
 if(process.argv[2]==='--history'){await click('solidToggle');await click('solidToggle');return testHistory(verts)}
 const original=await verts();for(const renderer of ['canvasMode','threeMode']){await click(renderer);assert.equal(await evaluate(`document.getElementById('${renderer}').getAttribute('aria-pressed')`),'true');const base=await verts();assert.ok(base.length);
 await evaluate(`solidOffsetX.value='3'`);await click('solidMove');const edited=await verts();assert.notDeepEqual(edited,base);
 const checks=()=>evaluate(`Array.from(solidParts.querySelectorAll('input'),e=>e.checked)`);
 const pickPoint=await evaluate(`{const m=document.querySelector('#axes>g').getScreenCTM();[m.e,m.f]}`);
 await evaluate(`solidOffsetX.value='17.5';solidParts.querySelectorAll('input').forEach(e=>e.click())`);await paint();assert.deepEqual(await checks(),[false,false]);assert.equal(await evaluate('axes.childElementCount'),0);assert.equal(await evaluate('solidOffsetX.value'),'17.5');assert.deepEqual(await verts(),edited);
 const mouse=async(type)=>send('Input.dispatchMouseEvent',{type,x:pickPoint[0],y:pickPoint[1],button:'left',buttons:type==='mousePressed'?1:0,clickCount:1});
 const selected=await evaluate('solidTarget.value');await evaluate(`solidTarget.selectedIndex=1-solidTarget.selectedIndex;solidTarget.dispatchEvent(new Event('change'))`);await mouse('mousePressed');await mouse('mouseReleased');await paint();assert.notEqual(await evaluate('solidTarget.value'),selected,'hidden surface cannot be picked');
 await evaluate(`solidTarget.value=${JSON.stringify(selected)};solidTarget.dispatchEvent(new Event('change'))`);await click('solidSolo');assert.deepEqual(await checks(),[0,1].map(i=>i===+selected));assert.ok(await evaluate('axes.childElementCount'));await click('solidAll');assert.deepEqual(await checks(),[true,true]);assert.deepEqual(await verts(),edited);await click('solidUndo');assert.deepEqual(await verts(),base);assert.equal(await evaluate('solidUndo.disabled'),true);console.log(renderer+': hidden picking/gizmo, all-hidden recovery, isolation, draft, STL and undo passed');
 for(let k=0;k<3;k++){await handleDrag(k,true);assert.match(await evaluate('statusText=document.getElementById("status").textContent'),new RegExp('Rotate '+'XYZ'[k]));const out=await verts();assert.notDeepEqual(out,base);assert.ok(base.every((v,i)=>i%3!==k||v===out[i]));await click('solidUndo');assert.deepEqual(await verts(),base);assert.equal(await evaluate('solidUndo.disabled'),true)}
 for(let k=0;k<3;k++){await handleDrag(k,false);const out=await verts();assert.notDeepEqual(out,base);assert.ok(base.every((v,i)=>i%3===k||v===out[i]));await click('solidUndo');assert.deepEqual(await verts(),base)}
 // Keep the same part selected. Check each exported vertex against the composed transform.
 const start=await evaluate('solidTarget.value');await handleDrag(0,false,true);const moved=await verts(),dx=moved[0]-base[0];assert.ok(Math.abs(dx)>.01);
 const rigidMove=(before,after,k,d)=>before.forEach((v,i)=>assert.ok(Math.abs(after[i]-v-(i%3===k?d:0))<1e-4));rigidMove(base,moved,0,dx);
 await handleDrag(2,true);const degrees=await evaluate(`Number(document.getElementById('status').textContent.match(/([-\\d.]+)°/)[1])`),angle=degrees*Math.PI/180,rotated=await verts();assert.ok(Math.abs(degrees)>1);
 const center=[0,1].map(k=>{const a=moved.filter((_,i)=>i%3===k);return (Math.min(...a)+Math.max(...a))/2});
 for(let i=0;i<moved.length;i+=3){const x=moved[i]-center[0],y=moved[i+1]-center[1],tol=.001*Math.hypot(x,y)+1e-4;assert.ok(Math.abs(rotated[i]-center[0]-x*Math.cos(angle)+y*Math.sin(angle))<tol);assert.ok(Math.abs(rotated[i+1]-center[1]-x*Math.sin(angle)-y*Math.cos(angle))<tol);assert.equal(rotated[i+2],moved[i+2])}
 await handleDrag(1,false);const final=await verts(),dy=final[1]-rotated[1];assert.ok(Math.abs(dy)>.01);rigidMove(rotated,final,1,dy);assert.equal(await evaluate('solidTarget.value'),start);
 for(const expected of [rotated,moved,base]){await click('solidUndo');assert.deepEqual(await verts(),expected)}assert.equal(await evaluate('solidUndo.disabled'),true);
 for(const expected of [moved,rotated,final]){await click('solidRedo');assert.deepEqual(await verts(),expected)}assert.equal(await evaluate('solidRedo.disabled'),true);
 for(let i=0;i<3;i++)await click('solidUndo');
 console.log(renderer+': XYZ isolation, crossing hover/pick, move X → rotate Z → move Y, composed STL and three exact undos passed');
 // Tool body 3D wireframe preview assertions in current renderer.
 await testToolPreview(renderer);
 // Consecutive multi-axis rotations -> STL closed manifold -> 1st boolean (cut cylinder) -> more rotations -> 2nd boolean (add box).
 const baseVol=assertClosedManifold(base,renderer+': base STL');
 for(let step=0;step<12;step++)await handleDrag(step%3,true);
 const rot1=await verts(),rot1Vol=assertClosedManifold(rot1,renderer+': STL after 12 consecutive rotations');
 assert.ok(Math.abs(rot1Vol-baseVol)/baseVol<1e-4,`${renderer}: volume drift after 12 rotations: ${rot1Vol} vs ${baseVol}`);
 const pivot=await evaluate('[+solidCenterX.value,+solidCenterY.value,+solidCenterZ.value]');
 await evaluate(`solidOp.value='cut';solidOp.dispatchEvent(new Event('change'));solidShape.value='cylinder';solidShape.dispatchEvent(new Event('change'));solidCenterX.value=${pivot[0]};solidCenterY.value=${pivot[1]};solidCenterZ.value=${pivot[2]};solidCenter.dispatchEvent(new Event('input'));solidSizeX.value=12;solidSizeY.value=12;solidSizeZ.value=80;solidSize.dispatchEvent(new Event('input'));solidApply.click();`);
 await waitSolidDone();
 const cut1=await verts(),cut1Vol=assertClosedManifold(cut1,renderer+': STL after 1st boolean cut on rotated mesh');
 assert.ok(cut1Vol<baseVol*.99,`${renderer}: expected cut volume < baseVol, got ${cut1Vol} vs ${baseVol}`);
 for(let step=0;step<6;step++)await handleDrag((step+1)%3,true);
 const rot2=await verts(),rot2Vol=assertClosedManifold(rot2,renderer+': STL after 6 post-boolean rotations');
 assert.ok(Math.abs(rot2Vol-cut1Vol)/cut1Vol<1e-4,`${renderer}: volume drift after post-boolean rotations: ${rot2Vol} vs ${cut1Vol}`);
 await evaluate(`solidOp.value='add';solidOp.dispatchEvent(new Event('change'));solidShape.value='box';solidShape.dispatchEvent(new Event('change'));solidCenterX.value=${pivot[0]+10};solidCenterY.value=${pivot[1]};solidCenterZ.value=${pivot[2]};solidCenter.dispatchEvent(new Event('input'));solidSizeX.value=15;solidSizeY.value=15;solidSizeZ.value=15;solidSize.dispatchEvent(new Event('input'));solidApply.click();`);
 await waitSolidDone();
 const add2=await verts(),add2Vol=assertClosedManifold(add2,renderer+': STL after 2nd boolean add on rotated mesh');
 assert.ok(add2Vol>cut1Vol,`${renderer}: expected 2nd boolean add volume > cut1Vol, got ${add2Vol} vs ${cut1Vol}`);
 await click('solidReset');assert.deepEqual(await verts(),base);
 // Cleanly exit and re-enter editor (modified===false so no confirm dialog) to leave fresh history for next renderer.
 await click('solidToggle');await click('solidToggle');
 console.log(renderer+': 12x rotation -> STL -> boolean cut -> 6x rotation -> 2nd boolean add closed manifold passed');}
 await click('solidToggle');assert.deepEqual(await evaluate(`Array.from(document.querySelectorAll('#parts .part'),row=>row.querySelector('button').textContent)`),['Hide','Show']);assert.equal(await evaluate(`document.querySelectorAll('#axes [data-axis]').length`),0);await evaluate(`mode.value='move';mode.dispatchEvent(new Event('change'))`);await paint();assert.equal(await evaluate(`document.querySelectorAll('#axes [data-kind="rotate"]').length`),0);await handleDrag(0,false);await click('undo');await click('solidToggle');assert.deepEqual(await verts(),original);console.log('Review move and undo restored original geometry');
})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>send('Browser.close',{},null).catch(()=>chrome.kill()));chrome.on('exit',()=>{fs.rm(profile,{recursive:true,force:true,maxRetries:5},err=>{if(err)console.warn('Temporary browser profile retained:',profile)});});
