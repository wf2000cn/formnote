// node transform-browser.test.cjs --typing [path/to/standalone.html] [--baseline]
const fs=require('node:fs'),path=require('node:path'),{pathToFileURL}=require('node:url'),assert=require('node:assert/strict');
module.exports=async function({send,evaluate:E,paint,navigate,profile}){
 const file=path.resolve(process.argv[3]||path.join(__dirname,'index.html')), baseline=process.argv.includes('--baseline');
 let html=fs.readFileSync(file,'utf8');
 // Test-only probes inside the actual viewer closure; no instrumentation in shipped pages.
 const replace=(a,b)=>{assert.ok(html.includes(a),a);html=html.replace(a,b)};
 replace('<header>',`<base href="${pathToFileURL(file).href}"><header>`);
 replace('languageUI();new ResizeObserver',`window.probe={reset(){window.stats={render:0,gpu:0,raster:0,markers:0,checkpoint:0,language:0,renderMs:0,inputs:0,handlerMs:0}},surface(){render(true);let i=owner.indexOf(owner.find(v=>v>=0));if(i<0)throw Error('no surface');const r=cv.getBoundingClientRect();action(pick({clientX:r.left+(i%cam.w+.5)*r.width/cam.w,clientY:r.top+(Math.floor(i/cam.w)+.5)*r.height/cam.h}),'pin')},count:()=>model.reduce((s,p)=>s+p.a.length/9,0)};probe.reset();const oldRender=render;render=(...args)=>{let t=performance.now();stats.render++;try{return oldRender(...args)}finally{stats.renderMs+=performance.now()-t}};const oldInput=$('text').oninput;$('text').oninput=e=>{let t=performance.now();stats.inputs++;oldInput(e);stats.handlerMs+=performance.now()-t};languageUI();new ResizeObserver`);
 for(const [token,key] of [['function renderGPU(){','gpu'],['const meshes=model.map','raster'],['function markers(){','markers'],['function languageUI(){','language'],['function checkpoint(){','checkpoint']])replace(token,token.startsWith('const')?'stats.'+key+'++;'+token:token+'stats.'+key+'++;');
 const temp=path.join(profile,'instrumented.html');fs.writeFileSync(temp,html);await navigate('Page.navigate',{url:pathToFileURL(temp).href});await paint();
 await E(`threeMode.click()`);await paint();assert.equal(await E(`threeMode.getAttribute('aria-pressed')`),'true');await E(`probe.surface()`);await paint();assert.equal(await E(`pins.children.length`),1);
 console.log('triangles',await E('probe.count()'));
 for(const type of ['browser keys','synthetic inputs']){
  await E('probe.reset();text.focus()');let samples=[];
  for(const ch of 'abcdefghijklmnopqrst'){
   let t=performance.now();if(type==='browser keys'){await send('Input.dispatchKeyEvent',{type:'keyDown',key:ch,text:ch});await send('Input.dispatchKeyEvent',{type:'keyUp',key:ch})}else await E(`text.value+=${JSON.stringify(ch)};text.dispatchEvent(new InputEvent('input',{bubbles:true}))`);
   await paint();samples.push(performance.now()-t);
  }
  samples.sort((a,b)=>a-b);const stats=await E('stats');console.log(type,stats,'two-rAF ms p50/p95',samples[9].toFixed(2),samples[18].toFixed(2));assert.equal(stats.inputs,20);if(!baseline)for(const key of ['gpu','raster','render','markers','language'])assert.equal(stats[key],0,key);
 }
 await E(`window.events=[];for(const k of ['compositionstart','compositionupdate','compositionend'])text.addEventListener(k,e=>events.push(e.type));window.latest=null;URL.createObjectURL=b=>{latest=b.text();return 'blob:test'};HTMLAnchorElement.prototype.click=()=>{}`);
 const before=await E('text.value');await send('Input.imeSetComposition',{text:'zhong',selectionStart:5,selectionEnd:5});await send('Input.imeSetComposition',{text:'中文',selectionStart:2,selectionEnd:2});await send('Input.insertText',{text:'中文'});
 const saved=await E(`(async()=>{save.click();return JSON.parse(await latest).annotations[0].note})()`);assert.equal(saved,before+'中文');assert.ok((await E('events')).includes('compositionend'));await paint();assert.equal(await E('pins.firstChild.title'),saved);
 if(!baseline){await E('undo.click()');assert.equal(await E('text.value'),before);await E('redo.click()');assert.equal(await E('text.value'),saved);await E('probe.surface();prev.click()');assert.equal(await E('text.value'),saved);await E('next.click()');assert.equal(await E('text.value'),'');}console.log('Composition and immediate JSON export passed');
};
