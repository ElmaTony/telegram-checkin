// ==========================================================================
// Apple Liquid Glass — 光学折射贴图 + 动态镜面追踪 + 阻尼弹簧滑动透镜
// 原则：Free at rest（静止零 rAF 消耗）、Your DOM（不改变既有 DOM 语义）
// ==========================================================================

const DEFAULT_LENS_SPECS = [
 {key:'nav',selector:'#navigation',activeSelector:'button[aria-current="page"]'},
 {key:'theme',selector:'.theme-switch',activeSelector:'button[aria-pressed="true"]'},
 {key:'filters',selector:'.task-surface > .filters',activeSelector:'button[aria-pressed="true"]'},
];

const DEFAULT_HIGHLIGHT_SELECTOR = [
 'button:not(.row-title):not(.stats-row):not(.theme-btn):not(.picker-trigger):not(.time-cell):not(.tz-option):not([disabled])',
 'a.btn-link',
 '#navigation button',
 '.topbar',
 '.metric-card',
 '.overview-summary',
 '.classification-bar',
 '.task-surface',
 '.messager-checkin-surface',
 '.messager-reservations-bar',
 '.messager-auth-bar',
 '.messager-preset-card',
 '.messager-runtime-card',
 '.messager-runtime-slot',
 '.messager-corpus-file-card',
 '.account-card',
 '.panel',
 '.pipeline-strip',
 '.history-filters-panel',
 '.log-output',
 '.inspector',
 '.sidebar-footer',
 '.job-banner',
 '.save-bar.is-dirty',
 '.toast',
 'dialog[open]',
 '.m-topbar',
 '.m-banner',
 '.m-card',
 '.m-kpi',
 '.m-row-card',
 '.m-seg',
 '#m-tabbar',
].join(',');

const DEFAULT_PRESS_SELECTOR = 'button,.metric-card,.messager-preset-card,.account-card,.m-kpi,.m-row-card';

let activeLensSpecs = DEFAULT_LENS_SPECS;
let activeHighlightSelector = DEFAULT_HIGHLIGHT_SELECTOR;
let activePressSelector = DEFAULT_PRESS_SELECTOR;

const SPRING_OMEGA = 18;
const SPRING_ZETA = 0.64;

const lensStates = new Map();
let initialized = false;
let lensRafId = 0;
let lastFrameMs = 0;
let activePressTarget = null;
let activePressLens = null;
let pendingPointer = null;
let pointerRafId = 0;
let touchGlowTimer = 0;
let lensResizeObserver = null;
let lensResizeTimer = 0;
const observedContainers = typeof WeakSet !== 'undefined' ? new WeakSet() : null;

function ensureResizeObserver(){
 if(lensResizeObserver||typeof ResizeObserver==='undefined')return lensResizeObserver;
 lensResizeObserver=new ResizeObserver(()=>{
  clearTimeout(lensResizeTimer);
  lensResizeTimer=setTimeout(()=>syncLiquidGlassLenses(true),60);
 });
 return lensResizeObserver;
}

function prefersReducedMotion(){
 try{return window.matchMedia('(prefers-reduced-motion: reduce)').matches;}
 catch{return false;}
}

/**
 * 依据 liquidglass.onemorethink.dev 的边缘折射曲线，生成圆角玻璃法线置换贴图。
 * 中心保持中性灰 (128,128) 确保内容清晰，仅在边缘折射带产生柔和光线弯折。
 */
function buildDisplacementDataUrl(width,height,radius,bezelPx){
 try{
  const canvas=document.createElement('canvas');
  canvas.width=width;
  canvas.height=height;
  const ctx=canvas.getContext('2d');
  if(!ctx)return '';
  const img=ctx.createImageData(width,height);
  const data=img.data;
  const halfW=width/2,halfH=height/2;
  const r=Math.min(radius,halfW,halfH);
  const innerW=Math.max(1,halfW-r);
  const innerH=Math.max(1,halfH-r);

  for(let y=0;y<height;y++){
   const py=y+0.5-halfH;
   const ay=Math.abs(py);
   const qy=ay-innerH;
   for(let x=0;x<width;x++){
    const idx=(y*width+x)*4;
    const px=x+0.5-halfW;
    const ax=Math.abs(px);
    const qx=ax-innerW;
    const ox=Math.max(qx,0);
    const oy=Math.max(qy,0);
    const outDist=Math.hypot(ox,oy);
    const inDist=Math.min(Math.max(qx,qy),0);
    const sdf=outDist+inDist-r; // < 0 在圆角矩形内部

    let dx=0,dy=0;
    if(sdf<=-1.0&&sdf>-bezelPx){
     // 依据 Snell 折射定律的凸面 Squircle 边缘折射剖面：中心绝对 (128,128) 零畸变，
     // 仅在圆角倒角带呈现真实球面法线偏折，并在内外边缘平滑羽化避免硬折痕
     const u=Math.max(0,Math.min(1,(-sdf-1.0)/Math.max(1,bezelPx-1.0)));
     const outerFeather=Math.min(1,(-sdf-1.0)/2.4);
     const innerFeather=Math.pow(1-u,1.45);
     const sphereProfile=Math.sin(Math.acos(Math.max(-1,Math.min(1,1-u))));
     const strength=innerFeather*sphereProfile*outerFeather;
     let nx=0,ny=0;
     if(outDist>0.001){
      nx=(px>=0?ox:-ox)/outDist;
      ny=(py>=0?oy:-oy)/outDist;
     }else if(qx>qy){
      nx=px>=0?1:-1;
     }else{
      ny=py>=0?1:-1;
     }
     dx=nx*strength;
     dy=ny*strength;
    }
    data[idx]=Math.max(0,Math.min(255,Math.round(128+dx*120)));
    data[idx+1]=Math.max(0,Math.min(255,Math.round(128+dy*120)));
    data[idx+2]=128;
    data[idx+3]=255;
   }
  }
  ctx.putImageData(img,0,0);
  return canvas.toDataURL('image/png');
 }catch{
  return '';
 }
}

function installOpticalSvgDefs(){
 if(document.getElementById('lg-optical-defs'))return;
 if(prefersReducedMotion())return;
 const supported=typeof CSS!=='undefined'&&CSS.supports&&CSS.supports('backdrop-filter','url(#lg-refract-pill)');
 if(!supported)return;
 const pillUrl=buildDisplacementDataUrl(220,64,30,21);
 const rimUrl=buildDisplacementDataUrl(256,96,26,20);
 const btnUrl=buildDisplacementDataUrl(200,56,10,7);
 if(!pillUrl||!rimUrl||!btnUrl)return;

 const ns='http://www.w3.org/2000/svg';
 const svg=document.createElementNS(ns,'svg');
 svg.id='lg-optical-defs';
 svg.setAttribute('aria-hidden','true');
 svg.style.cssText='position:fixed;width:0;height:0;overflow:hidden;pointer-events:none;';
 svg.innerHTML=`<defs>
  <filter id="lg-refract-pill" x="-6%" y="-6%" width="112%" height="112%" color-interpolation-filters="sRGB">
   <feImage href="${pillUrl}" x="0" y="0" width="100%" height="100%" preserveAspectRatio="none" result="map"/>
   <feDisplacementMap in="SourceGraphic" in2="map" scale="4.2" xChannelSelector="R" yChannelSelector="G" result="dispR"/>
   <feDisplacementMap in="SourceGraphic" in2="map" scale="5.8" xChannelSelector="R" yChannelSelector="G" result="dispG"/>
   <feDisplacementMap in="SourceGraphic" in2="map" scale="7.6" xChannelSelector="R" yChannelSelector="G" result="dispB"/>
   <feColorMatrix in="dispR" type="matrix" values="1 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 1 0" result="rOnly"/>
   <feColorMatrix in="dispG" type="matrix" values="0 0 0 0 0  0 1 0 0 0  0 0 0 0 0  0 0 0 1 0" result="gOnly"/>
   <feColorMatrix in="dispB" type="matrix" values="0 0 0 0 0  0 0 0 0 0  0 0 1 0 0  0 0 0 1 0" result="bOnly"/>
   <feBlend in="rOnly" in2="gOnly" mode="screen" result="rg"/>
   <feBlend in="rg" in2="bOnly" mode="screen" result="rgb"/>
   <feComposite in="rgb" in2="SourceAlpha" operator="in"/>
  </filter>
  <filter id="lg-refract-rim" x="-4%" y="-4%" width="108%" height="108%" color-interpolation-filters="sRGB">
   <feImage href="${rimUrl}" x="0" y="0" width="100%" height="100%" preserveAspectRatio="none" result="rimMap"/>
   <feDisplacementMap in="SourceGraphic" in2="rimMap" scale="3.4" xChannelSelector="R" yChannelSelector="G" result="rimR"/>
   <feDisplacementMap in="SourceGraphic" in2="rimMap" scale="4.4" xChannelSelector="R" yChannelSelector="G" result="rimG"/>
   <feDisplacementMap in="SourceGraphic" in2="rimMap" scale="5.4" xChannelSelector="R" yChannelSelector="G" result="rimB"/>
   <feColorMatrix in="rimR" type="matrix" values="1 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 1 0" result="rr"/>
   <feColorMatrix in="rimG" type="matrix" values="0 0 0 0 0  0 1 0 0 0  0 0 0 0 0  0 0 0 1 0" result="rg"/>
   <feColorMatrix in="rimB" type="matrix" values="0 0 0 0 0  0 0 0 0 0  0 0 1 0 0  0 0 0 1 0" result="rb"/>
   <feBlend in="rr" in2="rg" mode="screen" result="rrg"/>
   <feBlend in="rrg" in2="rb" mode="screen" result="rrgb"/>
   <feComposite in="rrgb" in2="SourceAlpha" operator="in"/>
  </filter>
  <filter id="lg-refract-btn" x="0%" y="0%" width="100%" height="100%" color-interpolation-filters="sRGB">
   <feImage href="${btnUrl}" x="0" y="0" width="100%" height="100%" preserveAspectRatio="none" result="btnMap"/>
   <feDisplacementMap in="SourceGraphic" in2="btnMap" scale="1.2" xChannelSelector="R" yChannelSelector="G" result="btnR"/>
   <feDisplacementMap in="SourceGraphic" in2="btnMap" scale="1.6" xChannelSelector="R" yChannelSelector="G" result="btnG"/>
   <feDisplacementMap in="SourceGraphic" in2="btnMap" scale="2.1" xChannelSelector="R" yChannelSelector="G" result="btnB"/>
   <feColorMatrix in="btnR" type="matrix" values="1 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 1 0" result="br"/>
   <feColorMatrix in="btnG" type="matrix" values="0 0 0 0 0  0 1 0 0 0  0 0 0 0 0  0 0 0 1 0" result="bg"/>
   <feColorMatrix in="btnB" type="matrix" values="0 0 0 0 0  0 0 0 0 0  0 0 1 0 0  0 0 0 1 0" result="bb"/>
   <feBlend in="br" in2="bg" mode="screen" result="brg"/>
   <feBlend in="brg" in2="bb" mode="screen" result="brgb"/>
   <feComposite in="brgb" in2="SourceAlpha" operator="in"/>
  </filter>
 </defs>`;
 document.body.appendChild(svg);
 document.documentElement.classList.add('lg-refract-ready');
}

function stepSpring(val,vel,target,omega,zeta,dt){
 const diff=val-target;
 const acc=-omega*omega*diff-2*zeta*omega*vel;
 const nextVel=vel+acc*dt;
 const nextVal=val+nextVel*dt;
 return [nextVal,nextVel];
}

function applyLensTransform(st){
 if(!st.el||!st.el.isConnected)return;
 if(!st.visible||st.w<4||st.h<4){
  st.el.style.opacity='0';
  return;
 }
 st.el.style.width=`${st.w.toFixed(2)}px`;
 st.el.style.height=`${st.h.toFixed(2)}px`;
 if(st.animating){
  const speed=Math.hypot(st.vx,st.vy);
  const travelGlow=Math.min(1,speed/900);
  const ax=Math.min(0.056,Math.abs(st.vx)/1550);
  const ay=Math.min(0.056,Math.abs(st.vy)/1550);
  const sx=1+ax-ay*0.56;
  const sy=1+ay-ax*0.56;
  st.el.classList.add('is-traveling');
  st.el.style.setProperty('--lg-travel',travelGlow.toFixed(3));
  st.el.style.transform=`translate3d(${st.x.toFixed(2)}px, ${st.y.toFixed(2)}px, 0) scale(${sx.toFixed(4)}, ${sy.toFixed(4)})`;
 }else{
  st.el.classList.remove('is-traveling');
  st.el.style.removeProperty('--lg-travel');
  const swell=st.el.classList.contains('is-pressed')?' scale(1.028, 1.04)':'';
  st.el.style.transform=`translate3d(${st.x.toFixed(2)}px, ${st.y.toFixed(2)}px, 0)${swell}`;
 }
 st.el.style.opacity='1';
}

function tickLenses(nowMs){
 const dt=lastFrameMs?Math.min(0.032,Math.max(0.004,(nowMs-lastFrameMs)/1000)):0.016;
 lastFrameMs=nowMs;
 let anyActive=false;

 for(const st of lensStates.values()){
  if(!st.animating||!st.el||!st.el.isConnected){
   st.animating=false;
   continue;
  }
  const [nx,nvx]=stepSpring(st.x,st.vx,st.tx,SPRING_OMEGA,SPRING_ZETA,dt);
  const [ny,nvy]=stepSpring(st.y,st.vy,st.ty,SPRING_OMEGA,SPRING_ZETA,dt);
  const [nw,nvw]=stepSpring(st.w,st.vw,st.tw,SPRING_OMEGA,SPRING_ZETA,dt);
  const [nh,nvh]=stepSpring(st.h,st.vh,st.th,SPRING_OMEGA,SPRING_ZETA,dt);
  st.x=nx;st.vx=nvx;
  st.y=ny;st.vy=nvy;
  st.w=nw;st.vw=nvw;
  st.h=nh;st.vh=nvh;

  const settled=
   Math.abs(st.x-st.tx)<0.2&&Math.abs(st.vx)<0.6&&
   Math.abs(st.y-st.ty)<0.2&&Math.abs(st.vy)<0.6&&
   Math.abs(st.w-st.tw)<0.2&&Math.abs(st.vw)<0.6&&
   Math.abs(st.h-st.th)<0.2&&Math.abs(st.vh)<0.6;

  if(settled){
   st.x=st.tx;st.y=st.ty;st.w=st.tw;st.h=st.th;
   st.vx=0;st.vy=0;st.vw=0;st.vh=0;
   st.animating=false;
  }else{
   anyActive=true;
  }
  applyLensTransform(st);
 }

 if(anyActive){
  lensRafId=requestAnimationFrame(tickLenses);
 }else{
  lensRafId=0;
  lastFrameMs=0;
 }
}

/**
 * 同步所有导航栏、主题切换器与筛选条中的液态玻璃滑动透镜。
 * 即使 app.js 重写了容器 innerHTML，仍记忆上次几何坐标并弹簧飞抵新目标。
 */
export function syncLiquidGlassLenses(immediate=false){
 const reduced=prefersReducedMotion()||document.documentElement.classList.contains('theme-switching');
 const snap=Boolean(immediate||reduced);
 let needStart=false;

 // 阶段 1：查询容器与缺失的透镜元素，并集中插入缺失 DOM
 const ro=ensureResizeObserver();
 const items=[];
 for(const spec of activeLensSpecs){
  const container=document.querySelector(spec.selector);
  const btn=container?.querySelector(spec.activeSelector);
  let st=lensStates.get(spec.key);
  if(!st){
   st={hasInit:false,x:0,y:0,w:0,h:0,vx:0,vy:0,vw:0,vh:0,tx:0,ty:0,tw:0,th:0,visible:false,animating:false,el:null,lastContainer:null,lastContainerRect:null};
   lensStates.set(spec.key,st);
  }
  const wasVisible=st.visible;
  const sameContainer=!st.lastContainer||st.lastContainer===container;
  if(!container||!btn){
   st.visible=false;
   st.animating=false;
   if(st.el?.isConnected)applyLensTransform(st);
   continue;
  }
  if(ro&&observedContainers&&!observedContainers.has(container)){
   observedContainers.add(container);
   ro.observe(container);
  }
  let lensEl=container.querySelector(':scope > .lg-lens');
  const hadEl=Boolean(lensEl);
  if(!lensEl){
   lensEl=document.createElement('span');
   lensEl.className='lg-lens';
   lensEl.setAttribute('aria-hidden','true');
   container.prepend(lensEl);
  }
  items.push({spec,container,btn,st,wasVisible,sameContainer,hadEl,lensEl});
 }

 // 阶段 2：集中读取所有几何尺寸，避免读写交错导致布局抖动
 const measured=items.map(it=>({
  ...it,
  rect:it.container.getBoundingClientRect(),
  tx:it.btn.offsetLeft,
  ty:it.btn.offsetTop,
  tw:it.btn.offsetWidth,
  th:it.btn.offsetHeight,
  scrollW:it.container.scrollWidth,
  clientW:it.container.clientWidth,
  scrollLeft:it.container.scrollLeft,
 }));

 // 阶段 3：集中写入透镜样式与弹簧目标
 for(const m of measured){
  const {container,st,wasVisible,sameContainer,hadEl,lensEl,rect,tx,ty,tw,th,scrollW,clientW,scrollLeft}=m;
  if(tw<=0||th<=0){
   st.visible=false;
   st.animating=false;
   if(st.el?.isConnected)applyLensTransform(st);
   continue;
  }
  const prevRect=st.lastContainerRect;
  const nearPrevContainer=Boolean(
   prevRect&&
   Math.abs(rect.top-prevRect.top)<80&&
   Math.abs(rect.left-prevRect.left)<80
  );
  st.el=lensEl;
  st.lastContainer=container;
  st.lastContainerRect={left:rect.left,top:rect.top,width:rect.width,height:rect.height};
  if(scrollW>clientW+2){
   const targetLeft=Math.max(0,tx-(clientW-tw)/2);
   if(Math.abs(scrollLeft-targetLeft)>clientW*0.28){
    try{container.scrollTo({left:targetLeft,behavior:snap?'auto':'smooth'});}catch{}
   }
  }
  const largeJump=st.hasInit&&(Math.abs(tw-st.tw)>tw*1.4||Math.abs(ty-st.ty)>400);
  const shouldSnap=!st.hasInit||!wasVisible||snap||largeJump||(!hadEl&&!sameContainer&&!nearPrevContainer);

  st.tx=tx;st.ty=ty;st.tw=tw;st.th=th;
  st.visible=true;

  if(shouldSnap){
   st.hasInit=true;
   st.x=tx;st.y=ty;st.w=tw;st.h=th;
   st.vx=0;st.vy=0;st.vw=0;st.vh=0;
   st.animating=false;
   applyLensTransform(st);
  }else if(Math.abs(st.x-tx)>0.3||Math.abs(st.y-ty)>0.3||Math.abs(st.w-tw)>0.3||Math.abs(st.h-th)>0.3){
   if(!hadEl&&!sameContainer)applyLensTransform(st);
   st.animating=true;
   needStart=true;
  }else{
   applyLensTransform(st);
  }
 }

 if(needStart&&!lensRafId){
  lastFrameMs=performance.now();
  lensRafId=requestAnimationFrame(tickLenses);
 }
}

const GLASS_SURFACE_SELECTOR=[
 '.panel',
 '.task-surface',
 '.metric-card',
 '.account-card',
 '.m-card',
 '.m-kpi',
 '.m-row-card',
 '.messager-preset-card',
 '.messager-runtime-slot',
 '.topbar',
 '.m-topbar',
 '.m-banner',
 '.sidebar',
 '#m-tabbar',
].join(', ');

let activeGlowTargets=[];
const glowRectCache=new WeakMap();

function invalidateGlowRect(){
 activeGlowTargets.forEach(el=>glowRectCache.delete(el));
}

function clearGlowTarget(){
 clearTimeout(touchGlowTimer);
 touchGlowTimer=0;
 for(const el of activeGlowTargets){
  el.style.setProperty('--lg-active','0');
  glowRectCache.delete(el);
 }
 activeGlowTargets=[];
}

function applyPointerLight(target,x,y){
 if(!target)return false;
 const nowMs=performance.now();
 let cached=glowRectCache.get(target);
 if(!cached||nowMs-cached.ts>250){
  cached={rect:target.getBoundingClientRect(),ts:nowMs};
  glowRectCache.set(target,cached);
 }
 const rect=cached.rect;
 if(rect.width<=0||rect.height<=0)return false;
 const px=Math.max(0,Math.min(100,((x-rect.left)/rect.width)*100));
 const py=Math.max(0,Math.min(100,((y-rect.top)/rect.height)*100));
 const cx=rect.left+rect.width/2,cy=rect.top+rect.height/2;
 const angle=(Math.atan2(y-cy,x-cx)*180/Math.PI)+90;
 target.style.setProperty('--lg-x',`${px.toFixed(1)}%`);
 target.style.setProperty('--lg-y',`${py.toFixed(1)}%`);
 target.style.setProperty('--lg-angle',`${angle.toFixed(1)}deg`);
 target.style.setProperty('--lg-active','1');
 return true;
}

function collectGlowTargets(el){
 if(!(el instanceof Element))return [];
 const primary=el.closest(activeHighlightSelector);
 if(!primary)return [];
 const list=[primary];
 const outer=primary.parentElement?.closest(GLASS_SURFACE_SELECTOR);
 if(outer&&outer!==primary&&outer.matches(activeHighlightSelector)){
  list.push(outer);
 }
 return list;
}

function flushPointerGlow(){
 pointerRafId=0;
 const pt=pendingPointer;
 pendingPointer=null;
 if(!pt)return;
 const nextTargets=collectGlowTargets(pt.target);
 if(!nextTargets.length){
  clearGlowTarget();
  return;
 }
 for(const prev of activeGlowTargets){
  if(!nextTargets.includes(prev)){
   prev.style.setProperty('--lg-active','0');
   glowRectCache.delete(prev);
  }
 }
 const applied=[];
 for(const t of nextTargets){
  if(applyPointerLight(t,pt.x,pt.y))applied.push(t);
 }
 activeGlowTargets=applied;
}

function bindGlobalPointerPhysics(){
 document.addEventListener('pointermove',ev=>{
  if(ev.pointerType==='touch'||prefersReducedMotion())return;
  pendingPointer={target:ev.target,x:ev.clientX,y:ev.clientY};
  if(!pointerRafId)pointerRafId=requestAnimationFrame(flushPointerGlow);
 },{passive:true});

 document.addEventListener('pointerleave',()=>{
  pendingPointer=null;
  clearGlowTarget();
 });
 document.addEventListener('pointerout',ev=>{
  if(!ev.relatedTarget){
   pendingPointer=null;
   clearGlowTarget();
  }
 });

 const clearPress=()=>{
  if(activePressTarget){
   activePressTarget.removeAttribute('data-lg-pressed');
   activePressTarget=null;
  }
  if(activePressLens){
   const st=activePressLens;
   activePressLens=null;
   if(st.el)st.el.classList.remove('is-pressed');
   if(!st.animating)applyLensTransform(st);
  }
 };
 window.addEventListener('scroll',invalidateGlowRect,{capture:true,passive:true});
 window.addEventListener('resize',invalidateGlowRect,{passive:true});
 document.addEventListener('pointerdown',ev=>{
  const rawEl=ev.target instanceof Element?ev.target:null;
  if(!rawEl)return;
  const pressTarget=rawEl.closest('[data-action="manage-account"]')
   ?rawEl.closest('.account-card')
   :rawEl.closest(activePressSelector);
  if(pressTarget&&!pressTarget.disabled){
   if(activePressTarget&&activePressTarget!==pressTarget)activePressTarget.removeAttribute('data-lg-pressed');
   pressTarget.setAttribute('data-lg-pressed','1');
   activePressTarget=pressTarget;
  }
  if(!prefersReducedMotion()){
   for(const spec of activeLensSpecs){
    const activeBtn=rawEl.closest(spec.activeSelector);
    if(activeBtn&&activeBtn.closest(spec.selector)){
     const st=lensStates.get(spec.key);
     if(st?.el&&st.visible&&!st.animating){
      if(activePressLens&&activePressLens!==st){
       activePressLens.el?.classList.remove('is-pressed');
       applyLensTransform(activePressLens);
      }
      st.el.classList.add('is-pressed');
      applyLensTransform(st);
      activePressLens=st;
     }
     break;
    }
   }
  }
  if(ev.pointerType==='touch'&&!prefersReducedMotion()){
   const nextTargets=collectGlowTargets(rawEl);
   if(nextTargets.length){
    clearTimeout(touchGlowTimer);
    for(const prev of activeGlowTargets){
     if(!nextTargets.includes(prev)){
      prev.style.setProperty('--lg-active','0');
      glowRectCache.delete(prev);
     }
    }
    const applied=[];
    for(const t of nextTargets){
     if(applyPointerLight(t,ev.clientX,ev.clientY))applied.push(t);
    }
    activeGlowTargets=applied;
    if(applied.length)touchGlowTimer=setTimeout(()=>clearGlowTarget(),320);
   }
  }
 },{passive:true});
 document.addEventListener('pointerup',clearPress,{passive:true});
 document.addEventListener('pointercancel',clearPress,{passive:true});
 window.addEventListener('blur',()=>{clearPress();clearGlowTarget();});
 window.addEventListener('scroll',()=>{if(!pendingPointer&&activeGlowTargets.length)clearGlowTarget();},{passive:true});

 let resizeTimer=0;
 window.addEventListener('resize',()=>{
  clearTimeout(resizeTimer);
  resizeTimer=setTimeout(()=>syncLiquidGlassLenses(true),90);
 },{passive:true});
}

export function initLiquidGlass(options={}){
 if(Array.isArray(options?.lensSpecs)&&options.lensSpecs.length){
  activeLensSpecs=options.lensSpecs;
 }
 if(typeof options?.highlightSelector==='string'&&options.highlightSelector.trim()){
  activeHighlightSelector=options.highlightSelector;
 }
 if(typeof options?.pressSelector==='string'&&options.pressSelector.trim()){
  activePressSelector=options.pressSelector;
 }
 if(initialized){
  syncLiquidGlassLenses(true);
  return;
 }
 initialized=true;
 installOpticalSvgDefs();
 bindGlobalPointerPhysics();
 syncLiquidGlassLenses(true);
}
