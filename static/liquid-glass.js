// ==========================================================================
// Apple Liquid Glass 3.0 — 真实玻璃光学折射 + 动态镜面追踪 + 阻尼弹簧水透镜
// 交互动词：Press（按压弹性）· Travel（水透镜滑移拉伸）· Hold（通透层叠）· Merge（态变融合）
// 原则：Free at rest（静止零 rAF / 零 GPU 层占用）、Your DOM（零侵入既有语义与测试选择器）
// ==========================================================================

const DEFAULT_LENS_SPECS = [
 {key:'nav',selector:'#navigation',activeSelector:'button[aria-current="page"]'},
 {key:'theme',selector:'.theme-switch',activeSelector:'button[aria-pressed="true"]'},
 {key:'filters',selector:'.task-surface > .filters',activeSelector:'button[aria-pressed="true"]',draggable:true},
];

const DEFAULT_HIGHLIGHT_SELECTOR = [
 'button:not(.row-title):not(.stats-row):not(.theme-btn):not(.picker-trigger):not(.time-cell):not(.tz-option):not([disabled])',
 'a.btn-link',
 '#navigation button',
 '.topbar',
 '.metric-card',
 '.overview-summary',
 '.classification-bar',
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
 '.inspector',
 '.sidebar-footer',
 '.job-banner',
 '.save-bar.is-dirty',
 '.toast',
 '.m-topbar',
 '.m-banner',
 '.m-card',
 '.m-kpi:not(.is-static)',
 '.m-row-card',
 '.m-seg',
 '#m-tabbar',
].join(',');

const DEFAULT_PRESS_SELECTOR = 'button,.metric-card,.messager-preset-card,.account-card,.m-kpi[data-action]';

let activeLensSpecs = DEFAULT_LENS_SPECS;
let activeHighlightSelector = DEFAULT_HIGHLIGHT_SELECTOR;
let activePressSelector = DEFAULT_PRESS_SELECTOR;

const SPRING_OMEGA = 22;
const SPRING_ZETA = 0.72;

const lensStates = new Map();
let initialized = false;
let lensRafId = 0;
let lastFrameMs = 0;
let activePressTarget = null;
let activePressLens = null;
let pendingPointer = null;
let pointerRafId = 0;
let touchGlowTimer = 0;
let touchStartPos = null;
let dragLensCtx = null;
let lensResizeObserver = null;
let lensResizeTimer = 0;
const observedElements = typeof WeakSet !== 'undefined' ? new WeakSet() : null;

function ensureResizeObserver(){
 if(lensResizeObserver||typeof ResizeObserver==='undefined')return lensResizeObserver;
 lensResizeObserver=new ResizeObserver(()=>{
  clearTimeout(lensResizeTimer);
  lensResizeTimer=setTimeout(()=>syncLiquidGlassLenses(true),60);
 });
 return lensResizeObserver;
}

function observeEl(el){
 const ro=ensureResizeObserver();
 if(!ro||!el||!observedElements||observedElements.has(el))return;
 observedElements.add(el);
 ro.observe(el);
}

function prefersReducedMotion(){
 try{return window.matchMedia('(prefers-reduced-motion: reduce)').matches;}
 catch{return false;}
}

function isChromiumEngine(){
 try{
  const ua=navigator.userAgent||'';
  if(typeof window.chrome==='object')return true;
  return /Chrome|Chromium|Edg\//.test(ua)&&!/Firefox|OPR\//.test(ua);
 }catch{
  return false;
 }
}

/**
 * 依据 Apple Liquid Glass 凸面 Squircle 边缘折射模型生成法线置换贴图：
 * 中心绝对保持中性灰 (128,128) 确保文字 100% 锐利零畸变，仅在圆角倒角折射带形成
 * 柔和的 Snell 光线弯折。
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
    if(x===0||y===0||x===width-1||y===height-1){
     data[idx]=128;
     data[idx+1]=128;
     data[idx+2]=128;
     data[idx+3]=255;
     continue;
    }
    const px=x+0.5-halfW;
    const ax=Math.abs(px);
    const qx=ax-innerW;
    const ox=Math.max(qx,0);
    const oy=Math.max(qy,0);
    const outDist=Math.hypot(ox,oy);
    const inDist=Math.min(Math.max(qx,qy),0);
    const sdf=outDist+inDist-r;

    let dx=0,dy=0;
    if(sdf<=-1.0&&sdf>-bezelPx){
     const u=Math.max(0,Math.min(1,(-sdf-1.0)/Math.max(1,bezelPx-1.0)));
     const outerFeather=Math.min(1,(-sdf-1.0)/2.6);
     const innerFeather=Math.pow(1-u,1.55);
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
    data[idx]=Math.max(0,Math.min(255,Math.round(128+dx*116)));
    data[idx+1]=Math.max(0,Math.min(255,Math.round(128+dy*116)));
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

/**
 * 安装真实玻璃色散折射 SVG 滤镜：
 * 使用 feComposite operator="arithmetic" (k2=1, k3=1) 精确合成 R/G/B 通道，
 * 避免 feBlend mode="screen" 三重叠加导致 Alpha 膨胀与边缘泛白发雾。
 */
function installOpticalSvgDefs(){
 if(prefersReducedMotion()){
  document.documentElement.classList.remove('lg-refract-ready');
  return;
 }
 if(!isChromiumEngine())return;
 const supported=typeof CSS!=='undefined'&&CSS.supports&&CSS.supports('backdrop-filter','url(#lg-refract-pill)');
 if(!supported)return;
 if(document.getElementById('lg-optical-defs')){
  document.documentElement.classList.add('lg-refract-ready');
  return;
 }
 const pillUrl=buildDisplacementDataUrl(224,64,30,17);
 const rimUrl=buildDisplacementDataUrl(256,96,26,15);
 const barUrl=buildDisplacementDataUrl(256,64,22,12);
 if(!pillUrl||!rimUrl||!barUrl)return;

 const ns='http://www.w3.org/2000/svg';
 const svg=document.createElementNS(ns,'svg');
 svg.id='lg-optical-defs';
 svg.setAttribute('aria-hidden','true');
 svg.style.cssText='position:fixed;width:0;height:0;overflow:hidden;pointer-events:none;';
 svg.innerHTML=`<defs>
  <filter id="lg-refract-pill" x="-6%" y="-6%" width="112%" height="112%" color-interpolation-filters="sRGB">
   <feImage href="${pillUrl}" x="0" y="0" width="100%" height="100%" preserveAspectRatio="none" result="map"/>
   <feDisplacementMap in="SourceGraphic" in2="map" scale="3.4" xChannelSelector="R" yChannelSelector="G" result="dispR"/>
   <feDisplacementMap in="SourceGraphic" in2="map" scale="4.5" xChannelSelector="R" yChannelSelector="G" result="dispG"/>
   <feDisplacementMap in="SourceGraphic" in2="map" scale="5.6" xChannelSelector="R" yChannelSelector="G" result="dispB"/>
   <feColorMatrix in="dispR" type="matrix" values="1 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 0 1" result="rOnly"/>
   <feColorMatrix in="dispG" type="matrix" values="0 0 0 0 0  0 1 0 0 0  0 0 0 0 0  0 0 0 0 1" result="gOnly"/>
   <feColorMatrix in="dispB" type="matrix" values="0 0 0 0 0  0 0 0 0 0  0 0 1 0 0  0 0 0 0 1" result="bOnly"/>
   <feComposite in="rOnly" in2="gOnly" operator="arithmetic" k1="0" k2="1" k3="1" k4="0" result="rg"/>
   <feComposite in="rg" in2="bOnly" operator="arithmetic" k1="0" k2="1" k3="1" k4="0" result="rgb"/>
   <feComposite in="rgb" in2="SourceAlpha" operator="in"/>
  </filter>
  <filter id="lg-refract-rim" x="-4%" y="-4%" width="108%" height="108%" color-interpolation-filters="sRGB">
   <feImage href="${rimUrl}" x="0" y="0" width="100%" height="100%" preserveAspectRatio="none" result="rimMap"/>
   <feDisplacementMap in="SourceGraphic" in2="rimMap" scale="2.2" xChannelSelector="R" yChannelSelector="G" result="rimR"/>
   <feDisplacementMap in="SourceGraphic" in2="rimMap" scale="3.0" xChannelSelector="R" yChannelSelector="G" result="rimG"/>
   <feDisplacementMap in="SourceGraphic" in2="rimMap" scale="3.8" xChannelSelector="R" yChannelSelector="G" result="rimB"/>
   <feColorMatrix in="rimR" type="matrix" values="1 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 0 1" result="rr"/>
   <feColorMatrix in="rimG" type="matrix" values="0 0 0 0 0  0 1 0 0 0  0 0 0 0 0  0 0 0 0 1" result="rg"/>
   <feColorMatrix in="rimB" type="matrix" values="0 0 0 0 0  0 0 0 0 0  0 0 1 0 0  0 0 0 0 1" result="rb"/>
   <feComposite in="rr" in2="rg" operator="arithmetic" k1="0" k2="1" k3="1" k4="0" result="rrg"/>
   <feComposite in="rrg" in2="rb" operator="arithmetic" k1="0" k2="1" k3="1" k4="0" result="rrgb"/>
   <feComposite in="rrgb" in2="SourceAlpha" operator="in"/>
  </filter>
  <filter id="lg-refract-bar" x="-3%" y="-3%" width="106%" height="106%" color-interpolation-filters="sRGB">
   <feImage href="${barUrl}" x="0" y="0" width="100%" height="100%" preserveAspectRatio="none" result="barMap"/>
   <feDisplacementMap in="SourceGraphic" in2="barMap" scale="1.4" xChannelSelector="R" yChannelSelector="G" result="barR"/>
   <feDisplacementMap in="SourceGraphic" in2="barMap" scale="2.0" xChannelSelector="R" yChannelSelector="G" result="barG"/>
   <feDisplacementMap in="SourceGraphic" in2="barMap" scale="2.6" xChannelSelector="R" yChannelSelector="G" result="barB"/>
   <feColorMatrix in="barR" type="matrix" values="1 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 0 1" result="br"/>
   <feColorMatrix in="barG" type="matrix" values="0 0 0 0 0  0 1 0 0 0  0 0 0 0 0  0 0 0 0 1" result="bg"/>
   <feColorMatrix in="barB" type="matrix" values="0 0 0 0 0  0 0 0 0 0  0 0 1 0 0  0 0 0 0 1" result="bb"/>
   <feComposite in="br" in2="bg" operator="arithmetic" k1="0" k2="1" k3="1" k4="0" result="brg"/>
   <feComposite in="brg" in2="bb" operator="arithmetic" k1="0" k2="1" k3="1" k4="0" result="brgb"/>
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
 if(!st.visible||st.w<4||st.h<4||prefersReducedMotion()){
  st.el.style.opacity='0';
  st.el.style.willChange='';
  return;
 }
 st.el.style.width=`${st.w.toFixed(2)}px`;
 st.el.style.height=`${st.h.toFixed(2)}px`;
 if(st.dragging){
  const stretchX=Math.min(0.072,Math.abs(st.vx)/1300);
  const stretchY=Math.min(0.068,Math.abs(st.vy)/1300);
  const sx=1.038+stretchX-stretchY*0.36;
  const sy=1.052+stretchY-stretchX*0.38;
  const dirShift=Math.max(-24,Math.min(24,(st.vx+st.vy)/40));
  st.el.style.willChange='transform';
  st.el.classList.add('is-dragging');
  st.el.classList.remove('is-traveling');
  st.el.style.setProperty('--lg-travel','0.88');
  st.el.style.setProperty('--lg-angle',`${(134+dirShift).toFixed(1)}deg`);
  st.el.style.transform=`translate3d(${st.x.toFixed(2)}px, ${st.y.toFixed(2)}px, 0) scale(${sx.toFixed(4)}, ${sy.toFixed(4)})`;
 }else if(st.animating){
  const speed=Math.hypot(st.vx,st.vy);
  const travelGlow=Math.min(1,speed/780);
  const ax=Math.min(0.072,Math.abs(st.vx)/1300);
  const ay=Math.min(0.072,Math.abs(st.vy)/1300);
  const sx=1+ax-ay*0.52;
  const sy=1+ay-ax*0.52;
  const dirShift=Math.max(-28,Math.min(28,(st.vx+st.vy)/38));
  st.el.style.willChange='transform';
  st.el.classList.remove('is-dragging');
  st.el.classList.add('is-traveling');
  st.el.style.setProperty('--lg-travel',travelGlow.toFixed(3));
  st.el.style.setProperty('--lg-angle',`${(134+dirShift).toFixed(1)}deg`);
  st.el.style.transform=`translate3d(${st.x.toFixed(2)}px, ${st.y.toFixed(2)}px, 0) scale(${sx.toFixed(4)}, ${sy.toFixed(4)})`;
 }else{
  st.el.style.willChange='';
  st.el.classList.remove('is-traveling','is-dragging');
  st.el.style.removeProperty('--lg-travel');
  st.el.style.removeProperty('--lg-angle');
  const swell=st.el.classList.contains('is-pressed')?' scale(1.032, 1.048)':'';
  st.el.style.transform=`translate3d(${st.x.toFixed(2)}px, ${st.y.toFixed(2)}px, 0)${swell}`;
 }
 st.el.style.opacity='1';
}

function tickLenses(nowMs){
 const dt=lastFrameMs?Math.min(0.032,Math.max(0.004,(nowMs-lastFrameMs)/1000)):0.016;
 lastFrameMs=nowMs;
 let anyActive=false;

 for(const st of lensStates.values()){
  if(!st.animating||st.dragging||!st.el||!st.el.isConnected){
   if(!st.dragging)st.animating=false;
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
   Math.abs(st.x-st.tx)<0.18&&Math.abs(st.vx)<0.5&&
   Math.abs(st.y-st.ty)<0.18&&Math.abs(st.vy)<0.5&&
   Math.abs(st.w-st.tw)<0.18&&Math.abs(st.vw)<0.5&&
   Math.abs(st.h-st.th)<0.18&&Math.abs(st.vh)<0.5;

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
 * 同步所有导航栏、主题切换器与筛选条中的液态玻璃滑动水透镜。
 * 即使页面局部重写了容器 innerHTML，仍记忆上次几何坐标并以弹簧飞抵新目标。
 */
export function syncLiquidGlassLenses(immediate=false){
 const reduced=prefersReducedMotion()||document.documentElement.classList.contains('theme-switching');
 const snap=Boolean(immediate||reduced);
 let needStart=false;

 // 阶段 1：查询容器与缺失透镜，集中插入 DOM 并监听尺寸变化
 const items=[];
 for(const spec of activeLensSpecs){
  const container=document.querySelector(spec.selector);
  const btn=container?.querySelector(spec.activeSelector);
  let st=lensStates.get(spec.key);
  if(!st){
   st={hasInit:false,x:0,y:0,w:0,h:0,vx:0,vy:0,vw:0,vh:0,tx:0,ty:0,tw:0,th:0,visible:false,animating:false,dragging:false,el:null,lastContainer:null,lastContainerRect:null};
   lensStates.set(spec.key,st);
  }
  if(st.dragging)continue;
  const wasVisible=st.visible;
  const sameContainer=!st.lastContainer||st.lastContainer===container;
  if(!container||!btn){
   st.visible=false;
   st.animating=false;
   if(st.el?.isConnected)applyLensTransform(st);
   continue;
  }
  observeEl(container);
  observeEl(btn);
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

 // 阶段 2：集中读取所有几何尺寸，避免读写交错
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
  const largeJump=st.hasInit&&(Math.abs(tw-st.tw)>tw*1.45||Math.abs(tx-st.tx)>520||Math.abs(ty-st.ty)>400);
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
 '.metric-card',
 '.account-card',
 '.m-card',
 '.m-kpi:not(.is-static)',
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

function isDraggableLensSpec(spec){
 if(spec.draggable===false)return false;
 if(spec.draggable===true)return true;
 return spec.key==='tab'||spec.key==='seg'||spec.key==='theme';
}

function findLensTargetButton(container,clientX,clientY){
 const buttons=[...container.querySelectorAll(':scope > button:not(:disabled)')];
 if(!buttons.length)return null;
 let best=buttons[0],bestDist=Infinity;
 for(const b of buttons){
  const r=b.getBoundingClientRect();
  const cx=r.left+r.width/2;
  const cy=r.top+r.height/2;
  const d=Number.isFinite(clientY)?Math.hypot(clientX-cx,clientY-cy):Math.abs(clientX-cx);
  if(d<bestDist){bestDist=d;best=b;}
 }
 return best;
}

let suppressClickContainer=null;
let suppressClickUntil=0;
let suppressClickTimer=0;
let isSyntheticLensClick=false;

function armDragClickSuppression(container){
 clearTimeout(suppressClickTimer);
 suppressClickContainer=container;
 suppressClickUntil=performance.now()+80;
 suppressClickTimer=setTimeout(()=>{
  if(suppressClickContainer===container){
   suppressClickContainer=null;
   suppressClickUntil=0;
  }
 },0);
}

function clearDragClickSuppression(){
 clearTimeout(suppressClickTimer);
 suppressClickTimer=0;
 suppressClickContainer=null;
 suppressClickUntil=0;
}

function finishLensDrag(commit){
 const ctx=dragLensCtx;
 dragLensCtx=null;
 if(!ctx)return;
 const {container,st,started,hoverBtn,originBtn}=ctx;
 st.dragging=false;
 if(st.el)st.el.classList.remove('is-dragging');
 if(container){
  container.style.removeProperty('--lg-bar-pull');
  container.style.removeProperty('--lg-bar-stretch');
 }
 if(started){
  // 仅在同一事件循环微任务内拦截本次拖拽伴随的原生 click，避免残留定时误吞下一次真实点击
  armDragClickSuppression(container);
 }
 if(started&&commit&&hoverBtn&&hoverBtn!==originBtn&&!hoverBtn.disabled){
  // 拖拽落入新按钮时触发一次真实点击，并抑制紧随其后的浏览器原生 click 冲突
  isSyntheticLensClick=true;
  try{
   hoverBtn.click();
  }finally{
   isSyntheticLensClick=false;
  }
  return;
 }
 if(started){
  st.animating=true;
  if(!lensRafId){
   lastFrameMs=performance.now();
   lensRafId=requestAnimationFrame(tickLenses);
  }
 }
}

function bindGlobalPointerPhysics(){
 document.addEventListener('pointermove',ev=>{
  if(prefersReducedMotion())return;
  if(ev.pointerType==='touch'&&touchStartPos){
   if(Math.hypot(ev.clientX-touchStartPos.x,ev.clientY-touchStartPos.y)>8){
    touchStartPos=null;
    if(activeGlowTargets.length)clearGlowTarget();
   }
  }
  if(dragLensCtx&&ev.pointerId===dragLensCtx.pointerId){
   const dx=ev.clientX-dragLensCtx.startX;
   const dy=ev.clientY-dragLensCtx.startY;
   if(!dragLensCtx.started){
    if(!dragLensCtx.multiRow&&Math.abs(dy)>Math.abs(dx)*1.3&&Math.abs(dy)>10){
     finishLensDrag(false);
     return;
    }
    const moved=dragLensCtx.multiRow?Math.hypot(dx,dy):Math.abs(dx);
    if(moved>=8){
     dragLensCtx.started=true;
     dragLensCtx.st.dragging=true;
     dragLensCtx.st.animating=false;
    }
   }
   if(dragLensCtx&&dragLensCtx.started){
    const {container,st,minX,minY,maxY,lastBtn,originLeft,originTop,multiRow}=dragLensCtx;
    const dynMaxX=Math.max(minX,lastBtn.offsetLeft+lastBtn.offsetWidth-st.w);
    const rawX=originLeft+dx;
    let clampedX=rawX;
    let overX=0;
    if(rawX<minX){
     overX=rawX-minX;
     clampedX=minX+overX*0.22;
    }else if(rawX>dynMaxX){
     overX=rawX-dynMaxX;
     clampedX=dynMaxX+overX*0.22;
    }
    if(dragLensCtx.spec?.key==='tab'){
     if(overX){
      const pull=Math.max(-6,Math.min(6,overX*0.18));
      const stretch=1+Math.min(0.016,Math.abs(overX)/360);
      container.style.setProperty('--lg-bar-pull',`${pull.toFixed(2)}px`);
      container.style.setProperty('--lg-bar-stretch',stretch.toFixed(4));
     }else{
      container.style.removeProperty('--lg-bar-pull');
      container.style.removeProperty('--lg-bar-stretch');
     }
    }
    const now=performance.now();
    const dt=Math.max(8,now-dragLensCtx.lastTs);
    st.vx=((clampedX-st.x)/dt)*1000;
    st.x=clampedX;
    if(multiRow){
     const dynMaxY=Math.max(minY,maxY-st.h);
     const rawY=originTop+dy;
     let clampedY=rawY;
     if(rawY<minY)clampedY=minY+(rawY-minY)*0.22;
     else if(rawY>dynMaxY)clampedY=dynMaxY+(rawY-dynMaxY)*0.22;
     st.vy=((clampedY-st.y)/dt)*1000;
     st.y=clampedY;
    }else{
     st.vy=0;
    }
    dragLensCtx.lastTs=now;
    const candidate=findLensTargetButton(container,ev.clientX,multiRow?ev.clientY:undefined);
    if(candidate){
     dragLensCtx.hoverBtn=candidate;
     st.w+=(candidate.offsetWidth-st.w)*0.24;
     st.h+=(candidate.offsetHeight-st.h)*0.24;
    }
    applyLensTransform(st);
   }
   return;
  }
  if(ev.pointerType==='touch')return;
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

 const clearPress=(commitDrag=true)=>{
  touchStartPos=null;
  if(dragLensCtx)finishLensDrag(commitDrag);
  if(activePressTarget){
   activePressTarget.removeAttribute('data-lg-pressed');
   activePressTarget=null;
  }
  if(activePressLens){
   const st=activePressLens;
   activePressLens=null;
   if(st.el)st.el.classList.remove('is-pressed');
   if(!st.animating&&!st.dragging)applyLensTransform(st);
  }
 };

 window.addEventListener('scroll',()=>{
  invalidateGlowRect();
  if(!pendingPointer&&activeGlowTargets.length)clearGlowTarget();
 },{capture:true,passive:true});
 window.addEventListener('resize',invalidateGlowRect,{passive:true});

 document.addEventListener('pointerdown',ev=>{
  if(ev.pointerType==='mouse'&&ev.button!==0)return;
  clearDragClickSuppression();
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
    const container=rawEl.closest(spec.selector);
    if(!container)continue;
    const st=lensStates.get(spec.key);
    const activeBtn=container.querySelector(spec.activeSelector);
    const hitBtn=rawEl.closest('button:not(:disabled)');
    const inContainerBtn=Boolean(hitBtn&&hitBtn.parentElement===container);
    if(activeBtn&&hitBtn===activeBtn&&st?.el&&st.visible){
     if(!st.animating){
      if(activePressLens&&activePressLens!==st){
       activePressLens.el?.classList.remove('is-pressed');
       applyLensTransform(activePressLens);
      }
      st.el.classList.add('is-pressed');
      applyLensTransform(st);
      activePressLens=st;
     }
    }
    if(inContainerBtn&&st?.el&&st.visible&&isDraggableLensSpec(spec)&&ev.button<=0){
     // 容器发生横向滚动溢出时跳过透镜拖拽，把水平手势让给原生滚动
     const hasHorizontalScroll=container.scrollWidth>container.clientWidth+4;
     const buttons=[...container.querySelectorAll(':scope > button:not(:disabled)')];
     if(!hasHorizontalScroll&&buttons.length>=2){
      const first=buttons[0],last=buttons[buttons.length-1];
      let minX=Infinity,minY=Infinity,maxY=0;
      let multiRow=false;
      for(const b of buttons){
       if(b.offsetLeft<minX)minX=b.offsetLeft;
       if(b.offsetTop<minY)minY=b.offsetTop;
       const bottom=b.offsetTop+b.offsetHeight;
       if(bottom>maxY)maxY=bottom;
       if(Math.abs(b.offsetTop-first.offsetTop)>8)multiRow=true;
      }
      const isFromActive=Boolean(activeBtn&&hitBtn===activeBtn);
      dragLensCtx={
       pointerId:ev.pointerId,
       spec,
       container,
       st,
       originBtn:activeBtn||hitBtn,
       hoverBtn:hitBtn,
       lastBtn:last,
       startX:ev.clientX,
       startY:ev.clientY,
       originLeft:isFromActive?st.x:hitBtn.offsetLeft,
       originTop:isFromActive?st.y:hitBtn.offsetTop,
       minX,
       minY,
       maxY,
       multiRow,
       started:false,
       lastTs:performance.now(),
      };
     }
    }
    break;
   }
  }
  if(ev.pointerType==='touch'&&!prefersReducedMotion()){
   touchStartPos={x:ev.clientX,y:ev.clientY};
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
    if(applied.length)touchGlowTimer=setTimeout(()=>clearGlowTarget(),260);
   }
  }
 },{passive:true});

 document.addEventListener('click',ev=>{
  if(!isSyntheticLensClick&&suppressClickContainer&&performance.now()<=suppressClickUntil&&ev.target instanceof Node&&suppressClickContainer.contains(ev.target)){
   ev.preventDefault();
   ev.stopImmediatePropagation();
   clearDragClickSuppression();
  }
 },true);

 document.addEventListener('pointerup',()=>clearPress(true),{passive:true});
 document.addEventListener('pointercancel',()=>clearPress(false),{passive:true});
 document.addEventListener('contextmenu',()=>clearPress(false),{passive:true});
 window.addEventListener('blur',()=>{clearPress(false);clearGlowTarget();});

 let resizeTimer=0;
 window.addEventListener('resize',()=>{
  clearTimeout(resizeTimer);
  resizeTimer=setTimeout(()=>syncLiquidGlassLenses(true),90);
 },{passive:true});

 if(document.fonts&&document.fonts.ready){
  document.fonts.ready.then(()=>syncLiquidGlassLenses(true)).catch(()=>{});
 }

 try{
  const mq=window.matchMedia('(prefers-reduced-motion: reduce)');
  const onMotionChange=()=>{
   if(mq.matches){
    document.documentElement.classList.remove('lg-refract-ready');
    clearGlowTarget();
   }else{
    installOpticalSvgDefs();
   }
   syncLiquidGlassLenses(true);
  };
  if(typeof mq.addEventListener==='function')mq.addEventListener('change',onMotionChange);
  else if(typeof mq.addListener==='function')mq.addListener(onMotionChange);
 }catch{}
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
