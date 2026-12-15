// ==========================================================================
// 共享主题引擎（桌面端 / 与手机端 /m 保持完全同步的主题状态与切换动画冻结）
// ==========================================================================

export function effectiveTheme(theme){
 if(theme==='light'||theme==='dark')return theme;
 try{
  return window.matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light';
 }catch{
  return 'light';
 }
}

export function applyTheme(theme){
 const root=document.documentElement;
 root.classList.add('theme-switching');
 requestAnimationFrame(()=>requestAnimationFrame(()=>root.classList.remove('theme-switching')));
 if(theme==='system'||!theme)delete root.dataset.theme;
 else root.dataset.theme=theme;
 const eff=effectiveTheme(theme);
 const lightBtn=document.querySelector('#theme-light');
 const darkBtn=document.querySelector('#theme-dark');
 if(lightBtn)lightBtn.setAttribute('aria-pressed',String(eff==='light'));
 if(darkBtn)darkBtn.setAttribute('aria-pressed',String(eff==='dark'));
 const themeMetas=document.querySelectorAll('meta[name="theme-color"]');
 if(themeMetas.length){
  themeMetas.forEach(m=>{
   if(!theme||theme==='system'){
    m.setAttribute('content',m.getAttribute('media')?.includes('dark')?'#0c0d12':'#eef2f7');
   }else{
    m.setAttribute('content',eff==='dark'?'#0c0d12':'#eef2f7');
   }
  });
 }
 return eff;
}

export function setTheme(nextTheme){
 const val=(nextTheme==='dark'||nextTheme==='light')?nextTheme:'system';
 try{
  if(val==='system')localStorage.removeItem('theme');
  else localStorage.setItem('theme',val);
 }catch{}
 return applyTheme(val);
}

export function initTheme(onChanged){
 let saved='system';
 try{
  const raw=localStorage.getItem('theme');
  if(raw==='light'||raw==='dark'||raw==='system')saved=raw;
 }catch{}
 applyTheme(saved);
 try{
  const themeMq=window.matchMedia('(prefers-color-scheme: dark)');
  if(themeMq?.addEventListener){
   themeMq.addEventListener('change',()=>{
    let cur='system';
    try{cur=localStorage.getItem('theme')||'system';}catch{}
    if(cur==='system'){
     applyTheme('system');
     if(typeof onChanged==='function')onChanged('system');
    }
   });
  }
 }catch{}
 window.addEventListener('storage',ev=>{
  if(ev.key==='theme'){
   const next=['light','dark','system'].includes(ev.newValue)?ev.newValue:'system';
   applyTheme(next);
   if(typeof onChanged==='function')onChanged(next);
  }
 });
}
