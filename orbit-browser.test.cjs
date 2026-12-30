// node transform-browser.test.cjs --orbit ../FormNote_Frame.html [--baseline]
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict'),{pathToFileURL}=require('node:url');
module.exports=async({evaluate:E,paint,navigate,profile})=>{
 const file=path.resolve(process.argv[3]),temp=path.join(profile,'orbit.html');let html=fs.readFileSync(file,'utf8');
 for(const [a,b] of [['<header>',`<base href="${pathToFileURL(file).href}"><header>`],['const meshes=model.map','window.rasters++;const meshes=model.map'],['languageUI();new ResizeObserver',`window.rasters=0;window.orbitProbe={pin(){render(true);let i=owner.findIndex((p,i)=>p>=0&&i>cam.w*cam.h/2);const r=cv.getBoundingClientRect();action(pick({clientX:r.left+(i%cam.w+.5)*r.width/cam.w,clientY:r.top+(Math.floor(i/cam.w)+.5)*r.height/cam.h}),'pin')},async bench(){let cpu=[],interval=[],last;for(let i=0;i<36;i++){let t=await new Promise(requestAnimationFrame);if(i===6)rasters=0;if(i>=6)interval.push(t-last);last=t;yaw+=.012;let start=performance.now();render();if(i>=6)cpu.push(performance.now()-start)}const summary=a=>{a.sort((a,b)=>a-b);return [a[14],a[28]]};return {triangles:model.reduce((s,p)=>s+p.a.length/9,0),notes:notes.length,size:[cam.w,cam.h],rasters,cpu:summary(cpu),interval:summary(interval)}},run:code=>eval(code)};languageUI();new ResizeObserver`]]){assert.ok(html.includes(a));html=html.replace(a,b)}
 fs.writeFileSync(temp,html);await navigate('Page.navigate',{url:pathToFileURL(temp).href});await paint();await E('threeMode.click()');await paint();assert.equal(await E(`threeMode.getAttribute('aria-pressed')`),'true');await E('orbitProbe.pin()');await paint();assert.equal(await E('pins.children.length'),1);const result=await E('orbitProbe.bench()');console.log(result);assert.equal(result.notes,1);if(process.argv.includes('--baseline'))return;assert.equal(result.rasters,0);
 // Two aligned cubes: use known surfaces as an oracle, independent of either renderer.
 const run=code=>E(`orbitProbe.run(${JSON.stringify(code)})`);
 for(const mode of ['threeMode','canvasMode']){
  await run(`{const positions=btoa(String.fromCharCode(...new Uint8Array(new Float32Array(cube({center:[0,0,0],size:[2,2,2]})).buffer)));setup(['A','B'].map(id=>({id,name:id,color:[1,1,1],positions})), 'test');$('${mode}').click();origin=[3,0,0];yaw=pitch=0;model[0].t=[3,0,0];model[1].t=[7,4,0];notes=[1,-1].map((x,i)=>({id:i+1,partId:'A',xyz:[x,0,0],note:''}));measures=[[notes[0],notes[1]]];}`);
  const visible=async(change,ids)=>assert.deepEqual(await run(`${change};render();Array.from($('pins').children,b=>b.dataset.noteId)`),ids);
  await visible('', ['1']);assert.ok(await run(`{const b=$('pins').firstChild;render();b===$('pins').firstChild}`));
  await visible('model[1].t[1]=0', []);await visible('model[1].visible=false',['1']);await visible('model[1].visible=true;boxes=[{kind:"cut",partId:"B",center:[0,0,0],size:[3,1,1]}]',['1']);
  const centerPick=`pick({clientX:cv.getBoundingClientRect().left+cv.clientWidth/2,clientY:cv.getBoundingClientRect().top+cv.clientHeight/2})`;
  assert.equal((await run(centerPick)).partId,'A');await visible('boxes=[]',[]);assert.equal((await run(centerPick)).partId,'B');
  // No intervening render: stale depth here would still pick B on the wrong side.
  const back=await run(`yaw=Math.PI;${centerPick}`);assert.equal(back.partId,'A');assert.ok(Math.abs(back.xyz[0]+1)<1e-6);await visible('',['2']);
  await visible(`boxes=[{kind:'add',partId:'A',center:[-3,0,0],size:[1,1,1]}]`,[]);await visible(`boxes=[{kind:'cut',partId:'A',center:[-1,0,0],size:[.2,1,1]}]`,['1']);await visible('model[0].visible=false',[]);
  console.log(mode+': marker identity, front/back, translations, hidden parts, additions, cuts and fresh picks passed');
 }
};
