export const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
export const copy = value => (typeof structuredClone==='function'?structuredClone(value):JSON.parse(JSON.stringify(value)));
export const lines = value => Array.isArray(value) ? value.join('\n') : String(value ?? '');
export const words = value => value.split('\n').map(s => s.trim()).filter(Boolean);
export const normalizeValue = value => { const result=words(value); return result.length===1?result[0]:result; };
export const range = (value, fallback=[1,3]) => {
 if(typeof value==='number'&&Number.isFinite(value))return [value,value];
 if(Array.isArray(value)){
  if(value.length===1)return [Number(value[0]),Number(value[0])];
  if(value.length>=2)return [value[0],value[1]];
 }
 return [...fallback];
};
export const formatTime = (value,zone='Asia/Hong_Kong') => {if(!value)return '';try{const d=new Date(value);if(Number.isNaN(d.getTime()))return String(value);return d.toLocaleString('zh-CN',{timeZone:zone,hour12:false});}catch{return String(value);}};
export const methods = {text:'文字签到',command:'口令签到',command_button:'口令＋按钮',button_only:'仅按钮',image_text:'图片＋文字',image_only:'仅图片'};
export const sourceLabels = {button_popup:'机器人按钮反馈弹窗',shared:'共用系统代签',reply_to_sent:'明确回复本次消息',mention_self:'明确提及本账号',private_chat:'本次发送后的私聊反馈',unknown:'尚无可信归属证据',legacy:'旧版记录 · 未留存归属证据'};
export const stageLabels = {completed:'已完成',failed:'已终止',awaiting_confirmation:'等待确认',recheck_failed:'补查未完成'};
export const pages = {overview:['签到工作台','layout'],accounts:['账号与规则','users'],messager:['群聊发言','send'],automation:['定时与通知','settings'],history:['执行记录','history'],stats:['统计','chart'],logs:['运行日志','terminal']};
const paths = {close:'M6 6l12 12M18 6L6 18',send:'m21 3-6.5 18-4-7.5L3 9.5 21 3Z M21 3 10.5 13.5',layout:'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z', users:'M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2 M16 3a4 4 0 0 1 0 8 M22 21v-2a4 4 0 0 0-3-3.87 M13 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0',history:'M3 12a9 9 0 1 0 3-6.7 M3 3v6h6 M12 7v5l3 2',chart:'M4 20V10 M10 20V4 M16 20v-7 M22 20H2',terminal:'m5 7 5 5-5 5 M13 17h6',play:'m8 4 12 8-12 8z',shield:'m12 3 8 4v6c0 5-8 8-8 8s-8-3-8-8V7z m-4 9 3 3 5-6',search:'M21 21l-5-5 M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0',settings:'M4 7h10 M18 7h2 M4 12h4 M12 12h8 M4 17h9 M17 17h3',refresh:'M20 7a9 9 0 1 0 1 7 M20 3v5h-5',stop:'M6 6h12v12H6z',plus:'M12 5v14 M5 12h14',arrow:'m9 5 7 7-7 7',download:'M12 3v12 m-5-5 5 5 5-5 M5 17v4h14v-4',upload:'M12 15V3 m-5 5 5-5 5 5 M5 17v4h14v-4',check:'m5 12 4 4L19 6',clock:'M12 7v5l3.5 2 M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0',globe:'M12 2a10 10 0 1 0 0 20 10 10 0 1 0 0-20 M2 12h20 M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10',chevron:'m6 9 6 6 6-6',up:'m18 15-6-6-6 6',down:'m6 9 6 6 6-6',trash:'M3 6h18 M8 6V4h8v2 M19 6l-1 14H6L5 6',logout:'M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4 M16 17l5-5-5-5 M21 12H9',copy:'M9 9h11v11H9z M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1',spark:'M12 3l2.2 5.3L19.5 10l-5.3 2.2L12 17.5l-2.2-5.3L4.5 10l5.3-2.2z'};
export const icon = name => `<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${paths[name]||paths.settings}"></path></svg>`;
export const button = (action,label,{primary=false,iconName='',extra='',disabled=false,kind=''}={}) => `<button type="button" data-action="${action}" class="${primary?'primary ':''}${kind}" ${disabled?'disabled':''} ${extra}>${iconName?icon(iconName):''}${label}</button>`;
export const keyOf = row => JSON.stringify([row.account,row.chat]);
export const flatten = status => (status?.accounts||[]).flatMap(a=>(a.groups||[]).map(g=>({...g,account:a.name,account_enabled:a.enabled!==false,login:a.status})));
export function isSystemBlocked(row,rows=[]){
 if(row.done||row.confirm)return false;
 if(row.system_blocked)return true;
 if(!row.share_group)return false;
 return rows.some(other=>other.account===row.account&&String(other.chat)!==String(row.chat)&&other.share_group===row.share_group&&(other.done||other.confirm==='success'||other.confirm==='unconfirmed'||other.sent===true||(other.sent===null&&Boolean(other.confirm))));
}
export const isRunnableTodo = (row,rows=[]) => row.enabled!==false&&row.account_enabled!==false&&!row.done&&row.confirm!=='success'&&!isSystemBlocked(row,rows);
const inferActionMethod = action => action.method || (action.image ? (action.message ? 'image_text' : 'image_only') : action.click_button ? (action.message ? 'command_button' : 'button_only') : 'text');
export const actionsOf = group => copy(group.actions?.length ? group.actions.map(action => ({...action, method: inferActionMethod(action)})) : [{method: inferActionMethod(group), message: group.message ?? '签到', image: group.image || '', click_button: group.click_button || '', button_message: group.button_message || ''}]);
export const conversationLabels = {group:'群组/频道',forum:'论坛话题',private:'私聊/机器人',unknown:'类型待识别'};
export function conversationKind(row){
 const peer=String(row.chat).startsWith('@')&&row.sent===true&&row.source!=='shared'?String(row.expected_peer||row.chat):String(row.chat);
 return row.is_forum||row.topic?.trim()?'forum':/^-\d+$/.test(peer)?'group':/^\d+$/.test(peer)?'private':'unknown';
}
export function actionMethods(row){
 const listed=row.methods?.length?row.methods:row.actions?.map(action=>action.method).filter(method=>methods[method]);
 return [...new Set((listed?.length?listed:[row.method||'text']).filter(method=>methods[method]))];
}
export const isMultiStep = row => Number(row.action_count||row.methods?.length||row.actions?.length||1)>1;
export function configuredRows(status,cfg){
 return flatten(status).map(row=>{
  if(row.methods?.length)return row;
  const group=cfg?.accounts?.find(account=>account.name===row.account)?.groups?.find(group=>String(group.chat)===String(row.chat));
  if(!group)return row;
  const actions=actionsOf(group);
  return {...row,methods:actions.map(action=>action.method||(action.image?(action.message?'image_text':'image_only'):action.click_button?'command_button':'text')),action_count:actions.length};
 });
}
export const matchesSearch = (row,query) => !query.trim() || [row.name,row.chat,row.account,row.topic,row.share_group,...actionMethods(row).map(method=>methods[method])].filter(Boolean).join(' ').toLocaleLowerCase().includes(query.trim().toLocaleLowerCase());
export function methodLabel(group){
 const names={text:'文字',command:'口令',command_button:'口令＋按钮',button_only:'仅按钮',image_text:'图文',image_only:'图片'};
 return isMultiStep(group)?`${actionMethods(group).map(method=>names[method]).join(' / ')} · ${group.action_count||group.methods?.length||group.actions?.length} 步`:methods[group.method]||'文字签到';
}
export const sendUncertain = row => (row.confirm==='unconfirmed'&&row.sent===null&&row.source!=='legacy')||(row.actions||[]).some(action=>!action.button_only&&action.method!=='button_only'&&!action.confirmed_by_reply&&(action.sent===null||(action.sent&&(action.warning&&!action.sent_mids?.length||action.sent_mids?.length&&action.sent_mids.every(mid=>String(mid).includes('.'))))));
export const sendLabel = row => row.confirm&&!(row.confirm==='failed'&&row.sent===false)?'单群重签':'单群签到';
export function resultHint(row){
 if(row.draft_warning)return '原草稿恢复需要处理';
 if(row.confirm==='unconfirmed'&&sendUncertain(row))return (row.actions||[]).some(action=>action.sent_mids?.length)?'仅有临时消息 ID，请先核对 Telegram':row.sent===null?'发送状态待核对，请先检查 Telegram':'缺少发送消息 ID，请先核对 Telegram';
 if(row.confirm==='unconfirmed'&&row.feedback_hint?.message)return row.feedback_hint.message;
 if(row.confirm==='unconfirmed')return row.candidate_replies?.length?'已捕获候选反馈，需核对归属':row.can_recheck?'可先补查反馈，无需重发':'缺少发送消息 ID，请先核对 Telegram';
 if(!row.confirm&&row.system_blocked)return '同系统其他会话已发送待核对，请先补查';
 if(row.confirm!=='failed')return '';
 const error=row.error||'';
 if(/冻结/.test(error))return '账号已被冻结，请前往 Telegram 核实';
 if(/不可发言|禁言/.test(error))return '当前会话限制发言，本次未发送';
 if(/消息区|最新消息/.test(error))return '消息区尚未就绪，本次未发送';
 if(/话题/.test(error))return '话题定位未完成，请检查目标';
 if(/登录/.test(error))return '请检查账号登录状态';
 if(/Timeout|超时|未能打开|超过/.test(error))return '会话定位未完成，可先只读检查';
 return row.sent===false?'尚未发送，请查看错误详情':'动作中断，请先核对已发内容';
}
export function statusInfo(row){
 if(row.confirm==='success')return {code:'success',label:row.source==='shared'?'共享成功':row.source==='legacy'?'旧版判定成功':'已确认',symbol:row.source==='legacy'?'~':'✓',legacy:row.source==='legacy'};
 if(row.confirm==='unconfirmed')return {code:'unconfirmed',label:sendUncertain(row)?'发送待核对':'已发未确认',symbol:'◷'};
 if(row.confirm==='failed')return {code:'failed',label:row.sent===false?'未发送 · 失败':'执行失败',symbol:'!'};
 if(!row.confirm&&(row.enabled===false||row.account_enabled===false))return {code:'disabled',label:'已停用',symbol:'–'};
 return {code:'pending',label:'待执行',symbol:'○'};
}
export const badge = row => {const s=statusInfo(row);return `<span class="status-badge ${s.code}${s.legacy?' legacy':''}"><span aria-hidden="true">${s.symbol}</span>${s.label}</span>`;};
export function promoteNotificationsPopover(){
 const host=document.querySelector('#notifications');
 if(!host||!host.children.length||typeof host.showPopover!=='function')return;
 try{if(host.matches(':popover-open'))host.hidePopover();}catch{}
 try{host.showPopover();}catch{}
}
export function notify(message,error=false){const el=document.createElement('div');const cls=error==='warn'?' warn':(error?' error':'');el.className='toast'+cls;el.textContent=message;const host=document.querySelector('#notifications');while(host.children.length>=2)host.firstElementChild.remove();host.append(el);promoteNotificationsPopover();setTimeout(()=>{el.remove();if(!host.children.length&&typeof host.hidePopover==='function'){try{if(host.matches(':popover-open'))host.hidePopover();}catch{}}},error?8000:4000);}
let _memToken='';
export function getSavedToken(){
 try{const s=sessionStorage.getItem('gui_token');if(s)return s;}catch{}
 try{const l=localStorage.getItem('gui_token');if(l)return l;}catch{}
 return _memToken;
}
export function saveToken(token,remember=true){
 const clean=String(token||'').trim();
 if(!clean)return;
 _memToken=clean;
 try{
  sessionStorage.setItem('gui_token',clean);
  if(remember)localStorage.setItem('gui_token',clean);
  else localStorage.removeItem('gui_token');
 }catch{}
 syncLockButton();
}
export function clearSavedToken(){_memToken='';try{sessionStorage.removeItem('gui_token');localStorage.removeItem('gui_token');}catch{}syncLockButton();}
export function consumeHashToken(){
 let hash='';
 try{hash=String(window.location.hash||'');}catch{return '';}
 if(!hash.startsWith('#'))return '';
 const m=hash.match(/(?:^|[#&?])token=([^&]*)/);
 if(!m)return '';
 let decoded='';
 try{
  decoded=decodeURIComponent(m[1]).trim();
 }catch{
  decoded=String(m[1]||'').trim();
 }
 if(decoded)saveToken(decoded,true);
 try{
  const nextHash=hash.replace(/([#&?])token=[^&]*&?/g,'$1').replace(/[#&?]+$/,'');
  const cleanUrl=window.location.pathname+window.location.search+(nextHash&&nextHash!=='#'?nextHash:'');
  history.replaceState(null,'',cleanUrl);
 }catch{}
 return decoded;
}
let _unauthorizedHandler=null;
export function setUnauthorizedHandler(fn){_unauthorizedHandler=typeof fn==='function'?fn:null;}
export function syncLockButton(){const btn=document.querySelector('#logout-token-btn');if(btn)btn.hidden=!getSavedToken();}
export function handleUnauthorized(sentToken=''){
 if(String(sentToken||'')!==getSavedToken())return;
 if(_unauthorizedHandler){
  try{
   const allow=_unauthorizedHandler('访问令牌已失效或尚未验证，请输入有效访问令牌后继续使用');
   if(allow===false)return;
  }catch{}
 }
 clearSavedToken();
 const errBox=document.querySelector('#token-error');if(errBox){errBox.hidden=true;errBox.textContent='';}
 const dialog=document.querySelector('#token-dialog');
 if(dialog&&!dialog.open){
  dialog.showModal();
  promoteNotificationsPopover();
 }
}
export async function api(path,body,options={}){
 const tok=options.tokenOverride!==undefined?options.tokenOverride:getSavedToken();
 const timeoutMs=options.timeoutMs===undefined?25000:Number(options.timeoutMs);
 const fetchOpts={...options};
 delete fetchOpts.tokenOverride;
 delete fetchOpts.allowSoftFail;
 delete fetchOpts.timeoutMs;
 const ctrl=typeof AbortController!=='undefined'&&Number.isFinite(timeoutMs)&&timeoutMs>0?new AbortController():null;
 let timer=0;
 let timedOut=false;
 if(ctrl){
  if(options.signal){
   if(options.signal.aborted)ctrl.abort(options.signal.reason);
   else options.signal.addEventListener('abort',()=>ctrl.abort(options.signal.reason),{once:true});
  }
  fetchOpts.signal=ctrl.signal;
  timer=setTimeout(()=>{timedOut=true;ctrl.abort();},timeoutMs);
 }
 let response;
 try{
  response=await fetch(path,{...fetchOpts,method:body===undefined?'GET':'POST',headers:{'X-Requested-With':'fetch','X-Token':tok,...(body===undefined?{}:{'Content-Type':'application/json'}),...options.headers},...(body===undefined?{}:{body:JSON.stringify(body)})});
 }catch(err){
  if(timedOut)throw new Error('请求超时，请检查网络连接或服务状态');
  if(err?.name==='AbortError')throw err;
  throw new Error('无法连接服务，请确认控制台正在运行且网络畅通');
 }finally{
  if(timer)clearTimeout(timer);
 }
 if(response.status===401){
  if(options.tokenOverride===undefined)handleUnauthorized(tok);
  const err=new Error('请输入有效访问令牌');
  err.status=401;
  throw err;
 }
 const rawText=await response.text().catch(()=>'');
 let result=null;
 try{
  result=rawText?JSON.parse(rawText):{};
 }catch{
  result={error:response.ok?'服务响应格式异常，请稍后重试':`服务响应异常 (${response.status})`};
 }
 if(!response.ok||(!options.allowSoftFail&&result?.ok===false)){
  const err=new Error(result?.error||`请求失败 (${response.status})`);
  err.status=response.status;
  err.code=result?.code||'';
  throw err;
 }
 return result||{};
}
export async function download(path,filename){
 const tok=getSavedToken();
 const response=await fetch(path,{headers:{'X-Requested-With':'fetch','X-Token':tok}});
 if(response.status===401){handleUnauthorized(tok);const err=new Error('请输入访问令牌');err.status=401;throw err;}
 if(!response.ok){const info=await response.json().catch(()=>null);throw new Error(info?.error||`下载失败 (${response.status})`);}
 const url=URL.createObjectURL(await response.blob());const link=document.createElement('a');link.href=url;link.download=filename;link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
export async function uploadFile(path,file){
 const tok=getSavedToken();
 const fd=new FormData();
 fd.append('file',file);
 const response=await fetch(path,{method:'POST',headers:{'X-Requested-With':'fetch','X-Token':tok},body:fd});
 if(response.status===401){handleUnauthorized(tok);const err=new Error('请输入有效访问令牌');err.status=401;throw err;}
 const result=await response.json().catch(()=>({error:'上传响应异常，请查看运行日志'}));
 if(!response.ok||result.ok===false)throw new Error(result.error||`上传失败 (${response.status})`);
 return result;
}
const _authImgCache=new Map();
const _authImgInFlight=new Map();
export function clearAuthImageCache(){
 for(const url of _authImgCache.values()){try{URL.revokeObjectURL(url);}catch{}}
 _authImgCache.clear();
 _authImgInFlight.clear();
}
export async function hydrateAuthImages(root){
 if(!root)return;
 const imgs=[...root.querySelectorAll('img[data-auth-src]')];
 await Promise.all(imgs.map(async img=>{
  const src=img.dataset.authSrc||'';
  if(!src)return;
  const cached=_authImgCache.get(src);
  if(cached){img.src=cached;img.dataset.loaded='1';return;}
  try{
   let pending=_authImgInFlight.get(src);
   if(!pending){
    pending=(async()=>{
     const tok=getSavedToken();
     const resp=await fetch(src,{headers:{'X-Requested-With':'fetch','X-Token':tok}});
     if(resp.status===401){handleUnauthorized(tok);throw new Error('HTTP 401');}
     if(!resp.ok)throw new Error(`HTTP ${resp.status}`);
     const url=URL.createObjectURL(await resp.blob());
     const existing=_authImgCache.get(src);
     if(existing&&existing!==url){try{URL.revokeObjectURL(existing);}catch{}_authImgCache.delete(src);}
     if(_authImgCache.size>=60){
      const firstKey=_authImgCache.keys().next().value;
      if(firstKey){try{URL.revokeObjectURL(_authImgCache.get(firstKey));}catch{}_authImgCache.delete(firstKey);}
     }
     _authImgCache.set(src,url);
     return url;
    })().finally(()=>{_authImgInFlight.delete(src);});
    _authImgInFlight.set(src,pending);
   }
   const url=await pending;
   if(img.isConnected){img.src=url;img.dataset.loaded='1';}
  }catch{
   if(img.isConnected){img.hidden=true;const holder=img.parentElement?.querySelector('.image-preview-fallback');if(holder)holder.hidden=false;}
  }
 }));
}
export const option = (value,label,selected) => `<option value="${esc(value)}" ${String(value)===String(selected)?'selected':''}>${esc(label)}</option>`;
export const field = (label,control,hint='') => `<label class="field"><span>${label}</span>${control}${hint?`<small>${hint}</small>`:''}</label>`;
export const empty = (title,description='') => `<div class="empty-state"><h3>${esc(title)}</h3>${description?`<p>${esc(description)}</p>`:''}</div>`;
export function proxyCheckResultHtml(res){
 if(!res)return '';
 const tg=res.telegram||{},gh=res.github;
 const tgMeta=[tg.via?`通道：${tg.via}`:'',tg.latency_ms!=null?`${tg.latency_ms} ms`:''].filter(Boolean).join(' · ');
 const tgDetail=tg.ok?(tgMeta||'连接正常'):(res.error||tg.error||'代理未打通或无法连接 Telegram');
 const ghMeta=gh?[gh.via?`通道：${gh.via}`:'',gh.latency_ms!=null?`${gh.latency_ms} ms`:''].filter(Boolean).join(' · '):'';
 const ghDetail=gh?(gh.ok?(ghMeta||'连接正常'):(gh.error||'无法访问 GitHub')):'';
 const tlsWarn=String(res.tls_warning||tg.tls_warning||'').trim();
 const ghFailed=Boolean(gh&&!gh.ok);
 const hasWarn=Boolean(tg.ok&&(tlsWarn||res.fallback_from_direct||tg.fallback_from_direct||ghFailed));
 const boxCls='proxy-check-box'+(!tg.ok?' is-error':hasWarn?' is-warn':'');
 const tlsWarnHtml=(tg.ok&&tlsWarn)?`<div class="proxy-tls-note" role="note">证书复核提示：${esc(tlsWarn)}</div>`:'';
 const detectedHtml=(!tg.ok&&res.detected_proxy)?`<div class="small-note">检测到本机活跃代理 <code>${esc(res.detected_proxy)}</code>，可清空网页版代理字段启用自动探测，或在全局设置勾选「跳过执行前网络代理预检」。</div>`:'';
 const fallbackHint=(tg.ok&&(res.fallback_from_direct||tg.fallback_from_direct))?'<div class="small-note">提示：当前配置为 direct 但裸直连不通，已自动回退到本机活跃代理；建议清空网页版代理字段以启用自动探测。</div>':'';
 return `<div class="${boxCls}" role="${tg.ok?'status':'alert'}">
  <div class="cloud-diag-item"><span class="status-badge ${tg.ok?'success':'failed'}">${tg.ok?'✓ 畅通':'! 未通'}</span><strong>Telegram 网页版</strong><span class="muted">${esc(tgDetail)}</span></div>
  ${gh?`<div class="cloud-diag-item"><span class="status-badge ${gh.ok?'success':'failed'}">${gh.ok?'✓ 畅通':'! 异常'}</span><strong>GitHub 更新通道</strong><span class="muted">${esc(ghDetail)}</span></div>`:''}
  ${tlsWarnHtml}${fallbackHint}${detectedHtml}
 </div>`;
}
