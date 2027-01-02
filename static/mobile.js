import {
 api,notify,copy,esc,icon,button,flatten,keyOf,option,field,empty,
 statusInfo,badge,resultHint,sendLabel,sendUncertain,methodLabel,conversationLabels,conversationKind,sourceLabels,
 formatTime,isRunnableTodo,isSystemBlocked,getSavedToken,saveToken,consumeHashToken,clearSavedToken,syncLockButton,
 setUnauthorizedHandler,clearAuthImageCache,proxyCheckResultHtml,promoteNotificationsPopover,
} from './core.js';
import {
 extractMessagerRuns,isMessagerSlotActive,messagerRuntimeCardHtml,patchMessagerCountdowns,
 messagerReservationsBarHtml,patchReservationCountdowns,messagerAdjustSlotKey,buildMessagerAdjustDraft,
 validateMessagerAdjustDraft,normalizeSchemeReservation,normalizeWeekdays,
 formatWeekdaysLabel,estimateMessagerCompletion,formatDuration,normalizeHhmmInput,WEEKDAY_OPTIONS,inspectWindowStatusForNow,
 resolveCheckinSchedule,
 messagerAuthBarHtml,messagerAuthModalHtml,messagerAccountAuthInfo,messagerAuthStatusMeta,
 MESSAGER_MIN_INTERVAL,MESSAGER_MAX_INTERVAL,MESSAGER_MAX_TOTAL,MESSAGER_MAX_BATCH,
 MESSAGER_REST_MIN_FLOOR,MESSAGER_MAX_REST_SECONDS,MESSAGER_DEFAULT_REST_MIN,MESSAGER_DEFAULT_REST_MAX,
 MESSAGER_MIN_DELETE_AFTER,
 MESSAGER_MAX_DELETE_AFTER,MESSAGER_DEFAULT_DELETE_AFTER,MESSAGER_CHECKIN_BUFFER_MINUTES,
 MESSAGER_MIN_MAX_PER_MINUTE,MESSAGER_MAX_PER_MINUTE,
} from './messager.js';
import {findCheckinScheduleConflict,windowCheckinGapMinutes} from './automation.js';
import {initTheme,setTheme} from './theme.js';

const VALID_TABS=new Set(['overview','checkin','messager','system']);

const state={
 tab:'overview',
 status:null,
 messager:null,
 automation:null,
 automationDraft:null,
 automationDirty:false,
 netCheck:null,
 netChecking:false,
 logsText:'',
 logsLoaded:false,
 logsLevelLoaded:null,
 logsError:'',
 logLevel:'',
 logLoading:false,
 accountFilter:'',
 statusFilter:'all',
 query:'',
 adjustDrafts:{},
 qrLogin:null,
 checkingUpdate:false,
 applyingUpdate:false,
 applyReqInFlight:false,
 maxUpdatePct:0,
 updateStatus:null,
 authBlockedMsg:'',
 accessDeniedMsg:'',
 last403Toast:'',
 startSheetTask:null,
 qrPollFailCount:0,
 pendingProbeView:false,
 pendingProbeJobId:'',
 pendingProbeResult:null,
 bootId:'',
 bootAppVersion:'',
 reconnectingUntil:0,
 reconnectingDeadline:0,
 reconnectingStartErr:'',
 reconnectingTargetVer:'',
 lastRenderSig:'',
 lastStructSig:'',
 messagerSig:'',
 messagerAuthSyncing:false,
 messagerAuthDetecting:'',
 messagerAuthOpen:false,
 messagerAuthErr:'',
 _lastAuthSheetHtml:'',
};

const main=document.querySelector('#m-main');
const bannerEl=document.querySelector('#m-banner');
const sheet=document.querySelector('#sheet');
const tabbar=document.querySelector('#m-tabbar');

let pollTimer=null;
let qrPollTimer=null;
let lastLoadedAt=0;
let pollInFlight=false;
let pollFailCount=0;
let statusReqSeq=0;
let messagerReqSeq=0;
let qrPollInFlight=false;
let qrPasswordSubmitting=false;
let qrStateEpoch=0;
let qrDismissedPwdErr='';
let sheetOpenSeq=0;
let sheetHistoryPushed=false;
let pendingSheetBacks=0;
let composing=false;
let isPointerDown=false;
let tabReqSeq=0;
let pendingDeferredRender=false;
let pendingDeferredPartial=false;
let pendingBannerRender=false;
const activeActionLocks=new Set();

function isSafeHttpUrl(url){
 return /^https?:\/\//i.test(String(url||'').trim());
}

function hasSelectionIn(root){
 const sel=window.getSelection?.();
 if(!sel||sel.isCollapsed||!root)return false;
 return Boolean((sel.anchorNode&&root.contains(sel.anchorNode))||(sel.focusNode&&root.contains(sel.focusNode)));
}
function isRowSystemBlocked(row){
 return Boolean(row?.system_blocked||isSystemBlocked(row,flatten(state.status)));
}
function isResendRisk(row){
 return Boolean((row?.confirm&&!(row.confirm==='failed'&&row.sent===false))||isRowSystemBlocked(row));
}
function normalizeHmTime(v){
 return normalizeHhmmInput(v);
}

async function fetchMessagerLatest(opts={}){
 const seq=++messagerReqSeq;
 const res=await api('/api/messager?include_local_corpus=0',undefined,opts);
 if(seq!==messagerReqSeq)return null;
 return res;
}

function lockMobileWorkspace(msg){
 statusReqSeq++;
 messagerReqSeq++;
 logReqSeq++;
 authRefreshSeq++;
 tabReqSeq++;
 stopQrPoll();
 qrStateEpoch++;
 qrPasswordSubmitting=false;
 state.qrLogin=null;
 state.qrPrevStatus=undefined;
 state.qrPrevSeq=undefined;
 state.qrPollFailCount=0;
 state.startSheetTask=null;
 clearAuthImageCache();
 if(sheet?.open)closeSheet();
 state.status=null;
 state.messager=null;
 state.automation=null;
 state.automationDraft=null;
 state.automationDirty=false;
 state.netCheck=null;
 state.netChecking=false;
 state.updateStatus=null;
 state.pendingProbeResult=null;
 state.pendingProbeView=false;
 state.pendingProbeJobId='';
 state.accountFilter='';
 state.query='';
 state.logsText='';
 state.logsLoaded=false;
 state.logsLevelLoaded=null;
 state.logsError='';
 state.logLoading=false;
 state.checkingUpdate=false;
 state.applyingUpdate=false;
 state.applyReqInFlight=false;
 state.maxUpdatePct=0;
 state.reconnectingUntil=0;
 state.reconnectingDeadline=0;
 state.reconnectingStartErr='';
 state.reconnectingTargetVer='';
 state.messagerAuthSyncing=false;
 state.messagerAuthDetecting='';
 state.messagerAuthOpen=false;
 state.messagerAuthErr='';
 state.adjustDrafts={};
 state.lastRenderSig='';
 state.lastStructSig='';
 state.messagerSig='';
 state.accessDeniedMsg='';
 state.authBlockedMsg=msg||'需要有效访问令牌，请点击「输入令牌」完成验证';
 pendingDeferredRender=false;
 pendingDeferredPartial=false;
 pendingBannerRender=false;
 setConnectionUi(false,'等待令牌验证');
 renderBanner({force:true});
 render({force:true});
}

async function copyToClipboard(text){
 const val=String(text||'');
 if(!val)return false;
 try{if(navigator.clipboard?.writeText){await navigator.clipboard.writeText(val);return true;}}catch{}
 const ta=document.createElement('textarea');
 ta.value=val;ta.setAttribute('readonly','');
 ta.style.cssText='position:fixed;top:-9999px;left:-9999px;opacity:0;';
 document.body.appendChild(ta);ta.select();
 let ok=false;
 try{ok=document.execCommand('copy');}catch{}
 ta.remove();
 return ok;
}

function messagerAuthAccountName(m=state.messager,s=state.status){
 return String((m?.tasks?.[0]?.account)||(s?.accounts?.[0]?.name)||'').trim();
}

function renderMessagerReservationsOnly(){
 const box=main?.querySelector('#m-messager-reservations');
 if(!box)return;
 if(isPointerDown||hasSelectionIn(box)){pendingDeferredRender=true;return;}
 const s=state.status||{},m=state.messager||{};
 const live=s.messager;
 const runs=extractMessagerRuns(m,live);
 const activeAccounts=new Set(runs.filter(isMessagerSlotActive).map(r=>r.account).filter(Boolean));
 const cleanupBusy=Boolean(live?.cleanup_mode||runs.some(r=>r.cleanup_mode&&isMessagerSlotActive(r)));
 const upcoming=Array.isArray(m.upcoming_reservations)?m.upcoming_reservations:(Array.isArray(live?.upcoming_reservations)?live.upcoming_reservations:[]);
 const zone=s?.automation?.settings?.timezone||'Asia/Hong_Kong';
 const nowMs=(liveServerSeconds(s)||Date.now()/1000)*1000;
 const html=messagerReservationsBarHtml(upcoming,Boolean(s.busy&&!s.scanning),{zone,nowMs,activeAccounts,cleanupBusy});
 box.hidden=!html;
 if(box.dataset.lastHtml!==html){
  if(box.contains(document.activeElement)){pendingDeferredRender=true;return;}
  box.dataset.lastHtml=html;
  box.innerHTML=html;
 }
}

function renderMessagerAuthUi({forceModal=false}={}){
 const m=state.messager;
 const s=state.status;
 const authBusy=Boolean(s?.busy||s?.scanning);
 const box=main?.querySelector('#m-messager-auth');
 if(box&&m){
  if(isPointerDown||hasSelectionIn(box)){
   pendingDeferredRender=true;
  }else{
   const firstAcc=messagerAuthAccountName(m,s);
   const html=messagerAuthBarHtml(m,firstAcc,{compact:true,busy:authBusy,syncing:Boolean(state.messagerAuthSyncing),detectingAcc:state.messagerAuthDetecting||''});
   box.hidden=!html;
   if(box.innerHTML!==html)box.innerHTML=html;
  }
 }
 const presetsBox=main?.querySelector('#m-messager-presets');
 if(state.tab==='messager'&&presetsBox&&m){
  if(isPointerDown||hasSelectionIn(presetsBox)){
   pendingDeferredRender=true;
  }else{
   const live=s?.messager;
   const runs=extractMessagerRuns(m,live);
   const activeAccounts=new Set(runs.filter(isMessagerSlotActive).map(r=>r.account).filter(Boolean));
   const cleanupBusy=Boolean(live?.cleanup_mode||runs.some(r=>r.cleanup_mode&&isMessagerSlotActive(r)));
   const queuedIds=new Set(Array.isArray(live?.queued_ids)?live.queued_ids:[]);
   const zone=s?.automation?.settings?.timezone||'Asia/Hong_Kong';
   const nowMs=(liveServerSeconds(s)||Date.now()/1000)*1000;
   const tasks=Array.isArray(m.tasks)?m.tasks:[];
   const nextPresetsHtml=tasks.map(t=>messagerPresetMobileCard(t,activeAccounts,m.today_task_counts||{},queuedIds,zone,nowMs,cleanupBusy)).join('');
   if(presetsBox.innerHTML!==nextPresetsHtml)presetsBox.innerHTML=nextPresetsHtml;
  }
 }
 if(sheet?.open&&state.messagerAuthOpen&&m){
  if(!forceModal&&sheet.querySelector('#messager-auth-import-form[data-submitting="1"]'))return;
  const sheetHtml=messagerAuthModalHtml(m,{closeAction:'close-sheet',busy:authBusy,syncing:Boolean(state.messagerAuthSyncing),detectingAcc:state.messagerAuthDetecting||'',error:state.messagerAuthErr||''});
  if(sheetHtml!==state._lastAuthSheetHtml){
   const prevInp=sheet.querySelector('#messager-auth-tokens-input');
   const savedDraft=prevInp?.value||'';
   const savedSelStart=typeof prevInp?.selectionStart==='number'?prevInp.selectionStart:null;
   const savedSelEnd=typeof prevInp?.selectionEnd==='number'?prevInp.selectionEnd:savedSelStart;
   const prevScroll=sheet.scrollTop;
   const focusId=sheet.contains(document.activeElement)?document.activeElement.id:'';
   showSheet(sheetHtml,'自动发言账号授权管理',{preserveDirty:Boolean(savedDraft.trim()),preserveScroll:true});
   state._lastAuthSheetHtml=sheetHtml;
   const nextInp=sheet.querySelector('#messager-auth-tokens-input');
   if(nextInp&&savedDraft)nextInp.value=savedDraft;
   sheet.scrollTop=prevScroll;
   if(focusId==='messager-auth-tokens-input'&&nextInp){
    nextInp.focus({preventScroll:true});
    if(savedSelStart!==null&&nextInp.setSelectionRange){try{nextInp.setSelectionRange(savedSelStart,savedSelEnd??savedSelStart);}catch{}}
   }
   const authErr=sheet.querySelector('#messager-auth-err');
   if(authErr&&!authErr.hidden&&authErr.textContent.trim())authErr.scrollIntoView({block:'nearest'});
  }
 }
}

function applyHashTabFromLocation(){
 const cleanTab=String(location.hash||'').replace(/^#/,'').split(/[?&]/)[0];
 const targetTab=VALID_TABS.has(cleanTab)?cleanTab:'overview';
 state.tab=targetTab;
 return targetTab;
}

function handleMobileHash(){
 const hasTok=Boolean(consumeHashToken());
 applyHashTabFromLocation();
 syncLockButton();
 return hasTok;
}

function syncTabbarUi(){
 if(!tabbar)return;
 tabbar.querySelectorAll('button[data-tab]').forEach(btn=>{
  const on=btn.dataset.tab===state.tab;
  if(on)btn.setAttribute('aria-current','page');
  else btn.removeAttribute('aria-current');
 });
}

function setConnectionUi(online,label){
 const dot=document.querySelector('.connection-dot');
 const text=document.querySelector('#connection');
 const pill=document.querySelector('#m-busy-pill');
 if(dot)dot.classList.toggle('offline',!online);
 if(text)text.textContent=label;
 if(pill){
  const activeMsg=extractMessagerRuns(state.messager,state.status?.messager).some(isMessagerSlotActive);
  const activeRun=Boolean(state.status?.busy||activeMsg);
  pill.hidden=!activeRun;
  if(activeRun){
   pill.textContent=state.status?.busy?'任务执行中':'发言进行中';
  }
 }
}

function setMobileBanner(tone,html){
 bannerEl.className=tone?`m-banner ${tone}`:'m-banner';
 bannerEl.innerHTML=html;
 bannerEl.hidden=false;
}

function renderBanner({force=false}={}){
 if(!bannerEl)return;
 if(!force&&!state.authBlockedMsg&&(isPointerDown||hasSelectionIn(bannerEl))){
  pendingBannerRender=true;
  return;
 }
 pendingBannerRender=false;
 if(state.authBlockedMsg){
  setMobileBanner('is-warn',`<div class="m-banner-text"><strong>工作台已锁定 · 需要访问令牌</strong><span>${esc(state.authBlockedMsg)}</span></div>${button('reopen-token-dialog','输入令牌',{kind:'small primary'})}`);
  return;
 }
 if(state.accessDeniedMsg){
  setMobileBanner('is-error',`<div class="m-banner-text"><strong>当前访问来源受限</strong><span>${esc(state.accessDeniedMsg)}</span></div>${button('refresh','立即刷新',{kind:'small primary'})}`);
  return;
 }
 const s=state.status;
 if(!s){bannerEl.hidden=true;bannerEl.className='m-banner';bannerEl.innerHTML='';return;}
 const job=s.job||{};
 const runs=extractMessagerRuns(state.messager,s.messager);
 const activeRuns=runs.filter(isMessagerSlotActive);
 if(s.busy){
  const progEntries=Object.entries(s.progress||{});
  const modeMap={checkin:'正在执行每日签到',recheck:'正在只读补查',probe:'正在风控体检',scan:'正在扫描会话',qr_login:'正在扫码登录',login:'正在浏览器登录',cloud_export:'正在导出迁移包',cloud_diagnose:'正在环境自检',messager_probe:'校验发言目标权限',detect_uid:'识别账号 UID'};
  const title=modeMap[job.mode]||'后台任务进行中';
  const progBits=progEntries.map(([acc,item])=>`${acc}：${item.name?`${item.name} · `:''}${item.stage||''}`.trim()).filter(Boolean);
  const sub=progBits.length?progBits.slice(0,2).join('；')+(progBits.length>2?` 等 ${progBits.length} 个账号`:''):(job?.status==='queued'?'准备执行':job?.status==='cancelling'?'正在停止并释放浏览器':(s.activity||'处理中'));
  const cancelling=job?.status==='cancelling';
  setMobileBanner('is-running',`<div class="m-banner-text"><strong>${esc(title)}</strong><span>${esc(sub)}</span></div>${button('cancel-job',cancelling?'停止中':'取消',{kind:'small danger',disabled:cancelling})}`);
  return;
 }
 if(activeRuns.length){
  const first=activeRuns[0];
  const sent=Number(first.sent_count||0),tot=Math.max(1,Number(first.total_count||1));
  const stopTag=first.hard_stop_time?` · ${first.hard_stop_time} 停`:'';
  const parallelRisk=runs.find(r=>String(r?.status||'')==='halted_risk');
  const riskHint=parallelRisk?` · ⚠ ${parallelRisk.account||''}触发风控已熔断`:'';
  const allPaused=activeRuns.every(r=>r.status==='paused');
  setMobileBanner(allPaused?'is-warn':'is-running',`<div class="m-banner-text"><strong>${allPaused?'群聊发言已暂停':'群聊发言进行中'}（${activeRuns.length} 路）</strong><span>${esc(first.account)} → ${esc(first.target_name||first.chat)} · ${sent}/${tot}${esc(stopTag)}${esc(riskHint)}</span></div>${button('go-tab','查看',{kind:'small',extra:'data-tab="messager"'})}`);
  return;
 }
 const updProg=(state.updateStatus||s.update_status)?.progress;
 const reconnecting=state.reconnectingUntil>Date.now()||['restarting','swapping','deferred_swap'].includes(String(updProg?.phase||''));
 if(state.applyingUpdate||updProg?.in_progress||reconnecting){
  const rawPct=Number(updProg?.percent);
  const curPct=reconnecting?100:Math.round(Math.max(5,Math.min(100,Number.isFinite(rawPct)&&rawPct>0?rawPct:5)));
  state.maxUpdatePct=Math.max(state.maxUpdatePct||0,curPct);
  const title=reconnecting?'正在重启并启用新版本':`正在下载并更新系统 (${state.maxUpdatePct}%)`;
  const sub=reconnecting?(updProg?.phase_text||'服务重启中，页面将自动重连…'):(updProg?.phase_text||'处理中…');
  setMobileBanner('is-running',`<div class="m-banner-text"><strong>${esc(title)}</strong><span>${esc(sub)}</span></div>${!reconnecting&&updProg?.cancellable?button('cancel-update',updProg?.cancelling?'正在取消…':'取消',{kind:'small danger',disabled:Boolean(updProg?.cancelling)}):''}`);
  return;
 }
 if(s.cfg_error){
  setMobileBanner('is-error',`<div class="m-banner-text"><strong>配置文件存在异常</strong><span>${esc(s.cfg_error)}</span></div>${button('go-tab','检查系统',{kind:'small',extra:'data-tab="system"'})}`);
  return;
 }
 if(!s.busy&&job.status==='failed'&&job.error){
  setMobileBanner('is-error',`<div class="m-banner-text"><strong>上次后台任务执行失败</strong><span>${esc(job.error)}</span></div>${button('go-tab','查看日志',{kind:'small',extra:'data-tab="system"'})}`);
  return;
 }
 if(!activeRuns.length){
  const riskRun=runs.find(r=>String(r?.status||'')==='halted_risk')
   ||runs.find(r=>['interrupted','failed'].includes(String(r?.status||'')));
  if(riskRun){
   const rTitle=riskRun.status==='halted_risk'?'群聊发言触发风控熔断':riskRun.status==='interrupted'?'群聊发言中断待核对':'群聊发言异常停止';
   setMobileBanner('is-error',`<div class="m-banner-text"><strong>${esc(rTitle)}</strong><span>${esc(riskRun.risk_error||riskRun.stop_reason||riskRun.phase||'请前往发言页核对已发内容')}</span></div>${button('go-tab','前往处理',{kind:'small',extra:'data-tab="messager"'})}`);
   return;
  }
 }
 const draftWarnRows=flatten(s).filter(r=>r.enabled!==false&&r.account_enabled!==false&&r.draft_warning);
 if(draftWarnRows.length){
  setMobileBanner('is-warn',`<div class="m-banner-text"><strong>${draftWarnRows.length} 份原草稿恢复待核对</strong><span>${esc(draftWarnRows[0].name||draftWarnRows[0].chat)} 等会话草稿已保留备份</span></div>${button('filter-checkin','查看异常',{kind:'small',extra:'data-filter="attention"'})}`);
  return;
 }
 if(s.notification?.ok===false){
  setMobileBanner('is-warn',`<div class="m-banner-text"><strong>最近微信推送未完成</strong><span>${esc(s.notification.error||'请检查 Server酱 配置或网络')}</span></div>${button('go-tab','检查推送',{kind:'small',extra:'data-tab="system"'})}`);
  return;
 }
 state.maxUpdatePct=0;
 bannerEl.hidden=true;
 bannerEl.className='m-banner';
 bannerEl.innerHTML='';
}

function unwindSheetHistory(){
 if(!sheetHistoryPushed)return;
 sheetHistoryPushed=false;
 if(history.state?.mSheet){
  pendingSheetBacks++;
  try{
   history.back();
  }catch{
   pendingSheetBacks=Math.max(0,pendingSheetBacks-1);
   try{history.replaceState(null,'',location.href);}catch{}
  }
 }
}

function showSheet(html,label='操作面板',{preserveDirty=false,preserveScroll=false}={}){
 if(!sheet)return;
 sheetOpenSeq++;
 if(!preserveDirty)sheetFormDirty=false;
 sheet.setAttribute('aria-label',label);
 sheet.style.transform='';
 sheet.style.transition='';
 sheet.innerHTML=`<div class="m-sheet-grab" aria-hidden="true"></div>${html}`;
 if(!sheet.open){
  if(!sheetHistoryPushed&&pendingSheetBacks===0&&!history.state?.mSheet){
   try{history.pushState({mSheet:true},'',location.href);sheetHistoryPushed=true;}catch{}
  }
  sheet.showModal();
  promoteNotificationsPopover();
 }
 if(!preserveScroll)sheet.scrollTop=0;
}

function closeSheet(){
 stopQrPoll();
 if(sheet?.open){
  sheet.close();
 }else{
  unwindSheetHistory();
 }
}

function closeSheetIf(seq){
 if(sheet?.open&&sheetOpenSeq===seq)closeSheet();
}

function isUserEditingInMain(){
 if(main?.querySelector('form[data-submitting="1"]'))return true;
 const el=document.activeElement;
 if(!el||!main?.contains(el))return false;
 if(el.tagName==='INPUT'){
  const t=String(el.type||'text').toLowerCase();
  if(['checkbox','radio','button','submit','reset'].includes(t))return false;
  return true;
 }
 return ['TEXTAREA','SELECT'].includes(el.tagName);
}

function overviewView(){
 const s=state.status;
 if(!s)return empty('正在加载概览数据…');
 const rows=flatten(s);
 const enabledRows=rows.filter(r=>r.enabled!==false&&r.account_enabled!==false);
 const okCount=enabledRows.filter(r=>r.confirm==='success').length;
 const todoRows=rows.filter(r=>isRunnableTodo(r,rows));
 const issueRows=enabledRows.filter(r=>r.confirm==='failed'||r.confirm==='unconfirmed'||r.draft_warning);
 const accs=s.accounts||[];
 const onlineAccs=accs.filter(a=>a.status==='上次已登录').length;
 const pct=enabledRows.length?Math.round(okCount*100/enabledRows.length):0;
 const busy=Boolean(s.busy);

 const runs=extractMessagerRuns(state.messager,s.messager);
 const activeRuns=runs.filter(isMessagerSlotActive);
 const activeAccSet=new Set((Array.isArray(s.messager?.active_accounts)&&s.messager.active_accounts.length?s.messager.active_accounts:activeRuns.map(r=>r.account)).filter(Boolean));
 const queuedIdSet=new Set(Array.isArray(s.messager?.queued_ids)?s.messager.queued_ids:[]);
 const upResList=Array.isArray(state.messager?.upcoming_reservations)?state.messager.upcoming_reservations:(Array.isArray(s.messager?.upcoming_reservations)?s.messager.upcoming_reservations:[]);
 const todayCounts=state.messager?.today_task_counts||{};
 const linkedTasks=(state.messager?.tasks||[]).filter(t=>{
  if(!t.join_checkin||t.reservation?.enabled)return false;
  if(activeAccSet.has(t.account)||queuedIdSet.has(t.id))return false;
  const taskResList=upResList.filter(u=>u.task_id===t.id);
  if(taskResList.length&&!taskResList.some(u=>u.active_now))return false;
  const accObj=accs.find(a=>a.name===t.account);
  if(accObj&&accObj.enabled===false)return false;
  const accAuth=messagerAccountAuthInfo(state.messager,t.account);
  if(accAuth.available&&!accAuth.authorized&&accAuth.status!=='uid_unknown')return false;
  return (Number(t.total_count||0)-Number(todayCounts[t.id]||0))>0;
 });
 const recheckableCount=rows.filter(r=>r.enabled!==false&&r.account_enabled!==false&&r.confirm!=='success'&&r.can_recheck).length;

 const kpiHtml=`<section class="m-kpi-grid" aria-label="今日总览指标">
  <button type="button" class="m-kpi is-ok" data-action="filter-checkin" data-filter="success">
   <span class="m-kpi-label">今日已完成</span>
   <strong class="m-kpi-val">${okCount}<small>/${enabledRows.length}</small></strong>
   <span class="m-kpi-hint">达标率 ${pct}% · 点按筛选</span>
  </button>
  <button type="button" class="m-kpi ${todoRows.length?'is-warn':''}" data-action="filter-checkin" data-filter="todo">
   <span class="m-kpi-label">待签 / 待核</span>
   <strong class="m-kpi-val">${todoRows.length}</strong>
   <span class="m-kpi-hint">剩余需执行会话</span>
  </button>
  <button type="button" class="m-kpi ${issueRows.length?'is-bad':''}" data-action="filter-checkin" data-filter="attention">
   <span class="m-kpi-label">异常待排查</span>
   <strong class="m-kpi-val">${issueRows.length}</strong>
   <span class="m-kpi-hint">失败或未确认回执</span>
  </button>
  <div class="m-kpi is-static">
   <span class="m-kpi-label">在线账号</span>
   <strong class="m-kpi-val">${onlineAccs}<small>/${accs.length}</small></strong>
   <span class="m-kpi-hint">${accs.length?'上次已登录会话':'尚未配置账号'}</span>
  </div>
 </section>`;

 const quickHtml=`<section class="m-card">
  <div class="m-card-head"><div><div class="eyebrow">一键远程调度</div><h2>快捷执行操作</h2></div><span class="small-note mono">${esc(s.today||'')}</span></div>
  <div class="m-quick-actions">
   ${button('run-todo',todoRows.length?`运行待办签到 (${todoRows.length})`:'今日已全部完成',{primary:todoRows.length>0,iconName:todoRows.length?'play':'check',disabled:busy||!accs.length||!todoRows.length})}
   ${button('recheck-all','全部只读补查',{iconName:'refresh',disabled:busy||!accs.length||!recheckableCount})}
   ${linkedTasks.length?button('run-checkin-messager',`执行签到联动发言 (${linkedTasks.length})`,{kind:'m-span-2',iconName:'send',disabled:busy}):''}
  </div>
 </section>`;

 const activeMsgHtml=activeRuns.length?`<section class="m-card">
  <div class="m-card-head"><div><div class="eyebrow">发言任务实时简报</div><h2>正在发送（${activeRuns.length} 个账号）</h2></div>${button('go-tab','前往管理',{kind:'small',extra:'data-tab="messager"'})}</div>
  <div class="m-list">${activeRuns.map(r=>{
   const sent=Number(r.sent_count||0),tot=Math.max(1,Number(r.total_count||1));
   const pctR=Math.min(100,Math.round(sent*100/tot));
   const stopStr=String(r.hard_stop_time||r.stop_time||'').trim();
   return `<div class="m-row-card">
    <div class="m-row-top">
     <div class="m-row-main"><div class="m-row-title">${esc(r.account)} → ${esc(r.target_name||r.chat)}</div><div class="m-row-meta">${esc(r.phase||'运行中')}${stopStr?` · ${esc(stopStr)} 停`:''}</div></div>
     <strong class="mono">${sent}/${tot}</strong>
    </div>
    <div class="messager-progress-track"><span class="messager-progress-fill" style="width:${pctR}%"></span></div>
   </div>`;
  }).join('')}</div>
 </section>`:'';

 const accHtml=`<section class="m-card">
  <div class="m-card-head"><div><div class="eyebrow">账号与登录状态</div><h2>已配置账号（${accs.length}）</h2></div></div>
  ${accs.length?`<div class="m-list">${accs.map(a=>{
   const loggedIn=a.status==='上次已登录';
   const accDisabled=a.enabled===false;
   const accRows=rows.filter(r=>r.account===a.name);
   const totalG=(a.groups||[]).filter(g=>g.enabled!==false).length;
   const okG=(a.groups||[]).filter(g=>g.enabled!==false&&g.confirm==='success').length;
   const todoG=accRows.filter(r=>isRunnableTodo(r,rows)).length;
   return `<article class="m-row-card${accDisabled?' is-disabled-row':''}">
    <div class="m-row-top">
     <div class="m-row-main">
      <div class="m-row-title">${esc(a.name)}${accDisabled?' <span class="tag tag-muted">已停用</span>':''}</div>
      <div class="m-row-meta"><span>今日 ${okG}/${totalG} 已成${todoG>0?` · 待办 ${todoG}`:''}</span></div>
     </div>
     <span class="status-badge ${loggedIn?'success':'unconfirmed'}">${esc(a.status||'未登录')}</span>
    </div>
    ${a.last_error?`<div class="m-row-error">${esc(a.last_error)}</div>`:''}
    <div class="m-row-actions">
     <div class="actions">
      ${button('run-account','签到此号',{kind:'small',iconName:'play',disabled:busy||accDisabled||!todoG,extra:`data-account="${esc(a.name)}"`})}
      ${button('probe-account','只读体检',{kind:'small',iconName:'shield',disabled:busy,extra:`data-account="${esc(a.name)}"`})}
     </div>
     ${button('qr-login',loggedIn?'扫码重登':'扫码登录',{kind:'small',primary:!loggedIn,disabled:busy,extra:`data-account="${esc(a.name)}"`})}
    </div>
   </article>`;
  }).join('')}</div>`:(s.cfg_error?empty('配置文件读取失败','当前配置存在格式或校验错误，请检查桌面端配置或日志。'):empty('尚未配置账号','请先在桌面端工作台「账号与规则」中添加账号。'))}
 </section>`;

 return kpiHtml+quickHtml+activeMsgHtml+accHtml;
}

function checkinListHtml(){
 const s=state.status;
 if(!s)return empty('正在加载签到列表…');
 const accNames=(s.accounts||[]).map(a=>a.name).filter(Boolean);
 if(state.accountFilter&&!accNames.includes(state.accountFilter))state.accountFilter='';
 const rows=flatten(s);
 const q=state.query.trim().toLowerCase();
 const busy=Boolean(s.busy);
 const filtered=rows.filter(r=>{
  if(state.accountFilter&&r.account!==state.accountFilter)return false;
  if(state.statusFilter==='todo'&&!isRunnableTodo(r,rows))return false;
  if(state.statusFilter==='attention'&&(r.enabled===false||r.account_enabled===false||(r.confirm!=='failed'&&r.confirm!=='unconfirmed'&&!r.draft_warning)))return false;
  if(state.statusFilter==='success'&&(r.enabled===false||r.account_enabled===false||r.confirm!=='success'))return false;
  if(q){
   const hay=[r.name,r.chat,r.account,r.topic,r.share_group].map(x=>String(x||'').toLowerCase()).join(' ');
   if(!hay.includes(q))return false;
  }
  return true;
 });
 return filtered.length
  ?`<section class="m-list" aria-label="签到会话列表">${filtered.map(r=>{
    const rk=keyOf(r);
    const hint=resultHint(r);
    const runnable=r.enabled!==false&&r.account_enabled!==false;
    const canRecheck=Boolean(runnable&&r.confirm!=='success'&&r.can_recheck);
    const kindCode=conversationKind(r);
    const kindText=conversationLabels[kindCode]||kindCode;
    return `<article class="m-row-card${runnable?'':' is-disabled-row'}" data-chat-key="${esc(rk)}">
     <div class="m-row-top">
      <div class="m-row-main">
       <div class="m-row-title">${esc(r.name||r.chat)}${r.topic?` · ${esc(r.topic)}`:''}</div>
       <div class="m-row-meta"><span class="tag">${esc(r.account)}</span><span>${esc(methodLabel(r))}</span><span>${esc(kindText)}</span>${runnable?'':'<span class="tag tag-muted">已停用</span>'}</div>
      </div>
      ${badge(r)}
     </div>
     ${hint?`<div class="m-row-hint">${esc(hint)}</div>`:''}
     <div class="m-row-actions">
      ${button('inspect-chat','详情与证据',{kind:'small ghost',extra:`data-key="${esc(rk)}"`})}
      <div class="actions">
       ${button('recheck-chat','补查',{kind:'small',iconName:'refresh',disabled:busy||!canRecheck,extra:`data-key="${esc(rk)}"`})}
       ${button('run-chat',sendLabel(r),{kind:'small',primary:r.confirm!=='success',iconName:'play',disabled:busy||!runnable,extra:`data-key="${esc(rk)}"`})}
      </div>
     </div>
    </article>`;
   }).join('')}</section>`
  :empty('没有匹配的会话','尝试切换上方状态筛选或清空搜索关键词。');
}

function checkinView(){
 const s=state.status;
 if(!s)return empty('正在加载签到列表…');
 const accs=(s.accounts||[]).map(a=>a.name).filter(Boolean);
 if(state.accountFilter&&accs.length&&!accs.includes(state.accountFilter))state.accountFilter='';
 const segItems=[
  ['all','全部'],
  ['todo','待办'],
  ['attention','异常'],
  ['success','已成'],
 ];

 const filterHtml=`<section class="m-card">
  <div class="m-filter-bar">
   <div class="m-filter-row">
    <select id="m-account-filter" aria-label="按账号筛选">
     ${option('',`全部账号 (${accs.length})`,state.accountFilter)}
     ${accs.map(n=>option(n,n,state.accountFilter)).join('')}
    </select>
    <input id="m-checkin-query" type="search" value="${esc(state.query)}" placeholder="搜索群名、ID 或话题…" aria-label="搜索会话">
   </div>
   <div class="m-seg" role="group" aria-label="状态筛选">
    ${segItems.map(([k,lbl])=>`<button type="button" data-action="set-status-filter" data-filter="${k}" aria-pressed="${state.statusFilter===k?'true':'false'}">${lbl}</button>`).join('')}
   </div>
  </div>
 </section>`;

 return `${filterHtml}<div id="m-checkin-list">${checkinListHtml()}</div>`;
}

function messagerPresetMobileCard(t,activeAccounts,todayTaskCounts,queuedIds,zone,nowMs,cleanupBusy=false){
 const busyGlobal=Boolean(state.status?.busy&&!state.status?.scanning);
 const scanAcc=state.status?.scanning?(state.status?.job?.scan_account||''):'';
 const accBusy=activeAccounts.has(t.account)||Boolean(scanAcc&&scanAcc===t.account);
 const cardBusy=busyGlobal||cleanupBusy||accBusy;
 const resCfg=normalizeSchemeReservation(t.reservation);
 const resEnabled=resCfg.enabled;
 const taskStop=String(t.stop_time||resCfg.stop_time||'').trim();
 const sentToday=Number((todayTaskCounts||{})[t.id]||0);
 const tot=Number(t.total_count||0);
 const remToday=Math.max(0,tot-sentToday);
 const isQueued=queuedIds.has(t.id);
 const etaObj=estimateMessagerCompletion(t,{nowMs,zone});
 const etaText=`预计耗时 ${formatDuration(etaObj.totalSeconds)}${etaObj.clockText?` · ${etaObj.clockText} 完成`:''}`;
 const resBadge=resEnabled
  ?(resCfg.schedule_mode==='weekly'
    ?`${formatWeekdaysLabel(resCfg.weekdays)} ${resCfg.start_time}–${resCfg.end_time}`
    :resCfg.schedule_mode==='daily'
     ?`每日 ${resCfg.start_time}–${resCfg.end_time}`
     :`单次 ${resCfg.start_time}–${resCfg.end_time}`)
  :'';
 const accAuth=messagerAccountAuthInfo(state.messager,t.account);
 const authBadTag=(accAuth.available&&!accAuth.authorized&&accAuth.status!=='uid_unknown')
  ?`<span class="tag tag-auth-${accAuth.status==='not_logged_in'?'pending':'failed'}">${esc(messagerAuthStatusMeta(accAuth).label)}</span>`:'';
 const wins=t.windows_enabled&&Array.isArray(t.windows)&&t.windows.length?t.windows:[];
 const winSummaryHtml=wins.length
  ?`<p class="small-note">子时段：${wins.map(w=>`${esc(w.start_time)}–${esc(w.end_time)} (${Number(w.count||0)}条${Number(w.min_count||0)>0?`·≥${Number(w.min_count)}条`:''})`).join('，')}</p>`
  :'';
 return `<article class="messager-preset-card" data-preset-id="${esc(t.id)}">
  <div class="messager-preset-head">
   <h3>${esc(t.name||t.title||t.chat)}</h3>
   <div class="messager-preset-tags">
    ${authBadTag}
    ${resEnabled?`<span class="tag tag-selected">${esc(resBadge)}</span>`:''}
    ${Number(t.max_per_minute||0)>0?`<span class="tag tag-selected">≤${Number(t.max_per_minute)} 条/分</span>`:''}
    ${taskStop?`<span class="tag">${esc(taskStop)} 停止</span>`:''}
    ${t.join_checkin?'<span class="tag tag-checkin">已入签到</span>':''}
    ${isQueued?'<span class="tag">排队中</span>':''}
   </div>
  </div>
  <p class="small-note">${esc(t.account)} → ${esc(t.title||t.chat)}${t.topic?` (${esc(t.topic)})`:''}</p>
  <p class="small-note">目标 ${tot} 条${sentToday>0?`（今日已发 ${sentToday} · 余 ${remToday}）`:''} · 每批 ${Number(t.batch_size||10)} 条 · 句间 ${t.interval_min_seconds}–${t.interval_max_seconds}s${Number(t.max_per_minute||0)>0?` · ≤${Number(t.max_per_minute)}条/分`:''}${t.delete_after_enabled?` · ${formatDuration(t.delete_after_seconds||MESSAGER_DEFAULT_DELETE_AFTER)}后删`:''}</p>
  ${winSummaryHtml}
  <p class="small-note messager-eta-line">${esc(etaText)}</p>
  <div class="actions">
   ${button('m-start-preset','立即启动',{kind:'small',primary:true,iconName:'play',disabled:cardBusy,extra:`data-id="${esc(t.id)}"`})}
   ${button('m-edit-preset','快捷编辑',{kind:'small',disabled:cardBusy,extra:`data-id="${esc(t.id)}"`})}
   ${button('messager-preset-reserve',resEnabled?'调整预约':'预约执行',{kind:'small',iconName:'clock',disabled:cardBusy,extra:`data-id="${esc(t.id)}"`})}
   ${resEnabled?button('messager-preset-cancel-reserve','取消预约',{kind:'small ghost',disabled:cardBusy,extra:`data-id="${esc(t.id)}"`}):''}
   ${button('toggle-messager-checkin',t.join_checkin?'移出签到':'加入签到',{kind:'small ghost',disabled:cardBusy,extra:`data-id="${esc(t.id)}"`})}
  </div>
 </article>`;
}

function pruneMobileAdjustDrafts(runs){
 const pausedMap=new Map();
 (runs||[]).forEach(r=>{
  if(r&&r.status==='paused')pausedMap.set(messagerAdjustSlotKey(r),String(r.run_id||''));
 });
 Object.keys(state.adjustDrafts||{}).forEach(k=>{
  if(!pausedMap.has(k)||pausedMap.get(k)!==String(state.adjustDrafts[k]?.run_id||'')){
   delete state.adjustDrafts[k];
  }
 });
}

function liveServerSeconds(s){
 if(!s?.server_time)return undefined;
 const base=Number(s.server_time);
 if(!Number.isFinite(base))return undefined;
 return base+(lastLoadedAt?Math.max(0,(Date.now()-lastLoadedAt)/1000):0);
}

function renderMessagerRuntimeHtml(){
 const s=state.status,m=state.messager;
 const live=s?.messager;
 const runs=extractMessagerRuns(m,live);
 if(!runs.length)return '';
 pruneMobileAdjustDrafts(runs);
 const zone=s?.automation?.settings?.timezone||'Asia/Hong_Kong';
 const maxTotal=Number(m?.guardrails?.max_total_count)||MESSAGER_MAX_TOTAL;
 const corpusFiles=Array.isArray(m?.corpus_files)?m.corpus_files:[];
 const html=messagerRuntimeCardHtml(runs,zone,liveServerSeconds(s),{adjustDrafts:state.adjustDrafts,corpusFiles,visibleOk:false,maxTotal,singleSlotControls:false});
 if(runs.length===1&&isMessagerSlotActive(runs[0])){
  const r=runs[0];
  const isPaused=r.status==='paused';
  const isStopping=r.status==='stopping';
  const pauseReq=Boolean(!isPaused&&!isStopping&&r.pause_requested);
  const canPause=Boolean(!r.cleanup_mode&&!r.sending_finished);
  const busyGlobal=Boolean(s?.busy&&!s?.scanning);
  const accAttr=`${r.account?` data-account="${esc(r.account)}"`:''}${r.run_id?` data-run-id="${esc(r.run_id)}"`:''}`;
  const ctrls=!canPause
   ?''
   :(isPaused
    ?button('resume-messager','继续发言',{kind:'small',primary:true,iconName:'play',disabled:busyGlobal,extra:accAttr})
    :pauseReq
     ?`${button('pause-messager','正在暂停…',{kind:'small',disabled:true,extra:accAttr})}${button('resume-messager','继续',{kind:'small',primary:true,iconName:'play',disabled:busyGlobal,extra:accAttr})}`
     :button('pause-messager','暂停发言',{kind:'small',disabled:isStopping||busyGlobal,extra:accAttr}));
  return `${html}<div class="m-row-actions">${ctrls}${button('stop-messager','停止发言',{kind:'small danger',iconName:'stop',disabled:isStopping,extra:accAttr})}</div>`;
 }
 return html;
}

function messagerView(){
 if(!state.messager&&!state.status?.messager)return empty('正在读取群聊发言方案…');
 const m=state.messager||{};
 const s=state.status||{};
 const live=s.messager;
 const runs=extractMessagerRuns(m,live);
 const activeAccounts=new Set(runs.filter(isMessagerSlotActive).map(r=>r.account).filter(Boolean));
 const cleanupBusy=Boolean(live?.cleanup_mode||runs.some(r=>r.cleanup_mode&&isMessagerSlotActive(r)));
 const zone=s?.automation?.settings?.timezone||'Asia/Hong_Kong';
 const liveSec=liveServerSeconds(s);
 const nowMs=liveSec?liveSec*1000:Date.now();

 const rtHtml=renderMessagerRuntimeHtml();
 const upcoming=Array.isArray(m.upcoming_reservations)?m.upcoming_reservations:(Array.isArray(live?.upcoming_reservations)?live.upcoming_reservations:[]);
 const resBarHtml=messagerReservationsBarHtml(upcoming,Boolean(s.busy&&!s.scanning),{zone,nowMs,activeAccounts,cleanupBusy});
 const tasks=Array.isArray(m.tasks)?m.tasks:[];
 const queuedIds=new Set(Array.isArray(live?.queued_ids)?live.queued_ids:[]);
 const firstAcc=messagerAuthAccountName(m,s);
 const authBarHtml=messagerAuthBarHtml(m,firstAcc,{compact:true,busy:Boolean(s.busy||s.scanning),syncing:Boolean(state.messagerAuthSyncing),detectingAcc:state.messagerAuthDetecting||''});

 return `
  <section id="m-messager-auth" class="m-card messager-auth-bar messager-auth-mobile" ${authBarHtml?'':'hidden'}>${authBarHtml}</section>
  <section id="m-messager-runtime" class="m-card messager-runtime-card" ${rtHtml?'':'hidden'}>${rtHtml}</section>
  <section id="m-messager-reservations" class="m-card messager-reservations-bar" ${resBarHtml?'':'hidden'}>${resBarHtml}</section>
  <section class="m-card">
   <div class="m-card-head">
    <div><div class="eyebrow">群聊定量发言遥控</div><h2>已保存方案（${tasks.length}）</h2></div>
    ${button('refresh-messager','刷新',{kind:'small ghost',iconName:'refresh'})}
   </div>
   ${tasks.length
    ?`<div id="m-messager-presets" class="messager-preset-grid">${tasks.map(t=>messagerPresetMobileCard(t,activeAccounts,m.today_task_counts||{},queuedIds,zone,nowMs,cleanupBusy)).join('')}</div>`
    :empty('暂无已保存发言方案','请在桌面工作台创建并保存发言方案，保存后可在此随时远程启动、调整参数、设置停止时间与预约。')}
  </section>`;
}

function syncMobileAutomationDirty(){
 const a=state.automation,d=state.automationDraft;
 if(!a||!d){state.automationDirty=false;syncMobileAutomationUi();return;}
 const dirty=(
  Boolean(d.enabled)!==Boolean(a.settings?.enabled)||
  normalizeHmTime(d.time)!==normalizeHmTime(a.settings?.time||'09:00')||
  Boolean(d.notiEnabled)!==Boolean(a.notifications?.enabled)||
  Boolean(d.notiIssues)!==Boolean(a.notifications?.only_on_issues)
 );
 state.automationDirty=dirty;
 syncMobileAutomationUi();
}

function syncMobileAutomationUi(){
 if(state.tab!=='system'||!main)return;
 const a=state.automation;
 const sch=a?.settings||{};
 const tag=main.querySelector('#m-automation-tag');
 if(tag)tag.textContent=`${sch.timezone||'Asia/Hong_Kong'}${state.automationDirty?' · 未保存':''}`;
 const testBtn=main.querySelector('[data-action="test-notification"]');
 if(testBtn)testBtn.disabled=Boolean(state.automationDirty||!a?.key?.configured);
 const resetBtn=main.querySelector('[data-action="reset-automation-draft"]');
 if(resetBtn){resetBtn.hidden=!state.automationDirty;resetBtn.disabled=!state.automationDirty;}
}

function systemUpdateCardInnerHtml(){
 const a=state.automation;
 const s=state.status;
 const upd=state.updateStatus||a?.update_status||s?.update_status||{};
 const prog=upd.progress||{};
 const serviceBusy=Boolean(s?.busy||extractMessagerRuns(state.messager,s?.messager).some(isMessagerSlotActive));
 const canRestart=upd.can_self_restart!==false;
 const appWritable=upd.app_writable!==false;
 const hasReleaseAssets=Boolean(upd.asset_url&&upd.sha256_url);
 const swapRes=String(upd.last_swap_result||'');
 const swapErr=String(upd.last_swap_error||upd.last_error||'');
 const isReconnectingNow=state.reconnectingUntil>Date.now();
 const isUpdateBusy=Boolean(state.applyingUpdate||prog.in_progress||isReconnectingNow);
 if(!isUpdateBusy)state.maxUpdatePct=0;
 return `<div class="m-card-head"><div><div class="eyebrow">网络连通性与版本升级</div><h2>服务自检与更新</h2></div><span class="tag mono">v${esc(s?.version||upd.current_version||'?')}</span></div>
  <div class="actions">
   ${button('test-proxy',state.netChecking?'正在检测…':'网络与代理体检',{kind:'small',iconName:'globe',disabled:state.netChecking})}
   ${button('check-update',state.checkingUpdate?'检查中…':'检查版本更新',{kind:'small',iconName:'refresh',disabled:state.checkingUpdate||isUpdateBusy})}
  </div>
  ${state.netCheck?proxyCheckResultHtml(state.netCheck):''}
  ${swapErr&&!isUpdateBusy?`<div class="dialog-error update-error-box ${swapRes==='succeeded_with_warning'?'is-warn':''}" role="alert">${esc(swapErr)}</div>`:''}
  ${isUpdateBusy?(()=>{
   const reconnecting=isReconnectingNow||['restarting','swapping','deferred_swap'].includes(String(prog.phase||''));
   const rawPct=Number(prog.percent);
   const curPct=reconnecting?100:Math.round(Math.max(5,Math.min(100,Number.isFinite(rawPct)&&rawPct>0?rawPct:5)));
   const showPct=Math.max(state.maxUpdatePct||0,curPct);
   return `<div class="update-progress-box">
   <div class="update-progress-head"><strong>${esc(reconnecting?'正在重启并启用新版本，页面将自动重连…':(prog.phase_text||'正在下载并更新…'))}</strong><span class="mono">${showPct}%</span></div>
   <div class="update-progress-track"><span style="width:${showPct}%"></span></div>
   ${(!reconnecting&&prog.cancellable)?`<div class="actions">${button('cancel-update',prog.cancelling?'正在取消…':'取消更新',{kind:'small danger',disabled:Boolean(prog.cancelling)})}</div>`:''}
  </div>`;
  })():(upd.restart_required?`<div class="update-progress-box">
   <div class="update-progress-head"><strong>新版本 v${esc(upd.applied_version||upd.latest_version||'')} 已就绪</strong></div>
   <div class="actions">${button('restart-service','立即平滑重启启用',{kind:'small',primary:true,disabled:!canRestart||serviceBusy||isReconnectingNow})}</div>
   ${canRestart?'':`<p class="small-note">当前嵌入运行环境不支持远程自重启，请在服务器终端手动重启进程后生效。</p>`}
  </div>`:(upd.update_available?`<div class="update-progress-box">
   <div class="update-progress-head"><strong>发现新版本 v${esc(upd.latest_version||'')}</strong>${button('apply-update','下载并重启更新',{kind:'small',primary:true,disabled:state.applyingUpdate||serviceBusy||!appWritable||!hasReleaseAssets})}</div>
   ${!appWritable?`<p class="small-note">当前程序目录只读，无法在线覆盖安装；请手动下载并替换程序目录。</p>`:(!hasReleaseAssets?`<p class="small-note">此版本尚未匹配到完整可下载附件，请前往 GitHub Releases 页手动下载。</p>`:'')}
   ${(!appWritable&&isSafeHttpUrl(upd.asset_url))?`<div class="actions"><a class="btn-link small" href="${esc(upd.asset_url)}" target="_blank" rel="noopener noreferrer">前往下载更新包</a></div>`:''}
   ${((!hasReleaseAssets||!appWritable)&&isSafeHttpUrl(upd.release_url))?`<div class="actions"><a class="btn-link small ghost" href="${esc(upd.release_url)}" target="_blank" rel="noopener noreferrer">前往发行页 ↗</a></div>`:''}
  </div>`:''))}`;
}

function renderSystemUpdateCardOnly(){
 if(state.tab!=='system'||!main)return false;
 const host=main.querySelector('#m-system-update-card');
 if(!host)return false;
 if(isPointerDown||hasSelectionIn(host)){pendingDeferredRender=true;return false;}
 host.innerHTML=systemUpdateCardInnerHtml();
 return true;
}

function formatMobileLogHtml(text){
 const raw=String(text||'');
 if(!raw)return esc('暂无匹配的日志记录');
 return raw.split(/\r?\n/).map(line=>{
  let cls='m-log-line';
  if(/\b(ERROR|CRITICAL|FATAL)\b|Traceback/.test(line))cls+=' is-error';
  else if(/\b(WARNING|WARN)\b/.test(line))cls+=' is-warn';
  return `<span class="${cls}">${esc(line)}</span>`;
 }).join('\n');
}

function systemView(){
 const a=state.automation;
 const s=state.status;
 const sch=a?.settings||{};
 const noti=a?.notifications||{};
 const draft=state.automationDraft||(a?{enabled:Boolean(sch.enabled),time:sch.time||'09:00',notiEnabled:Boolean(noti.enabled),notiIssues:Boolean(noti.only_on_issues)}:null);
 const checkinBusy=Boolean(s?.busy)||state.reconnectingUntil>Date.now();

 const schHtml=`<section class="m-card">
  <div class="m-card-head"><div><div class="eyebrow">自动调度与手机通知</div><h2>定时签到与推送</h2></div><span id="m-automation-tag" class="tag">${esc(sch.timezone||'Asia/Hong_Kong')}${state.automationDirty?' · 未保存':''}</span></div>
  ${a&&draft?`<form id="m-automation-form" class="m-list" novalidate>
   <label class="m-switch-row"><span>启用每日定时签到</span><input id="m-sch-enabled" type="checkbox" ${draft.enabled?'checked':''}></label>
   ${field('每日签到触发时间（HH:MM，支持输入 0930）',`<input id="m-sch-time" class="mono" type="text" inputmode="numeric" maxlength="5" value="${esc(draft.time||'09:00')}" required>`)}
   <label class="m-switch-row"><span>启用 Server酱 推送通知</span><input id="m-noti-enabled" type="checkbox" ${draft.notiEnabled?'checked':''} ${(a.key?.configured||draft.notiEnabled||noti.enabled)?'':'disabled'}></label>
   <label class="m-switch-row"><span>仅存在失败或待确认时推送</span><input id="m-noti-issues" type="checkbox" ${draft.notiIssues?'checked':''} ${(a.key?.configured||draft.notiIssues||noti.only_on_issues)?'':'disabled'}></label>
   ${a.key?.configured?'':`<p class="small-note">${(draft.notiEnabled||noti.enabled)?'当前未检测到有效 SendKey，可先取消勾选并保存，或在桌面端补充密钥。':'尚未配置 SendKey，请在桌面版工作台填写并保存密钥后再启用推送。'}</p>`}
   <div class="actions">
    <button type="submit" class="primary small" ${checkinBusy?'disabled':''}>保存设置</button>
    ${button('reset-automation-draft','放弃修改',{kind:'small ghost',disabled:!state.automationDirty,extra:state.automationDirty?'':'hidden'})}
    ${button('test-notification','测试推送',{kind:'small',disabled:state.automationDirty||!a.key?.configured})}
   </div>
  </form>`:empty('正在读取定时与通知配置…')}
 </section>`;

 const updateHtml=`<section id="m-system-update-card" class="m-card">${systemUpdateCardInnerHtml()}</section>`;

 const logsLevelMatches=state.logsLoaded&&state.logsLevelLoaded===state.logLevel;
 const logDisplayText=logsLevelMatches
  ?(state.logsText||'暂无匹配的日志记录')
  :(state.logsError?`日志加载失败：${state.logsError}（请点击右上角「刷新」重试）`:'正在加载或点击刷新获取日志…');

 const logHtml=`<section class="m-card">
  <div class="m-card-head">
   <div><div class="eyebrow">服务运行日志</div><h2>最近运行日志</h2></div>
   <div class="actions">
    <select id="m-log-level" class="m-log-level-select" aria-label="日志级别">
     ${option('','全部级别',state.logLevel)}
     ${option('INFO','INFO',state.logLevel)}
     ${option('WARNING','WARNING',state.logLevel)}
     ${option('ERROR','ERROR',state.logLevel)}
     ${option('CRITICAL','CRITICAL',state.logLevel)}
    </select>
    ${button('refresh-logs',state.logLoading?'加载中':'刷新',{kind:'small ghost',iconName:'refresh',disabled:state.logLoading})}
   </div>
  </div>
  <pre id="m-log-output" class="m-log-box">${formatMobileLogHtml(logDisplayText)}</pre>
 </section>`;

 const desktopCard=`<section class="m-card">
  <div class="m-card-head"><div><div class="eyebrow">完整桌面配置</div><h2>桌面工作台与多端一致性</h2></div></div>
  <p class="small-note">管理账号规则、上传超大 TXT 语料或导出云端迁移包，可随时切换至桌面工作台（共享同一亮/暗主题配置）。</p>
  <div class="actions"><a class="btn-link" href="/">打开桌面工作台 (/)</a></div>
 </section>`;

 return schHtml+updateHtml+logHtml+desktopCard;
}

function render({force=false}={}){
 if(!main)return;
 syncTabbarUi();
 renderBanner({force});
 if(state.authBlockedMsg&&!state.status){
  main.innerHTML=`<section class="m-card">${empty('工作台已锁定',state.authBlockedMsg)}<div class="actions" style="justify-content:center">${button('reopen-token-dialog','输入访问令牌',{primary:true})}</div></section>`;
  return;
 }
 if(!state.status&&(state.accessDeniedMsg||pollFailCount>0)){
  const title=state.accessDeniedMsg?'访问来源受限':'服务暂未连接';
  const desc=state.accessDeniedMsg||'无法连接到签到服务，请确认控制台已运行且网络通畅后重试。';
  main.innerHTML=`<section class="m-card">${empty(title,desc)}<div class="actions" style="justify-content:center">${button('refresh','立即重试',{primary:true,iconName:'refresh'})}</div></section>`;
  return;
 }
 if(!force&&isUserEditingInMain())return;
 const prevLogBox=state.tab==='system'?main.querySelector('#m-log-output'):null;
 const prevLogScrollTop=prevLogBox?prevLogBox.scrollTop:0;
 const prevLogNearBottom=!prevLogBox||(prevLogBox.scrollHeight-prevLogBox.scrollTop-prevLogBox.clientHeight<=40);
 let html='';
 if(state.tab==='overview')html=overviewView();
 else if(state.tab==='checkin')html=checkinView();
 else if(state.tab==='messager')html=messagerView();
 else if(state.tab==='system')html=systemView();
 main.innerHTML=html;
 if(state.tab==='system'){
  const logBox=main.querySelector('#m-log-output');
  if(logBox){
   if(prevLogNearBottom)logBox.scrollTop=logBox.scrollHeight;
   else logBox.scrollTop=prevLogScrollTop;
  }
 }
}

function renderMessagerRuntimeOnly(){
 if(state.tab!=='messager'||!main)return;
 const box=main.querySelector('#m-messager-runtime');
 if(!box)return;
 if(isPointerDown||hasSelectionIn(box)){pendingDeferredRender=true;return;}
 const runs=extractMessagerRuns(state.messager,state.status?.messager);
 pruneMobileAdjustDrafts(runs);
 const ae=document.activeElement;
 const aeSlot=ae&&box.contains(ae)&&ae.closest('.messager-adjust-box')&&ae.matches('input,select,textarea')
  ?ae.closest('.messager-adjust-box')
  :null;
 const protectedAccounts=new Set();
 runs.forEach(r=>{
  if(r?.status!=='paused'||r?.cleanup_mode)return;
  const acc=String(r?.account||'');
  const sk=messagerAdjustSlotKey(r);
  const slotEditing=Boolean(aeSlot&&((runs.length===1)||(aeSlot.closest('.messager-runtime-slot')?.dataset.runAccount===acc)));
  if(slotEditing||state.adjustDrafts[sk]?.dirty)protectedAccounts.add(acc);
 });
 const rtHtml=renderMessagerRuntimeHtml();
 const syncMobileSlotMeta=(curBox,freshBox)=>{
  if(!curBox||!freshBox)return;
  const curBadge=curBox.querySelector('.messager-runtime-head .status-badge'),freshBadge=freshBox.querySelector('.messager-runtime-head .status-badge');
  if(curBadge&&freshBadge&&curBadge.outerHTML!==freshBadge.outerHTML)curBadge.replaceWith(freshBadge.cloneNode(true));
  const curNum=curBox.querySelector('.messager-progress-num'),freshNum=freshBox.querySelector('.messager-progress-num');
  if(curNum&&freshNum&&curNum.textContent!==freshNum.textContent)curNum.textContent=freshNum.textContent;
  const curPh=curBox.querySelector('.messager-phase-line'),freshPh=freshBox.querySelector('.messager-phase-line');
  if(curPh&&freshPh&&curPh.innerHTML!==freshPh.innerHTML)curPh.innerHTML=freshPh.innerHTML;
  const curTr=curBox.querySelector('.messager-progress-track'),freshTr=freshBox.querySelector('.messager-progress-track');
  if(curTr&&freshTr)curTr.setAttribute('aria-valuenow',freshTr.getAttribute('aria-valuenow')||'0');
  const curFill=curBox.querySelector('.messager-progress-fill'),freshFill=freshBox.querySelector('.messager-progress-fill');
  if(curFill&&freshFill){
   if(curFill.className!==freshFill.className)curFill.className=freshFill.className;
   if(curFill.style.width!==freshFill.style.width)curFill.style.width=freshFill.style.width;
  }
  const curActs=curBox.querySelector(':scope > .m-row-actions'),freshActs=freshBox.querySelector(':scope > .m-row-actions');
  if(curActs&&freshActs&&!curActs.querySelector('[data-lg-loading="1"]')&&curActs.innerHTML!==freshActs.innerHTML)curActs.innerHTML=freshActs.innerHTML;
 };
 const hasSingleSlotDom=!box.querySelector('.messager-runtime-slot')&&Boolean(box.querySelector('.messager-adjust-box'));
 if(protectedAccounts.size>0&&runs.length===1&&hasSingleSlotDom){
  const tpl=document.createElement('template');
  tpl.innerHTML=rtHtml;
  syncMobileSlotMeta(box,tpl.content);
  return;
 }
 if(protectedAccounts.size>0&&runs.length>1){
  const tpl=document.createElement('template');
  tpl.innerHTML=rtHtml;
  const freshHead=tpl.content.querySelector('.messager-multi-head');
  const curHead=box.querySelector('.messager-multi-head');
  if(freshHead&&curHead&&!curHead.isEqualNode(freshHead))curHead.replaceWith(freshHead);
  const freshSlots=[...tpl.content.querySelectorAll('.messager-runtime-slot')];
  const curSlots=[...box.querySelectorAll('.messager-runtime-slot')];
  if(freshSlots.length===curSlots.length&&freshSlots.every((fs,i)=>fs.dataset.runAccount===curSlots[i].dataset.runAccount)){
   runs.forEach((r,idx)=>{
    const acc=String(r?.account||'');
    const curSlot=curSlots[idx];
    const freshSlot=freshSlots[idx];
    if(protectedAccounts.has(acc)){
     syncMobileSlotMeta(curSlot,freshSlot);
     return;
    }
    const wasOpen=Boolean(curSlot.querySelector('.messager-logs')?.open);
    const prevScroll=curSlot.querySelector('.messager-log-list')?.scrollTop||0;
    curSlot.replaceWith(freshSlot);
    if(wasOpen){const d=freshSlot.querySelector('.messager-logs');if(d)d.open=true;}
    const lst=freshSlot.querySelector('.messager-log-list');if(lst&&prevScroll)lst.scrollTop=prevScroll;
   });
   return;
  }
  const grid=box.querySelector('.messager-slots-grid');
  if(grid&&freshSlots.length){
   const curByAcc=new Map(curSlots.map(el=>[el.dataset.runAccount||'',el]));
   const openAccsNow=new Set(curSlots.filter(s=>s.querySelector('.messager-logs')?.open).map(s=>s.dataset.runAccount||''));
   const scrollAccsNow=new Map(curSlots.map(s=>[s.dataset.runAccount||'',s.querySelector('.messager-log-list')?.scrollTop||0]));
   const aeField=ae&&box.contains(ae)&&ae.dataset?.adjustField?{slot:ae.dataset.adjustSlot||'',field:ae.dataset.adjustField,s:ae.selectionStart,e:ae.selectionEnd}:null;
   const nextChildren=freshSlots.map(fs=>{
    const acc=fs.dataset.runAccount||'';
    const existing=curByAcc.get(acc);
    if(existing&&protectedAccounts.has(acc)){
     syncMobileSlotMeta(existing,fs);
     return existing;
    }
    if(openAccsNow.has(acc)){const d=fs.querySelector('.messager-logs');if(d)d.open=true;}
    return fs;
   });
   grid.replaceChildren(...nextChildren);
   grid.querySelectorAll('.messager-runtime-slot').forEach(s=>{
    const acc=s.dataset.runAccount||'';
    if(!protectedAccounts.has(acc)){
     const lst=s.querySelector('.messager-log-list');const st=scrollAccsNow.get(acc)||0;if(lst&&st)lst.scrollTop=st;
    }
   });
   if(aeField?.field){
    const targetInp=box.querySelector(`[data-adjust-slot="${CSS.escape(aeField.slot)}"][data-adjust-field="${CSS.escape(aeField.field)}"]`);
    if(targetInp&&document.activeElement!==targetInp){
     targetInp.focus({preventScroll:true});
     if(typeof aeField.s==='number'&&targetInp.setSelectionRange){try{targetInp.setSelectionRange(aeField.s,typeof aeField.e==='number'?aeField.e:aeField.s);}catch{}}
    }
   }
   return;
  }
 }
 const aeBeforeFull=ae&&box.contains(ae)&&ae.dataset?.adjustField?{slot:ae.dataset.adjustSlot||'',field:ae.dataset.adjustField,s:ae.selectionStart,e:ae.selectionEnd}:null;
 const logStates={};
 [...box.querySelectorAll('.messager-logs')].forEach((d,idx)=>{
  const slot=d.closest('.messager-runtime-slot');
  const k=slot?(slot.dataset.runAccount||String(idx)):'__single__';
  const list=d.querySelector('.messager-log-list');
  logStates[k]={open:Boolean(d.open),scrollTop:list?list.scrollTop:0};
 });
 box.innerHTML=rtHtml;
 box.hidden=!rtHtml;
 if(rtHtml){
  [...box.querySelectorAll('.messager-logs')].forEach((d,idx)=>{
   const slot=d.closest('.messager-runtime-slot');
   const k=slot?(slot.dataset.runAccount||String(idx)):'__single__';
   const saved=logStates[k];
   if(saved){
    if(saved.open)d.open=true;
    const list=d.querySelector('.messager-log-list');
    if(list&&saved.scrollTop)list.scrollTop=saved.scrollTop;
   }
  });
  if(aeBeforeFull?.field){
   const targetInp=box.querySelector(`[data-adjust-slot="${CSS.escape(aeBeforeFull.slot)}"][data-adjust-field="${CSS.escape(aeBeforeFull.field)}"]`);
   if(targetInp){
    targetInp.focus({preventScroll:true});
    if(typeof aeBeforeFull.s==='number'&&targetInp.setSelectionRange){try{targetInp.setSelectionRange(aeBeforeFull.s,typeof aeBeforeFull.e==='number'?aeBeforeFull.e:aeBeforeFull.s);}catch{}}
   }
  }
 }
}

function computeStructSig(s,m){
 const runs=extractMessagerRuns(m,s?.messager);
 const upd=state.updateStatus||s?.update_status;
 const upRes=Array.isArray(m?.upcoming_reservations)?m.upcoming_reservations:(Array.isArray(s?.messager?.upcoming_reservations)?s.messager.upcoming_reservations:[]);
 return JSON.stringify([
  s?.today,
  s?.busy,
  s?.scanning,
  s?.job?.mode,
  s?.job?.status,
  s?.job?.error||'',
  s?.cfg_error||'',
  Boolean(state.automation?.settings?.enabled),
  state.automation?.settings?.time||'',
  Boolean(state.automation?.notifications?.enabled),
  Boolean(state.automation?.notifications?.only_on_issues),
  Boolean(state.automation?.key?.configured),
  (s?.accounts||[]).map(a=>[a.name,a.enabled!==false,a.status,(a.groups||[]).map(g=>[g.chat,g.enabled!==false,g.confirm,g.date,g.error,g.can_recheck,g.draft_warning])]),
  runs.map(r=>[r.account,r.run_id,r.status,Boolean(r.pause_requested),Boolean(r.can_continue),Number(r.queued_count||0),Boolean(r.recoverable_failure),Number(r.pending_delete_count??(r.pending_deletes||[]).length??0)>0,Boolean(r.cleanup_mode),r.can_adjust!==false]),
  (m?.tasks||[]).map(t=>[t.id,t.name,t.stop_time,t.max_per_minute,t.corpus_file,t.join_checkin,t.total_count,t.batch_size,t.interval_min_seconds,t.interval_max_seconds,t.delete_after_enabled,t.delete_after_seconds,t.reservation]),
  s?.messager?.queued_ids||[],
  upRes.map(r=>`${r.task_id||''}:${r.window_id||''}:${r.active_now?1:0}:${r.start_time||''}:${r.end_time||''}`),
  upd?.update_available,
  upd?.latest_version,
  upd?.progress?.in_progress,
  upd?.restart_required,
  upd?.last_error||'',
  upd?.last_swap_result||'',
  upd?.app_writable,
  upd?.can_self_restart,
  state.checkingUpdate,
  state.reconnectingUntil>Date.now(),
 ]);
}

function computeStatusSig(s,m){
 const runs=extractMessagerRuns(m,s?.messager);
 const upd=state.updateStatus||s?.update_status;
 const upRes=Array.isArray(m?.upcoming_reservations)?m.upcoming_reservations:(Array.isArray(s?.messager?.upcoming_reservations)?s.messager.upcoming_reservations:[]);
 return JSON.stringify([
  s?.today,
  s?.busy,
  s?.scanning,
  s?.activity,
  s?.progress,
  s?.job?.mode,
  s?.job?.status,
  s?.job?.error||'',
  s?.cfg_error||'',
  Boolean(state.automation?.settings?.enabled),
  state.automation?.settings?.time||'',
  Boolean(state.automation?.notifications?.enabled),
  Boolean(state.automation?.notifications?.only_on_issues),
  Boolean(state.automation?.key?.configured),
  (s?.accounts||[]).map(a=>[a.name,a.enabled!==false,a.status,a.last_error||'',(a.groups||[]).map(g=>[g.chat,g.enabled!==false,g.confirm,g.date,g.error,g.can_recheck,g.draft_warning,Boolean(g.system_blocked),Boolean(g.done),g.sent??null,g.name||'',g.topic||'',g.method||'',g.methods||null,g.action_count||0,g.feedback_hint||null,g.candidate_replies||null])]),
  runs.map(r=>[r.account,r.run_id,r.status,r.phase,r.sent_count,r.total_count,Number(r.deleted_count||0),Number(r.pending_delete_count??(r.pending_deletes||[]).length??0),Boolean(r.can_continue),r.pause_requested,Boolean(r.sending_now),Boolean(r.cleanup_mode),Boolean(r.sending_finished),String(r.risk_error||''),String(r.stop_reason||''),r.unmet_conditions||null,String(r.next_send_at||''),String(r.estimated_finish_at||''),r.stop_time,r.hard_stop_time,r.max_per_minute,Number(r.batch_size||0),Number(r.interval_min_seconds||0),Number(r.interval_max_seconds||0),Number(r.rest_min_seconds||0),Number(r.rest_max_seconds||0),Boolean(r.delete_after_enabled),Number(r.delete_after_seconds||0),String(r.corpus_file||''),r.recoverable_failure,r.auto_retry_count,String(r.next_auto_retry_at||''),(r.logs||[]).slice(-15).map(l=>[l.time,l.index,l.ok,l.text,l.mid,l.delete_status])]),
  (m?.tasks||[]).map(t=>[t.id,t.name,t.stop_time,t.max_per_minute,t.corpus_file,t.join_checkin,t.total_count,t.batch_size,t.interval_min_seconds,t.interval_max_seconds,t.rest_min_seconds,t.rest_max_seconds,t.delete_after_enabled,t.delete_after_seconds,Boolean(t.windows_enabled),t.windows||null,t.reservation]),
  m?.today_task_counts||{},
  m?.auth,
  s?.messager?.queued_ids||[],
  upRes.map(r=>`${r.task_id||''}:${r.window_id||''}:${r.active_now?1:0}:${r.start_time||''}:${r.end_time||''}`),
  upd?.update_available,
  upd?.latest_version,
  upd?.progress?.in_progress,
  Boolean(upd?.progress?.cancelling),
  Boolean(upd?.progress?.cancellable),
  upd?.progress?.phase,
  upd?.progress?.phase_text,
  upd?.progress?.percent||0,
  upd?.restart_required,
  upd?.last_error||'',
  upd?.last_swap_error||'',
  upd?.last_swap_result||'',
  upd?.app_writable,
  upd?.can_self_restart,
  state.checkingUpdate,
  state.reconnectingUntil>Date.now(),
 ]);
}

function mobileMessagerSummarySig(live){
 if(!live||typeof live!=='object')return '';
 return JSON.stringify([
  live.run_id||'',
  live.status||'idle',
  String(live.phase||''),
  String(live.next_send_at||''),
  String(live.next_auto_retry_at||''),
  Boolean(live.active),
  Number(live.sent_count||0),
  Number(live.total_count||0),
  Number(live.deleted_count||0),
  Number(live.pending_delete_count||0),
  Boolean(live.pause_requested),
  Array.isArray(live.active_accounts)?live.active_accounts:[],
  Array.isArray(live.queued_ids)?live.queued_ids:[],
  (Array.isArray(live.runs)?live.runs:[]).map(r=>{
   const logs=Array.isArray(r.logs)?r.logs:[];
   const tail=logs.length?logs[logs.length-1]:null;
   return [r.account||'',r.run_id||'',r.status||'',String(r.phase||''),String(r.next_send_at||''),String(r.next_auto_retry_at||''),String(r.stop_reason||''),String(r.risk_error||''),logs.length,tail?[tail.time||'',tail.index??'',Boolean(tail.ok),tail.delete_status||'',tail.text||'']:null,Number(r.sent_count||0),Number(r.total_count||0),Number(r.deleted_count||0),Number(r.pending_delete_count||0),Boolean(r.pause_requested),Boolean(r.can_continue),r.can_adjust!==false,Number(r.adjustable_remaining||0),Boolean(r.sending_now),Boolean(r.stopped_by_cutoff),Number(r.batch_size||0),Number(r.interval_min_seconds||0),Number(r.interval_max_seconds||0),Number(r.rest_min_seconds||0),Number(r.rest_max_seconds||0),Boolean(r.delete_after_enabled),Number(r.delete_after_seconds||0),String(r.corpus_file||''),Number(r.max_per_minute||0),String(r.stop_time||r.hard_stop_time||''),Boolean(r.recoverable_failure),Number(r.auto_retry_count||0)];
  }),
  (Array.isArray(live.tasks_summary)?live.tasks_summary:[]).map(t=>[t.id||'',t.name||'',t.today_sent||0,t.total_count||0,Boolean(t.join_checkin),t.stop_time||'',t.max_per_minute||0,t.batch_size||0,t.interval_min_seconds||0,t.interval_max_seconds||0,t.rest_min_seconds||0,t.rest_max_seconds||0,Boolean(t.delete_after_enabled),t.delete_after_seconds||0,t.corpus_file||'',Boolean(t.windows_enabled),t.reservation||null]),
  (Array.isArray(live.upcoming_reservations)?live.upcoming_reservations:[]).map(r=>[r.task_id||'',r.window_id||'',r.active_now?1:0,r.start_time||'',r.end_time||'',r.schedule_mode||'',r.weekday_label||'']),
  live.auth_sig||'',
  live.corpus_sig||'',
 ]);
}

async function refreshAll(silent=false){
 const seq=++statusReqSeq;
 try{
  const st=await api('/api/status');
  if(seq!==statusReqSeq)return false;
  const nextMsgSig=mobileMessagerSummarySig(st?.messager);
  const needMsg=!state.messager||!silent||(state.tab==='messager'&&nextMsgSig!==state.messagerSig)||(state.tab==='overview'&&nextMsgSig!==state.messagerSig);
  const msg=needMsg?await fetchMessagerLatest().catch(()=>null):null;
  if(seq!==statusReqSeq)return false;
  if(msg)state.messagerSig=nextMsgSig;
  if(state.tab==='system'&&!state.automationDirty){
   const stAuto=st?.automation;
   const localAuto=state.automation;
   const autoDrifted=!localAuto
    ||Boolean(stAuto?.settings?.enabled)!==Boolean(localAuto?.settings?.enabled)
    ||String(stAuto?.settings?.time||'')!==String(localAuto?.settings?.time||'')
    ||Boolean(stAuto?.notifications_enabled)!==Boolean(localAuto?.notifications?.enabled)
    ||Boolean(stAuto?.only_on_issues)!==Boolean(localAuto?.notifications?.only_on_issues)
    ||Boolean(stAuto?.sendkey_configured)!==Boolean(localAuto?.key?.configured);
   if(autoDrifted||!silent){
    const freshAuto=await api('/api/automation').catch(()=>null);
    if(seq!==statusReqSeq)return false;
    if(freshAuto&&!state.automationDirty){
     state.automation=freshAuto;
     state.automationDraft={
      enabled:Boolean(freshAuto?.settings?.enabled),
      time:freshAuto?.settings?.time||'09:00',
      notiEnabled:Boolean(freshAuto?.notifications?.enabled),
      notiIssues:Boolean(freshAuto?.notifications?.only_on_issues),
     };
    }
   }
  }
  pollFailCount=0;
  const prevVer=state.bootAppVersion,prevBoot=state.bootId;
  if(st?.version&&!state.bootAppVersion)state.bootAppVersion=st.version;
  if(st?.boot_id)state.bootId=st.boot_id;
  if(state.reconnectingUntil>0&&st?.version){
   const restarted=Boolean((prevBoot&&st.boot_id&&st.boot_id!==prevBoot)||(prevVer&&st.version!==prevVer));
   if(restarted){
    const targetVer=state.reconnectingTargetVer||'';
    state.reconnectingUntil=0;state.reconnectingDeadline=0;state.reconnectingStartErr='';state.reconnectingTargetVer='';
    state.applyingUpdate=false;state.maxUpdatePct=0;
    state.bootAppVersion=st.version;
    const updInfo=st.update_status||{};
    const swapRes=String(updInfo.last_swap_result||'');
    const swapErr=String(updInfo.last_swap_error||updInfo.last_error||'');
    const swapFailed=swapRes==='failed'||Boolean(updInfo.restart_required&&((prevVersionMatched(prevVer,st.version))||(targetVer&&st.version!==targetVer)));
    if(swapFailed){
     notify(`服务已重连（v${st.version}），但更新未完全生效${swapErr?'：'+swapErr:''}`,true);
    }else if(swapRes==='succeeded_with_warning'){
     notify(`服务已更新至 v${st.version}（附带警告）：${swapErr||'请检查运行日志'}`,'warn');
    }else if(prevVer&&st.version!==prevVer){
     if(!state.automationDirty&&!hasDirtyProtectedSheetForm()){
      try{sessionStorage.setItem('checkin_upgraded_ver',String(st.version));}catch{}
      location.reload();
      return true;
     }
     notify(`服务已更新并平滑重连至 v${st.version}，请保存草稿后手动刷新页面`);
     ensureTabData(state.tab).then(()=>{if(!isUserEditingInMain()&&!isPointerDown)render({force:true});else pendingDeferredRender=true;}).catch(()=>{});
    }else{
     notify(`服务已重启并连接至 v${st.version}`);
    }
   }else{
    const curUpdErr=String(st.update_status?.last_error||st.update_status?.progress?.error||'');
    const hasNewErr=Boolean(curUpdErr&&curUpdErr!==state.reconnectingStartErr);
    if(hasNewErr){
     state.reconnectingUntil=0;state.reconnectingDeadline=0;state.reconnectingTargetVer='';state.applyingUpdate=false;state.maxUpdatePct=0;
     notify(`更新或重启未成功：${curUpdErr}`,true);
    }else if(state.reconnectingDeadline>0&&Date.now()>state.reconnectingDeadline){
     state.reconnectingUntil=0;state.reconnectingDeadline=0;state.reconnectingTargetVer='';state.applyingUpdate=false;state.maxUpdatePct=0;
     notify('等待服务重启超时，请检查日志或服务状态',true);
    }else if(!st.update_status?.progress?.in_progress&&!st.update_status?.restart_required&&!st.update_status?.deferred_swap){
     state.reconnectingUntil=0;state.reconnectingDeadline=0;state.reconnectingTargetVer='';
    }else if(st.update_status?.progress?.in_progress&&!['installing','dependencies','restarting','swapping','deferred_swap'].includes(String(st.update_status?.progress?.phase||''))&&!st.update_status?.restart_required&&!st.update_status?.deferred_swap){
     state.reconnectingUntil=0;state.reconnectingDeadline=0;
    }
   }
  }
  state.status=st;
  state.authBlockedMsg='';
  state.accessDeniedMsg='';
  state.last403Toast='';
  if(state.pendingProbeView&&!st?.busy){
   const curJob=st?.job||{};
   const idMatches=!state.pendingProbeJobId||state.pendingProbeJobId==='pending'||!curJob.id||curJob.id===state.pendingProbeJobId;
   if(curJob.mode==='probe'&&idMatches&&st?.probe?.result){
    state.pendingProbeView=false;
    state.pendingProbeJobId='';
    if(sheet?.open){
     state.pendingProbeResult=st.probe.result;
     notify('只读体检已完成，关闭当前面板后自动展示结果');
    }else{
     showProbeResultSheet(st.probe.result);
    }
   }else if(curJob.status&&['failed','cancelled'].includes(curJob.status)){
    state.pendingProbeView=false;
    state.pendingProbeJobId='';
   }else if(curJob.mode&&curJob.mode!=='probe'){
    state.pendingProbeView=false;
    state.pendingProbeJobId='';
   }
  }
  if(msg)state.messager=msg;
  pruneMobileAdjustDrafts(extractMessagerRuns(state.messager,state.status?.messager));
  if(st?.update_status){
   state.updateStatus=st.update_status;
   const prog=st.update_status.progress||{};
   const phase=String(prog.phase||'');
   if(prog.in_progress&&['restarting','swapping','deferred_swap'].includes(phase)){
    if(!state.reconnectingDeadline)state.reconnectingDeadline=Date.now()+180000;
    state.reconnectingUntil=state.reconnectingDeadline;
   }
   if(state.applyingUpdate&&!state.applyReqInFlight&&!prog.in_progress){
    if(['failed','cancelled','restart_deferred','completed'].includes(phase)||((!phase||phase==='idle')&&!st.update_status.deferred_swap)){
     state.applyingUpdate=false;state.maxUpdatePct=0;
     if(['failed','cancelled','restart_deferred'].includes(phase)){
      notify(prog.phase_text||prog.error||'更新未能完成',phase==='failed');
     }
    }
   }
  }
  lastLoadedAt=Date.now();
  const ts=new Date().toLocaleTimeString('zh-CN',{hour12:false});
  const verStr=st?.version?`v${st.version} · `:'';
  setConnectionUi(true,`${verStr}已同步 · ${ts}`);
  const nextSig=computeStatusSig(state.status,state.messager);
  const nextStructSig=computeStructSig(state.status,state.messager);
  if(nextSig!==state.lastRenderSig){
   if(state.tab==='messager'&&state.lastStructSig&&nextStructSig===state.lastStructSig&&main?.querySelector('#m-messager-runtime')){
    renderBanner();
    renderMessagerAuthUi();
    if(isPointerDown||hasSelectionIn(main)){
     pendingDeferredRender=true;
     pendingDeferredPartial=true;
    }else{
     state.lastRenderSig=nextSig;
     pendingDeferredRender=false;
     pendingDeferredPartial=false;
     renderMessagerRuntimeOnly();
     renderMessagerReservationsOnly();
    }
   }else if(state.tab==='system'&&state.lastStructSig&&nextStructSig===state.lastStructSig&&main?.querySelector('#m-system-update-card')){
    renderBanner();
    if(isPointerDown||hasSelectionIn(main)){
     pendingDeferredRender=true;
     pendingDeferredPartial=true;
    }else{
     state.lastRenderSig=nextSig;
     pendingDeferredRender=false;
     pendingDeferredPartial=false;
     renderSystemUpdateCardOnly();
    }
   }else if(state.tab==='checkin'&&main?.querySelector('#m-checkin-list')){
    const selEl=main.querySelector('#m-account-filter');
    const domAccs=selEl?[...selEl.options].slice(1).map(o=>o.value):[];
    const curAccs=(state.status?.accounts||[]).map(a=>a.name).filter(Boolean);
    const accsUnchanged=domAccs.length===curAccs.length&&domAccs.every((v,i)=>v===curAccs[i]);
    if(document.activeElement?.id==='m-checkin-query'||accsUnchanged){
     renderBanner();
     if(!accsUnchanged&&selEl&&document.activeElement!==selEl){
      if(state.accountFilter&&!curAccs.includes(state.accountFilter))state.accountFilter='';
      selEl.innerHTML=`${option('',`全部账号 (${curAccs.length})`,state.accountFilter)}${curAccs.map(n=>option(n,n,state.accountFilter)).join('')}`;
     }
     const listHost=main.querySelector('#m-checkin-list');
     if(listHost){
      if(isPointerDown||hasSelectionIn(listHost)){
       pendingDeferredRender=true;
       pendingDeferredPartial=true;
      }else{
       state.lastRenderSig=nextSig;
       state.lastStructSig=nextStructSig;
       pendingDeferredRender=false;
       pendingDeferredPartial=false;
       listHost.innerHTML=checkinListHtml();
      }
     }
    }else if(!isUserEditingInMain()&&!isPointerDown&&!hasSelectionIn(main)){
     state.lastRenderSig=nextSig;
     state.lastStructSig=nextStructSig;
     pendingDeferredRender=false;
     pendingDeferredPartial=false;
     render({force:true});
     if(sheet?.open&&state.messagerAuthOpen)renderMessagerAuthUi();
    }else{
     pendingDeferredRender=true;
     pendingDeferredPartial=false;
     renderBanner();
     if(sheet?.open&&state.messagerAuthOpen)renderMessagerAuthUi();
    }
   }else if(!isUserEditingInMain()&&!isPointerDown&&!hasSelectionIn(main)){
    state.lastRenderSig=nextSig;
    state.lastStructSig=nextStructSig;
    pendingDeferredRender=false;
    pendingDeferredPartial=false;
    render({force:true});
    if(sheet?.open&&state.messagerAuthOpen)renderMessagerAuthUi();
   }else{
    pendingDeferredRender=true;
    pendingDeferredPartial=false;
    renderBanner();
    if(sheet?.open&&state.messagerAuthOpen)renderMessagerAuthUi();
   }
  }else{
   state.lastStructSig=nextStructSig;
   renderBanner();
  }
  return true;
 }catch(err){
  if(seq!==statusReqSeq)return false;
  if(err?.status===401){
   lockMobileWorkspace(err.message||'需要有效访问令牌，请点击「输入令牌」完成验证');
   return false;
  }
  pollFailCount++;
  const curPhase=String(state.updateStatus?.progress?.phase||'');
  const mayRestart=['installing','dependencies','restarting','swapping','deferred_swap'].includes(curPhase)||Boolean(state.updateStatus?.restart_required||state.updateStatus?.deferred_swap);
  if((state.applyingUpdate||state.updateStatus?.progress?.in_progress)&&mayRestart){
   state.applyingUpdate=false;
   if(!state.reconnectingDeadline)state.reconnectingDeadline=Date.now()+180000;
   state.reconnectingUntil=state.reconnectingDeadline;
  }
  const deadlineExpired=Boolean(state.reconnectingUntil>0&&state.reconnectingDeadline>0&&Date.now()>state.reconnectingDeadline);
  if(deadlineExpired){
   state.reconnectingUntil=0;state.reconnectingDeadline=0;state.reconnectingTargetVer='';state.applyingUpdate=false;state.maxUpdatePct=0;
   if(state.updateStatus?.progress)state.updateStatus.progress={...state.updateStatus.progress,in_progress:false};
   if(state.status?.update_status?.progress)state.status.update_status.progress={...state.status.update_status.progress,in_progress:false};
   notify('等待服务重启超时，请检查日志或服务状态',true);
   render({force:true});
  }
  const reconnecting=state.reconnectingUntil>Date.now()&&(!state.reconnectingDeadline||Date.now()<=state.reconnectingDeadline);
  const errText=String(err?.message||'');
  if(err?.status===403||/403|拒绝跨站|非回环/.test(errText)){
   state.accessDeniedMsg=errText;
   renderBanner();
   if(!state.status)render({force:true});
   if(!silent||state.last403Toast!==errText){state.last403Toast=errText;notify(errText,true);}
  }else{
   if(state.accessDeniedMsg){state.accessDeniedMsg='';renderBanner();}
   if(!state.status&&pollFailCount===1)render({force:true});
  }
  setConnectionUi(false,reconnecting?'服务重启中 · 自动重连…':`重连中（第 ${pollFailCount} 次）`);
  if(reconnecting)renderBanner();
  if(!silent&&!reconnecting&&!(err?.status===403||/403|拒绝跨站|非回环/.test(errText)))notify(err.message,true);
  return false;
 }
}

function showProbeResultSheet(pr){
 if(!pr)return;
 const sum=pr.summary||{};
 const accErrs=Number(sum.account_errors||0);
 const rowsHtml=(pr.accounts||[]).flatMap(a=>(a.chats||[]).length
  ?a.chats.map(c=>`<div class="m-detail-item"><span>${esc(a.account)} / ${esc(c.name)}</span><span>${c.ok?'可用':'不可用'}${c.error?` · ${esc(c.error)}`:''}</span></div>`)
  :[`<div class="m-detail-item"><span>${esc(a.account)}</span><span>${a.error?esc(a.error):'登录有效'}</span></div>`]).join('');
 showSheet(`<div class="dialog-heading"><h2>只读体检结果</h2>${button('close-sheet','关闭',{kind:'small ghost',iconName:'close'})}</div><p class="small-note">共 ${Number(sum.total||0)} 个会话 · 可用 ${Number(sum.ok||0)} · 不可用 ${Number(sum.bad||0)}${accErrs?` · 账号错误 ${accErrs}`:''}</p><div class="m-detail-grid">${rowsHtml}</div><div class="dialog-actions">${button('close-sheet','关闭',{primary:true})}</div>`,'只读体检结果');
}

function prevVersionMatched(prevVer,curVer){
 return Boolean(prevVer&&curVer&&prevVer===curVer);
}

async function ensureTabData(tab,{force=false,skipMessagerIfLoaded=false}={}){
 if(tab==='system'){
  const tasks=[api('/api/automation').then(d=>{
   if(state.automationDirty&&state.automation){
    if(d&&typeof d==='object'){
     if(Array.isArray(d.messager_windows))state.automation.messager_windows=d.messager_windows;
     if(d.key)state.automation.key=d.key;
     if(d.update_status)state.automation.update_status=d.update_status;
    }
    return;
   }
   state.automation=d;
   state.automationDraft={
    enabled:Boolean(d?.settings?.enabled),
    time:d?.settings?.time||'09:00',
    notiEnabled:Boolean(d?.notifications?.enabled),
    notiIssues:Boolean(d?.notifications?.only_on_issues),
   };
   syncMobileAutomationDirty();
  }).catch(()=>{})];
  tasks.push(loadLogs(true));
  await Promise.allSettled(tasks);
 }else if(tab==='messager'||tab==='overview'){
  const curSig=mobileMessagerSummarySig(state.status?.messager);
  if(skipMessagerIfLoaded&&!force&&state.messager&&curSig&&state.messagerSig===curSig)return;
  const d=await fetchMessagerLatest().catch(()=>null);
  if(d){state.messager=d;state.messagerSig=curSig;}
 }
}

let logReqSeq=0;
let authRefreshSeq=0;
async function loadLogs(silent=false){
 const seq=++logReqSeq;
 const reqLevel=state.logLevel;
 const wasLoaded=Boolean(state.logsLoaded&&state.logsLevelLoaded===reqLevel);
 state.logLoading=true;
 if(state.tab==='system'){
  const btn=main?.querySelector('[data-action="refresh-logs"]');
  if(btn){btn.disabled=true;btn.setAttribute('aria-busy','true');btn.innerHTML=`${icon('refresh')}加载中`;}
 }
 try{
  const q=reqLevel?`?level=${encodeURIComponent(reqLevel)}`:'';
  const res=await api(`/api/logs${q}`);
  if(seq!==logReqSeq)return;
  const lines=String(res?.text||'').trim().split(/\r?\n/).filter(Boolean);
  state.logsText=lines.slice(-120).join('\n');
  state.logsLoaded=true;
  state.logsLevelLoaded=reqLevel;
  state.logsError='';
  const box=main?.querySelector('#m-log-output');
  if(box){
   const prevTop=box.scrollTop;
   const nearBottom=!wasLoaded||(box.scrollHeight-box.scrollTop-box.clientHeight<=40);
   box.innerHTML=formatMobileLogHtml(state.logsText||'暂无匹配的日志记录');
   if(nearBottom)box.scrollTop=box.scrollHeight;
   else box.scrollTop=prevTop;
  }
 }catch(err){
  if(seq===logReqSeq){
   state.logsError=err?.message||'请求失败';
   if(!state.logsText||state.logsLevelLoaded!==reqLevel){
    state.logsText='';
    state.logsLoaded=false;
    state.logsLevelLoaded=null;
    const box=main?.querySelector('#m-log-output');
    if(box)box.innerHTML=formatMobileLogHtml(`日志加载失败：${state.logsError}（请点击右上角「刷新」重试）`);
   }
   if(!silent)notify(err.message,true);
  }
 }finally{
  if(seq===logReqSeq){
   state.logLoading=false;
   const btn=main?.querySelector('[data-action="refresh-logs"]');
   if(btn){btn.disabled=false;btn.removeAttribute('aria-busy');btn.innerHTML=`${icon('refresh')}刷新`;}
  }
 }
}

async function switchTab(tab){
 if(!VALID_TABS.has(tab))tab='overview';
 composing=false;
 const prevTab=state.tab;
 const seq=++tabReqSeq;
 state.tab=tab;
 pendingDeferredRender=false;
 syncTabbarUi();
 try{history.replaceState(null,'',`${location.pathname}${location.search}#${tab}`);}catch{location.hash=`#${tab}`;}
 if(state.authBlockedMsg&&!state.status){
  const unlocked=await refreshAll(true);
  if(seq!==tabReqSeq)return;
  if(!unlocked){render({force:true});return;}
 }
 if(state.status){
  state.lastRenderSig=computeStatusSig(state.status,state.messager);
  state.lastStructSig=computeStructSig(state.status,state.messager);
 }
 render({force:true});
 if(tab!==prevTab)window.scrollTo({top:0,behavior:'instant'});
 await ensureTabData(tab);
 if(seq!==tabReqSeq)return;
 if(state.status){
  state.lastRenderSig=computeStatusSig(state.status,state.messager);
  state.lastStructSig=computeStructSig(state.status,state.messager);
 }
 if(!isUserEditingInMain()&&!isPointerDown&&!hasSelectionIn(main))render({force:true});
 else pendingDeferredRender=true;
}

function openChatSheet(row){
 const busy=Boolean(state.status?.busy);
 const runnable=row.enabled!==false&&row.account_enabled!==false;
 const canRecheck=Boolean(runnable&&row.confirm!=='success'&&row.can_recheck);
 const rawEv=Array.isArray(row.evidence)?row.evidence:[];
 const evTrusted=rawEv.filter(it=>it&&it.source&&it.source!=='unrelated');
 const evOther=rawEv.filter(it=>it&&(!it.source||it.source==='unrelated'));
 const ev=[...evTrusted.slice(-5).reverse(),...evOther.slice(-3).reverse()].slice(0,5);
 const evSourceLabel=it=>{
  const src=String(it?.source||'');
  const shortLabels={button_popup:'按钮弹窗',reply_to_sent:'回复本人',mention_self:'提及本人',private_chat:'私聊反馈',shared:'共用代签',unrelated:'群内消息'};
  return shortLabels[src]||sourceLabels[src]||'群内消息';
 };
 const replies=Array.isArray(row.replies)?row.replies:[];
 const candidates=row.confirm==='success'?[]:(Array.isArray(row.candidate_replies)?row.candidate_replies:[]);
 const recheckErr=row.recheck_error&&row.recheck_error!==row.error?row.recheck_error:'';
 const fh=typeof row.feedback_hint==='string'?row.feedback_hint:(row.feedback_hint?.message||row.feedback_hint?.detail||'');
 const sysBlocked=isRowSystemBlocked(row);
 const risk=isResendRisk(row);
 const riskText=sysBlocked
  ?'同系统其他会话今日已有发送或待核对记录，为防同系统重复签到，建议先对同系统会话执行只读补查后再决定是否手动单群发送。'
  :(row.confirm==='success'?'今日已确认签到完成，非必要请勿重复发送。':'今日已尝试发送或发送状态尚未明确，建议优先点击下方「只读补查此群」核对，避免重复触发。');
 showSheet(`
  <div class="dialog-heading"><h2>${esc(row.name||row.chat)}</h2>${button('close-sheet','关闭',{kind:'small ghost',iconName:'close'})}</div>
  <div class="m-detail-grid">
   <div class="m-detail-item"><span>所属账号</span><span>${esc(row.account)}</span></div>
   <div class="m-detail-item"><span>会话 ID</span><span class="mono">${esc(row.chat)}${row.topic?` · ${esc(row.topic)}`:''}</span></div>
   <div class="m-detail-item"><span>签到方式</span><span>${esc(methodLabel(row))}</span></div>
   <div class="m-detail-item"><span>今日状态</span><span>${esc(statusInfo(row).label)}</span></div>
  </div>
  ${row.error?`<div class="evidence-block error-block"><div class="eyebrow">异常详情</div><pre>${esc(row.error)}</pre></div>`:''}
  ${recheckErr?`<div class="evidence-block error-block"><div class="eyebrow">上次补查异常</div><pre>${esc(recheckErr)}</pre></div>`:''}
  ${row.draft_warning?`<div class="evidence-block draft-warning"><div class="eyebrow">原草稿恢复提醒</div><p class="small-note">${esc(row.draft_warning)}</p></div>`:''}
  ${risk?`<div class="evidence-block draft-warning"><div class="eyebrow">防重发安全提醒</div><p class="small-note">${esc(riskText)}</p></div>`:''}
  ${fh?`<div class="evidence-block"><div class="eyebrow">判定说明</div><p class="small-note">${esc(fh)}</p></div>`:''}
  ${replies.length?`<div class="evidence-block"><div class="eyebrow">已确认回复</div>${replies.map(r=>`<p class="small-note">${esc(typeof r==='string'?r:(r?.t||''))}</p>`).join('')}</div>`:''}
  ${candidates.length?`<div class="evidence-block"><div class="eyebrow">候选未归属反馈（仅供核对）</div>${candidates.map(c=>`<p class="small-note">${esc(typeof c==='string'?c:(c?.t||''))}</p>`).join('')}</div>`:''}
  ${ev.length?`<div class="evidence-block"><div class="eyebrow">最近回复证据</div>${ev.map(item=>`<p class="small-note"><span class="tag">${esc(evSourceLabel(item))}</span> ${esc(item.t||'')}</p>`).join('')}</div>`:''}
  <div class="dialog-actions">
   ${button('recheck-chat','只读补查此群',{iconName:'refresh',disabled:busy||!canRecheck,extra:`data-key="${esc(keyOf(row))}"`})}
   ${risk
    ?button('run-chat-confirm-prompt',sendLabel(row),{primary:false,iconName:'play',disabled:busy||!runnable,extra:`data-key="${esc(keyOf(row))}"`})
    :button('run-chat','立即签到此群',{primary:true,iconName:'play',disabled:busy||!runnable,extra:`data-from-sheet="1" data-key="${esc(keyOf(row))}"`})}
  </div>
 `,'会话详情');
}

function openCheckinConfirmSheet({title,summaryHtml,riskWarn='',confirmAction,confirmLabel,confirmPrimary=true,extraAttr='',recheckAction='',recheckAttr=''}){
 showSheet(`
  <div class="dialog-heading"><h2>${esc(title)}</h2>${button('close-sheet','关闭',{kind:'small ghost',iconName:'close'})}</div>
  <div class="plan-list">${summaryHtml}</div>
  ${riskWarn?`<div class="evidence-block draft-warning"><div class="eyebrow">防重发风险确认</div><p class="small-note">${esc(riskWarn)}</p></div>`:''}
  <div class="dialog-actions">
   ${button('close-sheet','取消')}
   ${recheckAction?button(recheckAction,'先只读补查',{iconName:'refresh',extra:recheckAttr}):''}
   ${button(confirmAction,confirmLabel,{primary:confirmPrimary&&!riskWarn,kind:riskWarn?'danger':'',iconName:'play',extra:extraAttr})}
  </div>
 `,title);
}

function stopQrPoll(){
 clearTimeout(qrPollTimer);
 qrPollTimer=null;
}

function renderQrSheetBody(snap){
 const st=snap?.status||'starting';
 const isDone=st==='completed';
 const isErr=st==='failed'||st==='cancelled'||st==='timeout'||st==='idle';
 const needPwd=st==='awaiting_password';
 if(sheet?.open&&needPwd&&sheet.querySelector('#m-qr-pwd-form')){
  const ph=sheet.querySelector('#m-qr-phase');if(ph)ph.textContent=snap?.phase||'请输入 Telegram 两步验证密码';
  const rem=sheet.querySelector('#m-qr-remaining');if(rem)rem.textContent=snap?.remaining_seconds?`剩余有效时间 ${Number(snap.remaining_seconds)} 秒`:'';
  const hint=sheet.querySelector('#m-qr-pwd-hint');
  if(hint){hint.textContent=snap.password_hint?`密码提示：${snap.password_hint}`:'';hint.hidden=!snap.password_hint;}
  const errEl=sheet.querySelector('#m-qr-pwd-err');
  const nextErr=(snap.password_error&&snap.password_error===qrDismissedPwdErr)?'':(snap.password_error||'');
  if(errEl){
   const changed=errEl.textContent!==nextErr;
   errEl.textContent=nextErr;
   errEl.hidden=!nextErr;
   if(nextErr&&changed)errEl.scrollIntoView({block:'nearest'});
  }
  const inp=sheet.querySelector('#m-qr-pwd-input');
  const btn=sheet.querySelector('#m-qr-pwd-form button[type="submit"]');
  const sub=Boolean(qrPasswordSubmitting||snap.password_submitting);
  if(inp)inp.disabled=sub;
  if(btn){btn.disabled=sub;btn.textContent=sub?'验证中…':'验证密码';}
  return;
 }
 if(sheet?.open&&!needPwd&&!isDone&&!isErr&&sheet.querySelector('.qr-frame')&&snap?.status===state.qrPrevStatus&&snap?.qr_seq===state.qrPrevSeq&&sheet.querySelector('#m-qr-phase')){
  const ph=sheet.querySelector('#m-qr-phase');if(ph)ph.textContent=snap?.phase||'请打开手机 Telegram → 设置 → 设备 → 链接桌面设备 扫描二维码';
  const rem=sheet.querySelector('#m-qr-remaining');if(rem)rem.textContent=snap?.remaining_seconds?`剩余有效时间 ${Number(snap.remaining_seconds)} 秒`:'';
  return;
 }
 state.qrPrevStatus=snap?.status;
 state.qrPrevSeq=snap?.qr_seq;
 const qrBox=snap?.qr_image
  ?`<div class="qr-frame"><img class="qr-img" src="${esc(snap.qr_image)}" alt="Telegram 登录二维码"></div>`
  :`<div class="qr-frame"><div class="qr-placeholder">${isDone?'登录成功！':'正在生成二维码…'}</div></div>`;
 const pwdForm=needPwd?`<form id="m-qr-pwd-form" class="m-list m-2fa-panel" style="width:100%">
  <p id="m-qr-pwd-hint" class="small-note" ${snap.password_hint?'':'hidden'}>${snap.password_hint?`密码提示：${esc(snap.password_hint)}`:''}</p>
  <div id="m-qr-pwd-err" class="dialog-error" ${snap.password_error?'':'hidden'}>${esc(snap.password_error||'')}</div>
  <label class="field"><span>两步验证密码</span><input id="m-qr-pwd-input" type="password" autocomplete="current-password" required placeholder="请输入 Telegram 两步验证密码"></label>
  <button type="submit" class="primary">验证密码</button>
 </form>`:'';
 showSheet(`
  <div class="dialog-heading"><h2>扫码登录 · ${esc(snap?.account||state.qrLogin?.account||'')}</h2>${button('close-sheet','关闭',{kind:'small ghost',iconName:'close'})}</div>
  <div class="qr-login-box">
   ${!needPwd&&!isDone&&!isErr?qrBox:''}
   <p id="m-qr-phase" class="qr-steps">${esc(snap?.phase||(isDone?'会话已保存':'请打开手机 Telegram → 设置 → 设备 → 链接桌面设备 扫描二维码'))}</p>
   <div class="qr-meta"><span id="m-qr-remaining">${snap?.remaining_seconds?`剩余有效时间 ${Number(snap.remaining_seconds)} 秒`:''}</span></div>
   ${snap?.error&&isErr?`<div class="dialog-error">${esc(snap.error)}</div>`:''}
   ${pwdForm}
  </div>
  <div class="dialog-actions">${isErr&&snap?.account?button('qr-login','重新获取二维码',{primary:true,extra:`data-account="${esc(snap.account)}"`}):''}${isErr||isDone?button('close-sheet',isErr?'关闭':'完成',{primary:!isErr}):button('cancel-qr-login','取消扫码',{kind:'danger'})}</div>
 `,'远程扫码登录');
 if(needPwd)sheet?.querySelector('#m-qr-pwd-input')?.focus();
}

const QR_ACTIVE_STATUSES=new Set(['queued','starting','waiting_qr','awaiting_password','cancelling']);
function isQrSessionActive(qr=state.qrLogin){
 return Boolean(qr&&QR_ACTIVE_STATUSES.has(String(qr.status||'')));
}

async function pollQrLogin(){
 if(!sheet?.open||qrPollInFlight||qrPasswordSubmitting)return;
 const epoch=qrStateEpoch;
 qrPollInFlight=true;
 try{
  const snap=await api('/api/web_login/state');
  if(epoch!==qrStateEpoch||!sheet?.open||qrPasswordSubmitting)return;
  state.qrPollFailCount=0;
  const prevAccount=state.qrLogin?.account||'';
  const nextSnap={...snap,account:snap.account||prevAccount};
  if(!nextSnap.password_error&&state.qrLogin?._localPwdErr&&nextSnap.status==='awaiting_password'){
   nextSnap.password_error=state.qrLogin._localPwdErr;
   nextSnap._localPwdErr=state.qrLogin._localPwdErr;
  }
  if(nextSnap.password_error&&nextSnap.password_error===qrDismissedPwdErr){
   nextSnap.password_error='';
  }
  state.qrLogin=nextSnap;
  renderQrSheetBody(nextSnap);
  if(QR_ACTIVE_STATUSES.has(String(nextSnap.status||''))){
   stopQrPoll();
   qrPollTimer=setTimeout(()=>pollQrLogin().catch(()=>{}),1000);
  }else{
   stopQrPoll();
   await refreshAll(true);
   if(nextSnap.status==='completed')notify('登录成功，会话已保存');
  }
 }catch(err){
  if(epoch===qrStateEpoch&&!qrPasswordSubmitting&&sheet?.open&&isQrSessionActive(state.qrLogin)){
   state.qrPollFailCount=(state.qrPollFailCount||0)+1;
   const ph=sheet.querySelector('#m-qr-phase');
   if(ph)ph.textContent=`网络波动，正在自动重试扫码状态（第 ${state.qrPollFailCount} 次）…`;
   if(state.qrPollFailCount===1||state.qrPollFailCount%3===0){
    notify(`扫码状态拉取失败，正在重试：${err?.message||'网络暂不可用'}`,'warn');
   }
   stopQrPoll();
   qrPollTimer=setTimeout(()=>pollQrLogin().catch(()=>{}),2500);
  }
 }finally{
  qrPollInFlight=false;
 }
}

function openPresetEditSheet(task){
 const stopVal=String(task.stop_time||task.reservation?.stop_time||'').trim();
 const hasStop=Boolean(stopVal);
 const mpmVal=Number(task.max_per_minute||0);
 const hasMpm=mpmVal>0;
 const maxTotal=Number(state.messager?.guardrails?.max_total_count)||MESSAGER_MAX_TOTAL;
 const wins=task.windows_enabled&&Array.isArray(task.windows)&&task.windows.length?task.windows:[];
 const winSum=wins.reduce((acc,w)=>acc+Math.max(0,Number(w?.count)||0),0);
 const winReadonlyHtml=wins.length
  ?`<div class="evidence-block span-full"><div class="eyebrow">已配置子时段（只读 · 共 ${wins.length} 段，配额合计 ${winSum} 条）</div><p class="small-note">${esc(wins.map(w=>`${w.start_time}–${w.end_time}（${Number(w.count||0)}条${Number(w.min_count||0)>0?`·≥${Number(w.min_count)}条`:''}）`).join('，'))}</p><p class="small-note">计划总条数须 ≥ ${winSum} 条；如需增删子时段请到桌面端编辑。</p></div>`
  :'';
 const initTotal=Number(task.total_count||30);
 const initBatch=Number(task.batch_size||10);
 const initNeedRest=initBatch>1&&initBatch<initTotal;
 showSheet(`<form id="m-preset-edit-form" data-preset-id="${esc(task.id)}" novalidate>
  <div class="dialog-heading"><h2>快捷编辑 · ${esc(task.name||task.title||task.chat)}</h2>${button('close-sheet','关闭',{kind:'small ghost',iconName:'close'})}</div>
  <div class="fields">
   <label class="field span-full"><span>方案名称</span><input name="name" maxlength="80" value="${esc(task.name||task.title||task.chat)}" required></label>
   <label class="field"><span>计划总条数（1–${maxTotal}）</span><input id="m-edit-total" name="total_count" type="number" min="1" max="${maxTotal}" value="${initTotal}" required></label>
   <label class="field"><span>每批连续条数（1–${MESSAGER_MAX_BATCH}）</span><input id="m-edit-batch" name="batch_size" type="number" min="1" max="${MESSAGER_MAX_BATCH}" value="${initBatch}" required></label>
   <label class="field"><span>句间最短（秒 ≥${MESSAGER_MIN_INTERVAL}）</span><input name="interval_min_seconds" type="number" min="${MESSAGER_MIN_INTERVAL}" max="${MESSAGER_MAX_INTERVAL}" value="${Number(task.interval_min_seconds||5)}" required></label>
   <label class="field"><span>句间最长（秒）</span><input name="interval_max_seconds" type="number" min="${MESSAGER_MIN_INTERVAL}" max="${MESSAGER_MAX_INTERVAL}" value="${Number(task.interval_max_seconds||15)}" required></label>
   <label class="field"><span>批间最短休息（秒）</span><input id="m-edit-rest-min" name="rest_min_seconds" type="number" min="${MESSAGER_REST_MIN_FLOOR}" max="${MESSAGER_MAX_REST_SECONDS}" value="${Number(task.rest_min_seconds||MESSAGER_DEFAULT_REST_MIN)}" ${initNeedRest?'required':'disabled'}></label>
   <label class="field"><span>批间最长休息（秒）</span><input id="m-edit-rest-max" name="rest_max_seconds" type="number" min="${MESSAGER_REST_MIN_FLOOR}" max="${MESSAGER_MAX_REST_SECONDS}" value="${Number(task.rest_max_seconds||MESSAGER_DEFAULT_REST_MAX)}" ${initNeedRest?'required':'disabled'}></label>
   <div class="span-full messager-rate-limit-box">
    <label class="check-label"><input id="m-edit-mpm-enabled" name="max_per_minute_enabled" type="checkbox" ${hasMpm?'checked':''}>启用每分钟（60 秒）发送数量上限（暂停恢复/重开均严守）</label>
    <div id="m-edit-mpm-body" class="messager-rate-limit-body" ${hasMpm?'':'hidden'}>
     <label class="field"><span>每分钟最多发送（${MESSAGER_MIN_MAX_PER_MINUTE}–${MESSAGER_MAX_PER_MINUTE} 条/60秒）</span><input id="m-edit-mpm-value" name="max_per_minute" type="number" min="${MESSAGER_MIN_MAX_PER_MINUTE}" max="${MESSAGER_MAX_PER_MINUTE}" value="${hasMpm?mpmVal:5}" ${hasMpm?'':'disabled'}></label>
    </div>
   </div>
   <div class="span-full messager-stop-box">
    <label class="check-label"><input id="m-edit-stop-enabled" name="stop_time_enabled" type="checkbox" ${hasStop?'checked':''}>设定方案最晚停止时间（手动/预约/签到联动均生效）</label>
    <div id="m-edit-stop-body" class="messager-stop-body" ${hasStop?'':'hidden'}>
     <label class="field"><span>最晚停止时间（HH:MM）</span><input id="m-edit-stop-time" name="stop_time" class="mono" type="text" inputmode="numeric" maxlength="5" placeholder="23:00" value="${esc(stopVal||'23:00')}" ${hasStop?'':'disabled'}></label>
    </div>
   </div>
   <div class="span-full messager-delete-box">
    <label class="check-label"><input id="m-edit-del-enabled" name="delete_after_enabled" type="checkbox" ${task.delete_after_enabled?'checked':''}>发送后定时自动撤回（仅删本人匹配消息）</label>
    <div id="m-edit-del-body" class="messager-delete-body" ${task.delete_after_enabled?'':'hidden'}>
     <label class="field"><span>保留秒数（${MESSAGER_MIN_DELETE_AFTER}–${MESSAGER_MAX_DELETE_AFTER}）</span><input id="m-edit-del-seconds" name="delete_after_seconds" type="number" min="${MESSAGER_MIN_DELETE_AFTER}" max="${MESSAGER_MAX_DELETE_AFTER}" value="${Number(task.delete_after_seconds||MESSAGER_DEFAULT_DELETE_AFTER)}" ${task.delete_after_enabled?'':'disabled'}></label>
    </div>
   </div>
   ${winReadonlyHtml}
   <label class="check-label span-full"><input name="join_checkin" type="checkbox" ${task.join_checkin?'checked':''}>加入签到任务（随签到自动接续）</label>
  </div>
  <div id="m-preset-edit-err" class="dialog-error" role="alert" hidden></div>
  <div class="dialog-actions">${button('close-sheet','取消')}<button type="submit" class="primary">保存方案</button></div>
 </form>`,'快捷编辑发言方案');
}

function openReserveSheet(task){
 const resCfg=normalizeSchemeReservation(task.reservation);
 const curMode=resCfg.enabled?resCfg.schedule_mode:'once';
 const curWeekdays=new Set(resCfg.weekdays?.length?resCfg.weekdays:[1,2,3,4,5]);
 const effStop=String(task.stop_time||resCfg.stop_time||'').trim();
 const checkinSch=resolveCheckinSchedule(state.messager,null,state.status);
 const avoidNote=checkinSch.enabled
  ?`<div class="evidence-block span-full"><div class="eyebrow">每日签到避让提醒</div><p class="small-note">当前每日定时签到时间为 <strong class="mono">${esc(checkinSch.time)}</strong>，预约启动窗须至少间隔 ${MESSAGER_CHECKIN_BUFFER_MINUTES} 分钟（请避开 <strong class="mono">${esc(checkinSch.avoid_start)}–${esc(checkinSch.avoid_end)}</strong>）。</p></div>`
  :'';
 showSheet(`<form id="m-reserve-form" data-preset-id="${esc(task.id)}" novalidate>
  <div class="dialog-heading"><h2>预约执行 · ${esc(task.name||task.title||task.chat)}</h2>${button('close-sheet','关闭',{kind:'small ghost',iconName:'close'})}</div>
  <div id="m-reserve-err" class="dialog-error" role="alert" hidden></div>
  <div class="fields">
   <label class="field"><span>启动窗开始（HH:MM）</span><input name="start_time" class="mono" type="text" inputmode="numeric" maxlength="5" value="${esc(resCfg.start_time||'20:00')}" required></label>
   <label class="field"><span>启动窗结束（HH:MM）</span><input name="end_time" class="mono" type="text" inputmode="numeric" maxlength="5" value="${esc(resCfg.end_time||'20:30')}" required></label>
   <fieldset class="account-scope span-full"><legend>预约周期模式</legend><div class="actions">
    <label class="check-label"><input type="radio" name="schedule_mode" value="once" ${curMode==='once'?'checked':''}>单次预约</label>
    <label class="check-label"><input type="radio" name="schedule_mode" value="daily" ${curMode==='daily'?'checked':''}>每日预约</label>
    <label class="check-label"><input type="radio" name="schedule_mode" value="weekly" ${curMode==='weekly'?'checked':''}>每周预约</label>
   </div></fieldset>
   <div id="m-reserve-weekdays" class="field span-full" ${curMode==='weekly'?'':'hidden'}>
    <div class="messager-weekdays-head"><span>选择周几启动</span><div class="actions">${button('m-reserve-weekdays-preset','工作日',{kind:'small ghost',extra:'data-days="1,2,3,4,5"'})}${button('m-reserve-weekdays-preset','周末',{kind:'small ghost',extra:'data-days="6,7"'})}${button('m-reserve-weekdays-preset','每天',{kind:'small ghost',extra:'data-days="1,2,3,4,5,6,7"'})}</div></div>
    <div class="messager-weekdays-picker">${WEEKDAY_OPTIONS.map(([d,lbl])=>`<label class="weekday-chip"><input type="checkbox" name="weekdays" value="${d}" ${curWeekdays.has(d)?'checked':''}><span>${lbl}</span></label>`).join('')}</div>
   </div>
   <label class="check-label span-full"><input type="checkbox" name="random_start" ${resCfg.random_start?'checked':''}>启动窗内随机延迟起跑</label>
   ${avoidNote}
   <div class="evidence-block span-full"><div class="eyebrow">方案最晚停止时间（只读）</div><p class="small-note">${effStop?`当前方案已设定最晚停止时间 <strong class="mono">${esc(effStop)}</strong>（如需修改请使用方案「快捷编辑」）。`:'当前方案未设定最晚停止时间（如需限制停发时间请到方案「快捷编辑」开启）。'}</p></div>
  </div>
  <div class="dialog-actions">${button('close-sheet','取消')}<button type="submit" class="primary">确认预约</button></div>
 </form>`,'预约发言任务');
}

function openStartSheet(task){
 state.startSheetTask=task;
 const zone=state.status?.automation?.settings?.timezone||'Asia/Hong_Kong';
 const nowMs=(liveServerSeconds(state.status)||Date.now()/1000)*1000;
 const stopTime=String(task.stop_time||task.reservation?.stop_time||'').trim();
 const wins=task.windows_enabled&&Array.isArray(task.windows)&&task.windows.length?task.windows:[];
 const winSum=wins.reduce((acc,w)=>acc+(Number(w?.count)||0),0);
 const imm=Math.max(0,Number(task.total_count||0)-winSum);
 const winStatus=wins.length?inspectWindowStatusForNow(wins,zone,nowMs):null;
 const allEnded=Boolean(winStatus?.allEnded&&imm===0);
 const defaultIgn=Boolean(winStatus?.ended?.length);
 const etaTask=defaultIgn?{...task,windows_enabled:false,windows:[]}:task;
 const eta=estimateMessagerCompletion(etaTask,{nowMs,zone,startMsOverride:nowMs});
 const winBypassHtml=wins.length
  ?(winStatus.ended.length
   ?`<div class="dialog-error">提示：今日已有 ${winStatus.ended.length} 个时间段（${esc(winStatus.ended.map(w=>`${w.start_time}–${w.end_time}`).join('、'))}）已过结束时间（涉及 ${winStatus.endedCountSum} 条）${allEnded?'，当前已无法按设定时间段启动。':'，未勾选下方选项时将跳过已过时段。'}</div><label class="check-label"><input id="m-start-ignore-wins" type="checkbox" data-all-ended="${allEnded?'1':'0'}" checked>忽略今日已过时间段限制，按分批间隔立即发送全部</label>`
   :`<label class="check-label"><input id="m-start-ignore-wins" type="checkbox" data-all-ended="0">跳过子时段等待，立即按分批间隔发送全部</label>`)
  :'';
 showSheet(`
  <div class="dialog-heading"><h2>确认启动「${esc(task.name||task.title||task.chat)}」？</h2>${button('close-sheet','关闭',{kind:'small ghost',iconName:'close'})}</div>
  <div class="m-detail-grid">
   <div class="m-detail-item"><span>发送账号</span><span>${esc(task.account)}</span></div>
   <div class="m-detail-item"><span>目标群聊</span><span>${esc(task.title||task.chat)}</span></div>
   <div class="m-detail-item"><span>发送数量</span><span>${Number(task.total_count||0)} 条（每批 ${Number(task.batch_size||10)} 条）</span></div>
   ${Number(task.max_per_minute||0)>0?`<div class="m-detail-item"><span>每分钟限速</span><span>≤${Number(task.max_per_minute)} 条 / 60 秒</span></div>`:''}
   ${stopTime?`<div class="m-detail-item"><span>最晚停止</span><span class="mono">${esc(stopTime)}</span></div>`:''}
   <div class="m-detail-item"><span>预计完成</span><span id="m-start-eta">${esc(formatDuration(eta.totalSeconds))}${eta.clockText?`（约 ${esc(eta.clockText)}）`:''}</span></div>
  </div>
  ${winBypassHtml}
  <div id="m-start-err" class="dialog-error" role="alert" hidden></div>
  <div class="dialog-actions">${button('close-sheet','取消')}${button('m-confirm-start','确认启动',{primary:true,iconName:'play',extra:`data-id="${esc(task.id)}"`})}</div>
 `,'确认启动发言');
}

function findAdjustContext(slotKey){
 const runs=extractMessagerRuns(state.messager,state.status?.messager);
 const runtime=runs.find(r=>messagerAdjustSlotKey(r)===slotKey)||null;
 if(!runtime)return null;
 const key=messagerAdjustSlotKey(runtime);
 const base=buildMessagerAdjustDraft(runtime);
 const cur=state.adjustDrafts[key];
 const draft=(cur&&cur.run_id===base.run_id)?cur:(state.adjustDrafts[key]=base);
 return {slotKey:key,runtime,draft};
}

function syncAdjustBoxDom(box,draft,runtime){
 if(!box||!runtime)return;
 const maxTotal=Number(state.messager?.guardrails?.max_total_count)||MESSAGER_MAX_TOTAL;
 const check=validateMessagerAdjustDraft(draft,runtime,maxTotal);
 const sent=Math.max(0,Number(runtime.sent_count||0));
 const tag=box.querySelector('.messager-adjust-total-tag');
 if(tag)tag.textContent=`调整后共 ${check.nextTotal} 条（已发 ${sent} + 剩余 ${check.rem}）`;
 const err=box.querySelector('.messager-adjust-error');
 if(err){err.hidden=check.ok;err.textContent=check.error||'';}
 box.querySelectorAll('[data-action="apply-messager-adjust"],[data-action="apply-resume-messager-adjust"]').forEach(btn=>{btn.disabled=!check.ok;});
 const delInp=box.querySelector('input[data-adjust-field="delete_after_seconds"]');
 if(delInp)delInp.disabled=!draft.delete_after_enabled;
 const mpmInp=box.querySelector('input[data-adjust-field="max_per_minute"]');
 if(mpmInp)mpmInp.disabled=!draft.max_per_minute_enabled;
}

function rowByKey(k){
 const rows=flatten(state.status);
 return rows.find(r=>keyOf(r)===k)||null;
}

function scopeFromBtn(el){
 const out={};
 if(el.dataset.account)out.account=el.dataset.account;
 if(el.dataset.runId)out.run_id=el.dataset.runId;
 return out;
}

async function handleAction(el){
 const act=el.dataset.action;
 if(act==='set-theme'){
  setTheme(el.dataset.themeValue==='dark'?'dark':'light');
  return;
 }
 if(act==='refresh'||act==='refresh-messager'){
  const ok=await refreshAll(false);
  if(ok&&state.tab==='system'){
   await ensureTabData('system',{force:true});
   if(!isUserEditingInMain()&&!isPointerDown)render({force:true});
   else pendingDeferredRender=true;
  }
  if(ok)notify('状态已同步');
  return;
 }
 if(act==='close-sheet'){
  if(isQrSessionActive(state.qrLogin)){
   notify('扫码登录正在进行中，如需终止请点击「取消扫码」按钮');
   return;
  }
  closeSheet();return;
 }
 if(act==='go-tab'){await switchTab(el.dataset.tab||'overview');return;}
 if(act==='filter-checkin'){
  state.statusFilter=el.dataset.filter||'all';
  state.accountFilter='';
  state.query='';
  await switchTab('checkin');
  return;
 }
 if(act==='set-status-filter'){
  const nextFilter=el.dataset.filter||'all';
  state.statusFilter=nextFilter;
  const listHost=main?.querySelector('#m-checkin-list');
  if(listHost&&state.tab==='checkin'){
   main.querySelectorAll('.m-seg button[data-action="set-status-filter"]').forEach(b=>{
    b.setAttribute('aria-pressed',b.dataset.filter===nextFilter?'true':'false');
   });
   listHost.innerHTML=checkinListHtml();
  }else{
   render({force:true});
  }
  return;
 }
 if(act==='reset-automation-draft'){
  const a=state.automation;
  if(a){
   state.automationDraft={
    enabled:Boolean(a.settings?.enabled),
    time:a.settings?.time||'09:00',
    notiEnabled:Boolean(a.notifications?.enabled),
    notiIssues:Boolean(a.notifications?.only_on_issues),
   };
   syncMobileAutomationDirty();
   render({force:true});
   notify('已放弃未保存的修改');
  }
  return;
 }
 if(act==='logout-token'){
  clearSavedToken();syncLockButton();
  lockMobileWorkspace('已清除本地访问令牌，如需鉴权请点击「输入令牌」重新验证');
  const inp=document.querySelector('#token-input');if(inp)inp.value='';
  const errEl=document.querySelector('#token-error');if(errEl){errEl.hidden=true;errEl.textContent='';}
  const dlg=document.querySelector('#token-dialog');
  if(dlg&&!dlg.open){dlg.showModal();promoteNotificationsPopover();}
  notify('已清除本地访问令牌');
  return;
 }
 if(act==='cancel-job'){
  await api('/api/cancel',{});
  await refreshAll(true);
  notify('已请求取消后台任务');
  return;
 }
 if(act==='run-todo'){
  const rows=flatten(state.status);
  const todos=rows.filter(r=>isRunnableTodo(r,rows));
  if(!todos.length){notify('当前没有待办签到会话');return;}
  const unconf=todos.filter(r=>r.confirm==='unconfirmed').length;
  const riskWarn=unconf?`包含 ${unconf} 个「已发未确认」会话，如只是尚未收到回执建议先点只读补查。`:'';
  openCheckinConfirmSheet({
   title:'确认执行待办签到',
   summaryHtml:`<p>本次将运行 <strong>${todos.length}</strong> 个待办会话（已自动跳过今日已完成及同系统屏蔽项），后台浏览器静默执行。</p>`,
   riskWarn,
   confirmAction:'confirm-run-todo',
   confirmLabel:`确认运行 (${todos.length})`,
   confirmPrimary:true,
   recheckAction:todos.some(r=>r.confirm!=='success'&&r.can_recheck)?'recheck-all':'',
  });
  return;
 }
 if(act==='confirm-run-todo'){
  const mySheetSeq=sheetOpenSeq;
  await api('/api/checkin_now',{show_browser:false});
  closeSheetIf(mySheetSeq);
  await refreshAll(true);
  notify('已启动待办签到任务');
  return;
 }
 if(act==='recheck-all'){
  const mySheetSeq=sheetOpenSeq;
  await api('/api/recheck',{show_browser:false});
  closeSheetIf(mySheetSeq);
  await refreshAll(true);
  notify('已启动全量只读补查');
  return;
 }
 if(act==='run-account'){
  const accName=el.dataset.account||'';
  const accObj=(state.status?.accounts||[]).find(a=>a.name===accName);
  if(accObj?.enabled===false)throw new Error(`账号「${accName}」已停用，请先启用后再执行签到`);
  const allRows=flatten(state.status);
  const accRows=allRows.filter(r=>r.account===accName&&r.enabled!==false);
  const todoRows=accRows.filter(r=>isRunnableTodo(r,allRows));
  if(!todoRows.length){notify('该账号今日已无待办签到，如需重签请在签到页单群操作');return;}
  const okCnt=accRows.filter(g=>g.confirm==='success').length;
  const unconfCnt=todoRows.filter(g=>g.confirm==='unconfirmed').length;
  const hasRecheckable=accRows.some(g=>g.confirm!=='success'&&g.can_recheck);
  openCheckinConfirmSheet({
   title:`确认签到账号「${accName}」`,
   summaryHtml:`<p>账号「<strong>${esc(accName)}</strong>」共有 ${accRows.length} 个已启用会话（待办 ${todoRows.length} 个 · 今日已确认 ${okCnt} 个），将自动跳过已确认成功项与同系统阻断项。</p>`,
   riskWarn:unconfCnt?`存在 ${unconfCnt} 个今日「已发未确认」会话，为防重复触发建议先做只读补查。`:'',
   confirmAction:'confirm-run-account',
   confirmLabel:`确认签到待办 (${todoRows.length})`,
   extraAttr:`data-account="${esc(accName)}"`,
   recheckAction:hasRecheckable?'recheck-account':'',
   recheckAttr:hasRecheckable?`data-account="${esc(accName)}"`:'',
  });
  return;
 }
 if(act==='recheck-account'){
  const accName=el.dataset.account||'';
  const mySheetSeq=sheetOpenSeq;
  await api('/api/recheck',{account:accName,show_browser:false});
  closeSheetIf(mySheetSeq);
  await refreshAll(true);
  notify(`已启动账号「${accName}」只读补查`);
  return;
 }
 if(act==='confirm-run-account'){
  const accName=el.dataset.account||'';
  const mySheetSeq=sheetOpenSeq;
  await api('/api/checkin_now',{account:accName,show_browser:false});
  closeSheetIf(mySheetSeq);
  await refreshAll(true);
  notify(`已启动账号「${accName}」签到`);
  return;
 }
 if(act==='probe-account'){
  const acc=el.dataset.account||'';
  showSheet(`
   <div class="dialog-heading"><h2>确认只读体检</h2>${button('close-sheet','取消',{kind:'small ghost',iconName:'close'})}</div>
   <p>将检查账号「<strong>${esc(acc)}</strong>」的登录态与各会话可发送性，不发送任何消息（打开会话可能标记为已读）。</p>
   <div class="dialog-actions">${button('close-sheet','取消')}${button('confirm-probe-account','开始体检',{primary:true,iconName:'shield',extra:`data-account="${esc(acc)}"`})}</div>
  `,'确认只读体检');
  return;
 }
 if(act==='confirm-probe-account'){
  const acc=el.dataset.account||'';
  const mySheetSeq=sheetOpenSeq;
  const res=await api('/api/probe',{account:acc,show_browser:false});
  state.pendingProbeView=true;
  state.pendingProbeJobId=String(res?.job_id||'pending');
  closeSheetIf(mySheetSeq);
  await refreshAll(true);
  notify(`已启动账号「${acc}」只读风控体检`);
  return;
 }
 if(act==='inspect-chat'){
  const row=rowByKey(el.dataset.key);
  if(row)openChatSheet(row);
  return;
 }
 if(act==='run-chat-confirm-prompt'||(act==='run-chat'&&el.dataset.fromSheet!=='1')){
  const row=rowByKey(el.dataset.key);
  if(!row)throw new Error('找不到目标会话');
  const sysBlocked=isRowSystemBlocked(row);
  const risk=isResendRisk(row);
  const canRecheck=Boolean(row.enabled!==false&&row.account_enabled!==false&&row.confirm!=='success'&&row.can_recheck);
  const warnMsg=!risk
   ?''
   :(sysBlocked
    ?'同系统其他会话今日已有发送或待核对记录，继续发送可能触发同系统重复签到；建议先核对或只读补查。'
    :(row.confirm==='success'?'该群今日已确认签到完成，继续执行会再次发送签到消息。':'该群今日已有发送记录或发送状态待确认；除非已在 Telegram 核实未发出，否则建议先点击「先只读补查」。'));
  openCheckinConfirmSheet({
   title:risk?`确认单群重签「${row.name||row.chat}」`:`确认立即签到「${row.name||row.chat}」`,
   summaryHtml:`<p>账号：<strong>${esc(row.account)}</strong><br>目标：${esc(row.name||row.chat)}（<span class="mono">${esc(row.chat)}</span>）</p>`,
   riskWarn:warnMsg,
   confirmAction:'run-chat',
   confirmLabel:risk?'确认仍要重签':'确认立即签到',
   confirmPrimary:!risk,
   extraAttr:`data-from-sheet="1" data-confirmed="1" data-key="${esc(keyOf(row))}"`,
   recheckAction:risk&&canRecheck?'recheck-chat':'',
   recheckAttr:risk&&canRecheck?`data-key="${esc(keyOf(row))}"`:'',
  });
  return;
 }
 if(act==='run-chat'){
  const row=rowByKey(el.dataset.key);
  if(!row)throw new Error('找不到目标会话');
  // 防止详情抽屉打开期间状态被轮询更新为已签/待核/同系统阻断后绕过防重发确认直接重发
  if(el.dataset.confirmed!=='1'&&isResendRisk(row)){
   const sysBlocked=isRowSystemBlocked(row);
   const canRecheck=Boolean(row.enabled!==false&&row.account_enabled!==false&&row.confirm!=='success'&&row.can_recheck);
   const warnMsg=sysBlocked
    ?'同系统其他会话今日已有发送或待核对记录，继续发送可能触发同系统重复签到；建议先核对或只读补查。'
    :(row.confirm==='success'?'该群状态已更新为今日签到完成，继续执行会再次发送签到消息。':'该群状态已更新为已有发送记录或待核对；除非已在 Telegram 核实未发出，否则建议先点击「先只读补查」。');
   openCheckinConfirmSheet({
    title:`确认单群重签「${row.name||row.chat}」`,
    summaryHtml:`<p>账号：<strong>${esc(row.account)}</strong><br>目标：${esc(row.name||row.chat)}（<span class="mono">${esc(row.chat)}</span>）</p>`,
    riskWarn:warnMsg,
    confirmAction:'run-chat',
    confirmLabel:'确认仍要重签',
    confirmPrimary:false,
    extraAttr:`data-from-sheet="1" data-confirmed="1" data-key="${esc(keyOf(row))}"`,
    recheckAction:canRecheck?'recheck-chat':'',
    recheckAttr:canRecheck?`data-key="${esc(keyOf(row))}"`:'',
   });
   return;
  }
  const mySheetSeq=sheetOpenSeq;
  await api('/api/checkin_now',{account:row.account,chats:[String(row.chat)],show_browser:false});
  closeSheetIf(mySheetSeq);
  await refreshAll(true);
  notify(`已启动签到「${row.name||row.chat}」`);
  return;
 }
 if(act==='recheck-chat'){
  const row=rowByKey(el.dataset.key);
  if(!row)throw new Error('找不到目标会话');
  const mySheetSeq=sheetOpenSeq;
  await api('/api/recheck',{account:row.account,chats:[String(row.chat)],show_browser:false});
  closeSheetIf(mySheetSeq);
  await refreshAll(true);
  notify(`已启动只读补查「${row.name||row.chat}」`);
  return;
 }
 if(act==='qr-login'){
  const account=el.dataset.account;
  const myEpoch=++qrStateEpoch;
  stopQrPoll();
  qrPasswordSubmitting=false;
  qrDismissedPwdErr='';
  state.qrPrevStatus=undefined;
  state.qrPrevSeq=undefined;
  state.qrPollFailCount=0;
  state.qrLogin={account,status:'starting',phase:'正在启动远程浏览器并获取登录二维码…'};
  renderQrSheetBody(state.qrLogin);
  try{
   const res=await api('/api/web_login',{account,mode:'qr'});
   if(myEpoch!==qrStateEpoch||!sheet?.open)return;
   state.qrLogin={account,status:'starting',...res};
   renderQrSheetBody(state.qrLogin);
   pollQrLogin().catch(()=>{});
  }catch(err){
   if(myEpoch!==qrStateEpoch||!sheet?.open)return;
   state.qrLogin={account,status:'failed',phase:'无法启动远程扫码登录',error:err?.message||'启动扫码失败'};
   renderQrSheetBody(state.qrLogin);
  }
  return;
 }
 if(act==='cancel-qr-login'){
  state.qrLogin=null;
  closeSheet();
  await api('/api/cancel',{}).catch(()=>{});
  await refreshAll(true);
  return;
 }
 if(act==='messager-open-auth-modal'){
  const hadAuth=Boolean(state.messager?.auth);
  if(!hadAuth){
   const fresh=await fetchMessagerLatest();
   if(fresh){state.messager=fresh;state.messagerSig=mobileMessagerSummarySig(state.status?.messager);}
  }
  state.messagerAuthOpen=true;
  state.messagerAuthErr='';
  const busy=Boolean(state.status?.busy||state.status?.scanning);
  const sheetHtml=messagerAuthModalHtml(state.messager,{closeAction:'close-sheet',busy,syncing:Boolean(state.messagerAuthSyncing),detectingAcc:state.messagerAuthDetecting||''});
  state._lastAuthSheetHtml=sheetHtml;
  showSheet(sheetHtml,'自动发言账号授权管理');
  if(hadAuth){
   const aSeq=++authRefreshSeq;
   fetchMessagerLatest().then(res=>{if(!res||aSeq!==authRefreshSeq)return;state.messager=res;state.messagerSig=mobileMessagerSummarySig(state.status?.messager);if(sheet?.open&&state.messagerAuthOpen)renderMessagerAuthUi();}).catch(()=>{});
  }
  return;
 }
 if(act==='messager-copy-uid'){
  const uid=String(el.dataset.uid||'').trim();
  if(!uid)return;
  const ok=await copyToClipboard(uid);
  notify(ok?`已复制 Telegram UID：${uid}`:`无法写入剪贴板，请手动复制 UID：${uid}`,!ok);
  return;
 }
 if(act==='messager-detect-uid'){
  const acc=String(el.dataset.account||'').trim();
  if(!acc)throw new Error('请指定要识别 UID 的账号');
  if(state.messagerAuthDetecting)throw new Error(`正在识别账号「${state.messagerAuthDetecting}」的 UID，请稍候`);
  state.messagerAuthDetecting=acc;
  state.messagerAuthErr='';
  renderMessagerAuthUi();
  try{
   const res=await api('/api/messager/auth/detect_uid',{account:acc},{timeoutMs:75000});
   ++authRefreshSeq;
   ++messagerReqSeq;
   state.messagerSig='';
   if(res.auth){if(!state.messager)state.messager={};state.messager.auth=res.auth;state.lastRenderSig='';}
   notify(`已识别账号「${acc}」真实 UID：${res.uid}`);
  }catch(err){
   state.messagerAuthErr=err.message;
   if(!(sheet?.open&&state.messagerAuthOpen))notify(err.message,true);
  }finally{
   if(state.messagerAuthDetecting===acc)state.messagerAuthDetecting='';
   await refreshAll(true).catch(()=>{});
   renderMessagerAuthUi();
   if(state.tab==='messager'&&!(sheet?.open&&state.messagerAuthOpen)){
    if(!isUserEditingInMain()&&!isPointerDown&&!hasSelectionIn(main))render({force:true});
    else pendingDeferredRender=true;
   }
  }
  return;
 }
 if(act==='messager-sync-auth'){
  state.messagerAuthSyncing=true;
  state.messagerAuthErr='';
  renderMessagerAuthUi();
  try{
   const res=await api('/api/messager/auth/sync',{});
   ++authRefreshSeq;
   ++messagerReqSeq;
   state.messagerSig='';
   if(res.auth){if(!state.messager)state.messager={};state.messager.auth=res.auth;state.lastRenderSig='';}
   const sr=res.sync||{};
   if(sr.ok)notify(sr.updated?`已同步最新吊销清单（seq ${sr.seq}）`:`离线吊销清单已是最新（seq ${sr.seq}）`);
   else notify(`在线同步未成功，已保留本地缓存：${sr.error||'网络暂不可用'}`,true);
  }catch(err){
   state.messagerAuthErr=err.message;
   if(!(sheet?.open&&state.messagerAuthOpen))notify(err.message,true);
  }finally{
   state.messagerAuthSyncing=false;
   renderMessagerAuthUi();
  }
  return;
 }
 if(act==='messager-remove-auth'){
  const jti=String(el.dataset.jti||'').trim();
  if(!jti)return;
  try{
   const res=await api('/api/messager/auth/remove',{jti});
   ++authRefreshSeq;
   ++messagerReqSeq;
   state.messagerSig='';
   if(res.auth){if(!state.messager)state.messager={};state.messager.auth=res.auth;state.lastRenderSig='';}
   state.messagerAuthErr='';
   renderMessagerAuthUi();
   if(state.tab==='messager'&&!(sheet?.open&&state.messagerAuthOpen)){
    if(!isUserEditingInMain()&&!isPointerDown&&!hasSelectionIn(main))render({force:true});
    else pendingDeferredRender=true;
   }
   notify(`已移除授权码 ${jti}`);
  }catch(err){
   state.messagerAuthErr=err.message;
   renderMessagerAuthUi();
   if(!(sheet?.open&&state.messagerAuthOpen))notify(err.message,true);
  }
  return;
 }
 if(act==='run-checkin-messager'){
  const res=await api('/api/messager/run_checkin_linked',{show_browser:false});
  await refreshAll(true);
  notify(`已启动关联发言队列（${Number(res?.queued||0)} 个预设）`);
  return;
 }
 if(act==='m-start-preset'){
  const t=(state.messager?.tasks||[]).find(x=>x.id===el.dataset.id);
  if(!t)throw new Error('找不到该发言方案');
  openStartSheet(t);
  return;
 }
 if(act==='m-confirm-start'){
  const pid=el.dataset.id;
  const ignEl=sheet?.querySelector('#m-start-ignore-wins');
  const ign=Boolean(ignEl?.checked);
  const errBox=sheet?.querySelector('#m-start-err');
  if(errBox){errBox.hidden=true;errBox.textContent='';}
  if(ignEl?.dataset.allEnded==='1'&&!ign){
   const msg='今日所有设定时间段均已结束，请勾选「忽略今日已过时间段限制」后再启动';
   if(errBox){errBox.textContent=msg;errBox.hidden=false;}
   else notify(msg,true);
   return;
  }
  const mySheetSeq=sheetOpenSeq;
  try{
   await api('/api/messager/start',{preset_id:pid,show_browser:false,...(ign?{ignore_windows:true}:{})});
  }catch(err){
   if(errBox){errBox.textContent=err.message;errBox.hidden=false;errBox.scrollIntoView({block:'nearest'});return;}
   throw err;
  }
  closeSheetIf(mySheetSeq);
  await refreshAll(true);
  notify('群聊发言任务已启动');
  return;
 }
 if(act==='m-edit-preset'){
  const t=(state.messager?.tasks||[]).find(x=>x.id===el.dataset.id);
  if(!t)throw new Error('找不到该发言方案');
  openPresetEditSheet(t);
  return;
 }
 if(act==='messager-preset-reserve'){
  const t=(state.messager?.tasks||[]).find(x=>x.id===el.dataset.id);
  if(!t)throw new Error('找不到该发言方案');
  openReserveSheet(t);
  return;
 }
 if(act==='m-reserve-weekdays-preset'){
  const form=sheet?.querySelector('#m-reserve-form');
  if(!form)return;
  const set=new Set(String(el.dataset.days||'').split(',').map(Number).filter(n=>n>=1&&n<=7));
  form.querySelectorAll('input[name="weekdays"]').forEach(cb=>{cb.checked=set.has(Number(cb.value));});
  sheetFormDirty=true;
  const eb=form.querySelector('#m-reserve-err');
  if(eb){eb.hidden=true;eb.textContent='';}
  return;
 }
 if(act==='messager-preset-cancel-reserve'){
  const res=await api('/api/messager/reserve',{preset_id:el.dataset.id,action:'cancel',...(el.dataset.winId?{window_id:el.dataset.winId}:{})});
  ++messagerReqSeq;
  state.messager=res;
  state.messagerSig='';
  await refreshAll(true);
  render({force:true});
  notify('已取消该预约');
  return;
 }
 if(act==='toggle-messager-checkin'){
  const list=copy(state.messager?.tasks||[]);
  const target=list.find(t=>t.id===el.dataset.id);
  if(!target)throw new Error('找不到该预设');
  target.join_checkin=!target.join_checkin;
  const savedRes=await api('/api/messager/tasks',{tasks:list});
  ++messagerReqSeq;
  state.messager=savedRes;
  state.messagerSig='';
  await refreshAll(true);
  render({force:true});
  notify(target.join_checkin?'已加入签到联动任务':'已移出签到联动');
  return;
 }
 if(act==='pause-messager'){
  await api('/api/messager/pause',scopeFromBtn(el));
  await refreshAll(true);
  render({force:true});
  notify('已请求暂停');
  return;
 }
 if(act==='resume-messager'){
  const scope=scopeFromBtn(el);
  await api('/api/messager/resume',scope);
  if(!scope.account||scope.account==='__all__')state.adjustDrafts={};
  else{
   const prefix=scope.account+'::';
   Object.keys(state.adjustDrafts||{}).forEach(k=>{if(k===scope.account||k.startsWith(prefix))delete state.adjustDrafts[k];});
  }
  await refreshAll(true);
  render({force:true});
  notify('已恢复发言');
  return;
 }
 if(act==='stop-messager'){
  const scope=scopeFromBtn(el);
  await api('/api/messager/stop',scope);
  if(!scope.account||scope.account==='__all__')state.adjustDrafts={};
  else{
   const prefix=scope.account+'::';
   Object.keys(state.adjustDrafts||{}).forEach(k=>{if(k===scope.account||k.startsWith(prefix))delete state.adjustDrafts[k];});
  }
  await refreshAll(true);
  render({force:true});
  notify('已请求停止发言任务');
  return;
 }
 if(act==='continue-messager'){
  await api('/api/messager/continue',{...scopeFromBtn(el),show_browser:false});
  await refreshAll(true);
  render({force:true});
  notify('已从断点接续发送');
  return;
 }
 if(act==='dismiss-messager-run'){
  await api('/api/messager/dismiss',scopeFromBtn(el));
  await refreshAll(true);
  render({force:true});
  notify('已清除该执行卡');
  return;
 }
 if(act==='cleanup-messager-deletes'){
  await api('/api/messager/cleanup',{});
  await refreshAll(true);
  render({force:true});
  notify('已启动待删消息安全清理');
  return;
 }
 if(act==='clear-messager-deletes'){
  const res=await api('/api/messager/clear_deletes',{});
  if(res&&typeof res==='object'){++messagerReqSeq;state.messager=res;state.messagerSig='';}
  await refreshAll(true);
  render({force:true});
  notify('已忽略待删记录');
  return;
 }
 if(act==='messager-adjust-step'){
  const ctx=findAdjustContext(el.dataset.adjustSlot||'');
  if(!ctx)return;
  const maxTotal=Number(state.messager?.guardrails?.max_total_count)||MESSAGER_MAX_TOTAL;
  const maxRem=Math.max(1,maxTotal-Math.max(0,Number(ctx.runtime.sent_count||0)));
  const next=Math.max(1,Math.min(maxRem,(Number(ctx.draft.remaining_count)||1)+Number(el.dataset.delta||0)));
  ctx.draft.remaining_count=next;ctx.draft.dirty=true;
  const box=el.closest('.messager-adjust-box');
  const inp=box?.querySelector('input[data-adjust-field="remaining_count"]');
  if(inp)inp.value=String(next);
  syncAdjustBoxDom(box,ctx.draft,ctx.runtime);
  return;
 }
 if(act==='reset-messager-adjust'){
  const slotKey=el.dataset.adjustSlot||'';
  if(slotKey)delete state.adjustDrafts[slotKey];
  renderMessagerRuntimeOnly();
  notify('已重置调整参数');
  return;
 }
 if(act==='apply-messager-adjust'||act==='apply-resume-messager-adjust'){
  const resumeAfter=act==='apply-resume-messager-adjust';
  const ctx=findAdjustContext(el.dataset.adjustSlot||'');
  if(!ctx)throw new Error('找不到暂停中的发言槽位');
  const maxTotal=Number(state.messager?.guardrails?.max_total_count)||MESSAGER_MAX_TOTAL;
  const check=validateMessagerAdjustDraft(ctx.draft,ctx.runtime,maxTotal);
  if(!check.ok)throw new Error(check.error);
  const body={
   ...scopeFromBtn(el),
   remaining_count:Number(ctx.draft.remaining_count),
   batch_size:Number(ctx.draft.batch_size),
   interval_min_seconds:Number(ctx.draft.interval_min_seconds),
   interval_max_seconds:Number(ctx.draft.interval_max_seconds),
   rest_min_seconds:Number(ctx.draft.rest_min_seconds),
   rest_max_seconds:Number(ctx.draft.rest_max_seconds),
   delete_after_enabled:Boolean(ctx.draft.delete_after_enabled),
   ...(ctx.draft.delete_after_enabled?{delete_after_seconds:Number(ctx.draft.delete_after_seconds)}:{}),
   max_per_minute:ctx.draft.max_per_minute_enabled?Math.floor(Number(ctx.draft.max_per_minute)||0):0,
   stop_time:normalizeHmTime(ctx.draft.stop_time||''),
   show_browser:Boolean(ctx.draft.show_browser),
   resume:resumeAfter,
  };
  const origCf=String(ctx.runtime.corpus_file??ctx.runtime.task?.corpus_file??'').trim();
  const reqCf=String(ctx.draft.corpus_file||'').trim();
  if(reqCf!==origCf)body.corpus_file=reqCf;
  await api('/api/messager/adjust',body);
  delete state.adjustDrafts[ctx.slotKey];
  await refreshAll(true);
  render({force:true});
  notify(resumeAfter?'已应用调整并继续发送':'已更新暂停任务参数');
  return;
 }
 if(act==='test-notification'){
  const res=await api('/api/notifications/test',{});
  await refreshAll(true);
  notify(res.message||'测试推送已发送');
  return;
 }
 if(act==='test-proxy'){
  state.netChecking=true;
  if(!renderSystemUpdateCardOnly()){
   if(!isUserEditingInMain()&&!isPointerDown)render({force:true});
   else pendingDeferredRender=true;
  }
  try{
   const res=await api('/api/network/check',{include_github:true},{allowSoftFail:true});
   state.netCheck=res;
   const tg=res?.telegram||{};
   const gh=res?.github;
   const tlsWarn=String(res?.tls_warning||tg.tls_warning||'').trim();
   const fallback=Boolean(res?.fallback_from_direct||tg.fallback_from_direct);
   const ghBad=Boolean(gh&&gh.ok===false);
   if(!tg.ok){
    notify(res?.error||tg.error||'网络检测未通，请查看详情',true);
   }else if(tlsWarn||fallback||ghBad){
    notify(tlsWarn?'网络可用，但存在 TLS 证书复核提示':(fallback?'直连不通已自动回退本机代理，建议优化代理设置':'Telegram 畅通，但 GitHub 更新通道异常'),'warn');
   }else{
    notify('网络与代理通道畅通');
   }
  }finally{
   state.netChecking=false;
   if(!renderSystemUpdateCardOnly()){
    if(!isUserEditingInMain()&&!isPointerDown)render({force:true});
    else pendingDeferredRender=true;
   }
  }
  return;
 }
 if(act==='check-update'){
  state.checkingUpdate=true;
  if(!renderSystemUpdateCardOnly()){
   if(!isUserEditingInMain()&&!isPointerDown)render({force:true});
   else pendingDeferredRender=true;
  }
  try{
   const res=await api('/api/update/check',{},{allowSoftFail:true});
   state.updateStatus=res;
   const hasErr=Boolean(res.ok===false||res.last_error||res.error);
   notify(res.update_available?`发现新版本 v${res.latest_version}`:(res.last_error||res.error||(hasErr?'检查更新未完成':`已是最新版本 v${res.current_version||''}`)),hasErr);
  }finally{
   state.checkingUpdate=false;
   if(!renderSystemUpdateCardOnly()){
    if(!isUserEditingInMain()&&!isPointerDown)render({force:true});
    else pendingDeferredRender=true;
   }
  }
  return;
 }
 if(act==='apply-update'){
  state.applyingUpdate=true;state.applyReqInFlight=true;state.maxUpdatePct=5;
  state.reconnectingStartErr=String(state.updateStatus?.last_error||'');
  try{
   const res=await api('/api/update/apply',{async:true,auto_restart:true});
   if(res.started||res.already_running){
    state.applyingUpdate=true;
    if(res.progress)state.updateStatus={...(state.updateStatus||{}),progress:res.progress};
    const nextTarget=res.target_version||res.progress?.target_version||state.updateStatus?.latest_version||'';
    if(nextTarget)state.reconnectingTargetVer=String(nextTarget);
    await refreshAll(true);
    render({force:true});
    scheduleNextPoll();
    notify('已开始后台下载新版本');
    return;
   }
   state.applyingUpdate=false;state.maxUpdatePct=0;
   state.updateStatus={...(state.updateStatus||{}),...res};
   if(res.updated&&(res.restart_required||res.deferred_swap)){
    state.reconnectingDeadline=Date.now()+180000;
    state.reconnectingUntil=state.reconnectingDeadline;
    state.reconnectingTargetVer=String(res.applied_version||'');
    scheduleNextPoll();
   }
   await refreshAll(true);
   render({force:true});
   notify(res.updated?(res.deferred_swap?`已准备就绪并启动无锁替换器更新至 v${res.applied_version}，正在重启服务`:`已更新至 v${res.applied_version}，服务即将平滑重启并自动重连`):'当前已是最新版本');
  }catch(err){
   state.applyingUpdate=false;state.maxUpdatePct=0;
   render({force:true});
   notify(err.message,true);
  }finally{
   state.applyReqInFlight=false;
  }
  return;
 }
 if(act==='cancel-update'){
  const res=await api('/api/update/cancel',{},{allowSoftFail:true});
  await refreshAll(true);
  const reason=String(res?.reason||res?.code||'');
  const benign=['no_active_update','not_running'].includes(reason);
  const msg=res.message||res.error||(benign?'当前没有进行中的更新下载':'已请求取消更新');
  notify(msg,res.ok===false&&!benign);
  return;
 }
 if(act==='restart-service'){
  const res=await api('/api/update/restart',{});
  state.reconnectingDeadline=Date.now()+180000;
  state.reconnectingUntil=state.reconnectingDeadline;
  state.reconnectingStartErr=String(state.updateStatus?.last_error||'');
  state.reconnectingTargetVer=String(res.target_version||state.updateStatus?.applied_version||'');
  renderBanner();
  render({force:true});
  scheduleNextPoll();
  notify('服务正在平滑重启，稍后将自动重连');
  return;
 }
 if(act==='reopen-token-dialog'){
  const errEl=document.querySelector('#token-error');if(errEl){errEl.hidden=true;errEl.textContent='';}
  const dlg=document.querySelector('#token-dialog');
  if(dlg&&!dlg.open){dlg.showModal();promoteNotificationsPopover();}
  return;
 }
 if(act==='refresh-logs'){await loadLogs(false);return;}
}

const MOBILE_UI_ONLY_ACTIONS=new Set(['set-theme','close-sheet','go-tab','filter-checkin','set-status-filter','reset-automation-draft','inspect-chat','run-todo','run-account','run-chat-confirm-prompt','probe-account','reopen-token-dialog','m-start-preset','m-edit-preset','messager-preset-reserve','m-reserve-weekdays-preset','messager-adjust-step','reset-messager-adjust','messager-copy-uid']);
const MOBILE_BUSY_ALLOWED_ACTIONS=new Set(['refresh','refresh-messager','logout-token','cancel-job','cancel-update','pause-messager','resume-messager','stop-messager','apply-messager-adjust','apply-resume-messager-adjust','dismiss-messager-run','messager-open-auth-modal','messager-detect-uid','messager-sync-auth','messager-remove-auth','test-proxy','check-update','refresh-logs','cancel-qr-login','test-notification']);
const MOBILE_UPDATE_ONLY_ACTIONS=new Set(['check-update','apply-update','restart-service']);
let sheetBackdropDown=false;
let sheetFormDirty=false;
function hasDirtyProtectedSheetForm(){
 return Boolean(sheetFormDirty&&sheet?.querySelector('#m-preset-edit-form, #m-qr-pwd-form, #m-reserve-form, #messager-auth-import-form'));
}
function flushDeferredMobileRender(){
 if(isPointerDown||main?.querySelector('form[data-submitting="1"]'))return;
 if(pendingBannerRender&&!hasSelectionIn(bannerEl))renderBanner();
 if(!pendingDeferredRender||hasSelectionIn(main))return;
 const nextSig=state.status?computeStatusSig(state.status,state.messager):'';
 const nextStructSig=state.status?computeStructSig(state.status,state.messager):'';
 if(pendingDeferredPartial&&state.lastStructSig&&nextStructSig===state.lastStructSig){
  if(state.tab==='messager'&&main?.querySelector('#m-messager-runtime')){
   pendingDeferredRender=false;
   pendingDeferredPartial=false;
   if(nextSig)state.lastRenderSig=nextSig;
   renderMessagerAuthUi();
   renderMessagerRuntimeOnly();
   renderMessagerReservationsOnly();
   return;
  }
  if(state.tab==='system'&&main?.querySelector('#m-system-update-card')){
   pendingDeferredRender=false;
   pendingDeferredPartial=false;
   if(nextSig)state.lastRenderSig=nextSig;
   renderSystemUpdateCardOnly();
   return;
  }
  if(state.tab==='checkin'&&main?.querySelector('#m-checkin-list')){
   pendingDeferredRender=false;
   pendingDeferredPartial=false;
   if(nextSig)state.lastRenderSig=nextSig;
   main.querySelector('#m-checkin-list').innerHTML=checkinListHtml();
   return;
  }
 }
 if(isUserEditingInMain())return;
 pendingDeferredRender=false;
 pendingDeferredPartial=false;
 if(state.status){
  state.lastRenderSig=nextSig;
  state.lastStructSig=nextStructSig;
 }
 render({force:true});
}
document.addEventListener('pointerdown',ev=>{
 isPointerDown=true;
 if(sheet?.open&&ev.target===sheet){
  const rect=sheet.getBoundingClientRect();
  sheetBackdropDown=(ev.clientX<rect.left||ev.clientX>rect.right||ev.clientY<rect.top||ev.clientY>rect.bottom);
 }else{
  sheetBackdropDown=false;
 }
},true);
const endMobilePointer=()=>{
 isPointerDown=false;
 // 留出 110ms 窗口确保触屏 tap 的 click 事件在延迟重绘重建按钮前完整派发
 setTimeout(flushDeferredMobileRender,110);
};
document.addEventListener('pointerup',endMobilePointer,true);
document.addEventListener('pointercancel',endMobilePointer,true);
document.addEventListener('selectionchange',()=>{
 if(pendingDeferredRender||pendingBannerRender)setTimeout(flushDeferredMobileRender,60);
});
window.addEventListener('blur',()=>{endMobilePointer();sheetBackdropDown=false;});
document.addEventListener('click',ev=>{
 if(sheet?.open&&ev.target===sheet&&sheetBackdropDown){
  const rect=sheet.getBoundingClientRect();
  const outside=(ev.clientX<rect.left||ev.clientX>rect.right||ev.clientY<rect.top||ev.clientY>rect.bottom);
  sheetBackdropDown=false;
  if(outside){
   if(isQrSessionActive(state.qrLogin)){
    notify('扫码登录正在进行中，如需终止请点击「取消扫码」按钮');
    return;
   }
   if(hasDirtyProtectedSheetForm()){
    notify('表单存在未保存输入，请使用「取消」或「关闭」按钮关闭');
    return;
   }
   closeSheet();return;
  }
 }
 sheetBackdropDown=false;
 const btn=ev.target.closest('button');
 if(!btn){
  const chatCard=ev.target.closest?.('.m-row-card[data-chat-key]');
  if(chatCard&&!ev.target.closest?.('a, input, select, textarea, label, button')&&!hasSelectionIn(chatCard)){
   const row=rowByKey(chatCard.dataset.chatKey||'');
   if(row)openChatSheet(row);
  }
  return;
 }
 if(btn.disabled)return;
 if(btn.dataset.tab){
  switchTab(btn.dataset.tab).catch(e=>notify(e.message,true));
  return;
 }
 if(btn.dataset.action){
  const actKey=btn.dataset.action;
  const scopedPart=btn.dataset.account||btn.dataset.id||btn.dataset.key||btn.dataset.jti||btn.dataset.adjustSlot||'';
  const MESSAGER_CTRL_ACTIONS=new Set(['pause-messager','resume-messager','stop-messager','continue-messager','dismiss-messager-run','apply-messager-adjust','apply-resume-messager-adjust']);
  const BOT_JOB_LAUNCH_ACTIONS=new Set(['confirm-run-todo','recheck-all','confirm-run-account','recheck-account','run-chat','recheck-chat','confirm-probe-account','qr-login']);
  const isPromptOnly=MOBILE_UI_ONLY_ACTIONS.has(actKey)||(actKey==='run-chat'&&btn.dataset.fromSheet!=='1');
  const lockKey=MESSAGER_CTRL_ACTIONS.has(actKey)?`messager-ctrl::${scopedPart||'__all__'}`:(!isPromptOnly&&BOT_JOB_LAUNCH_ACTIONS.has(actKey)?'bot-job-launch':(scopedPart?`${actKey}::${scopedPart}`:actKey));
  const needLock=!isPromptOnly;
  if(needLock&&activeActionLocks.has(lockKey))return;
  const wasDisabled=btn.disabled;
  const siblingActionBtns=(needLock&&lockKey==='bot-job-launch'&&sheet?.open&&sheet.contains(btn))
   ?[...sheet.querySelectorAll('.dialog-actions button')].filter(b=>b!==btn&&b.dataset.action!=='close-sheet'&&!b.disabled)
   :[];
  if(needLock){
   activeActionLocks.add(lockKey);
   btn.disabled=true;
   btn.dataset.lgLoading='1';
   siblingActionBtns.forEach(b=>{b.disabled=true;});
  }
  handleAction(btn).catch(e=>notify(e.message,true)).finally(()=>{
   if(needLock){
    activeActionLocks.delete(lockKey);
    if(btn.isConnected)delete btn.dataset.lgLoading;
    const uBusyNow=Boolean(state.checkingUpdate||state.applyingUpdate||state.reconnectingUntil>Date.now()||state.updateStatus?.progress?.in_progress);
    const effBusyNow=state.tab==='messager'?Boolean(state.status?.busy&&!state.status?.scanning):Boolean(state.status?.busy);
    siblingActionBtns.forEach(b=>{if(b.isConnected)b.disabled=effBusyNow;});
    if(btn.isConnected){
     if(actKey==='test-notification'||actKey==='reset-automation-draft'){
      syncMobileAutomationUi();
     }else if(actKey==='refresh-logs'){
      btn.disabled=Boolean(state.logLoading);
     }else if(actKey==='apply-messager-adjust'||actKey==='apply-resume-messager-adjust'){
      const adjBox=btn.closest('.messager-adjust-box');
      const adjCtx=adjBox?findAdjustContext(adjBox.dataset.adjustSlot||''):null;
      if(adjCtx)syncAdjustBoxDom(adjBox,adjCtx.draft,adjCtx.runtime);
      else btn.disabled=wasDisabled;
     }else if(['messager-detect-uid','messager-sync-auth','messager-remove-auth'].includes(actKey)){
      renderMessagerAuthUi();
     }else{
      if(MOBILE_UPDATE_ONLY_ACTIONS.has(actKey)){
       const sBusy=Boolean(state.status?.busy||extractMessagerRuns(state.messager,state.status?.messager).some(isMessagerSlotActive));
       btn.disabled=uBusyNow||(actKey==='apply-update'||actKey==='restart-service'?sBusy:false)||wasDisabled;
      }else if(MOBILE_BUSY_ALLOWED_ACTIONS.has(actKey)){
       btn.disabled=wasDisabled;
      }else{
       btn.disabled=effBusyNow||wasDisabled;
      }
     }
    }
   }
  });
 }
});

document.addEventListener('compositionstart',()=>{composing=true;});
document.addEventListener('compositionend',ev=>{
 composing=false;
 const el=ev.target;
 if(el?.id==='m-checkin-query'){
  state.query=el.value;
  const box=main?.querySelector('#m-checkin-list');
  if(box)box.innerHTML=checkinListHtml();
 }
});

document.addEventListener('input',ev=>{
 const el=ev.target;
 if(el.id==='m-checkin-query'){
  state.query=el.value;
  if(!composing){
   const box=main?.querySelector('#m-checkin-list');
   if(box)box.innerHTML=checkinListHtml();
   else render({force:true});
  }
  return;
 }
 if(el.closest('#m-automation-form')&&state.automationDraft){
  if(el.id==='m-sch-time')state.automationDraft.time=el.value;
  syncMobileAutomationDirty();
  return;
 }
 if(el.closest('#m-preset-edit-form')){
  sheetFormDirty=true;
  const eb=sheet?.querySelector('#m-preset-edit-err');
  if(eb){eb.hidden=true;eb.textContent='';}
  if(el.name==='total_count'||el.name==='batch_size'){
   const tot=Number(sheet?.querySelector('#m-edit-total')?.value);
   const bat=Number(sheet?.querySelector('#m-edit-batch')?.value);
   const needR=Number.isInteger(tot)&&Number.isInteger(bat)&&bat>1&&bat<tot;
   const rMinInp=sheet?.querySelector('#m-edit-rest-min'),rMaxInp=sheet?.querySelector('#m-edit-rest-max');
   if(rMinInp){rMinInp.disabled=!needR;rMinInp.required=needR;}
   if(rMaxInp){rMaxInp.disabled=!needR;rMaxInp.required=needR;}
  }
 }
 if(el.closest('#m-qr-pwd-form')){
  sheetFormDirty=Boolean(String(el.value||'').length);
  if(state.qrLogin?.password_error)qrDismissedPwdErr=state.qrLogin.password_error;
  if(state.qrLogin){delete state.qrLogin._localPwdErr;state.qrLogin.password_error='';}
  const eb=sheet?.querySelector('#m-qr-pwd-err');
  if(eb){eb.hidden=true;eb.textContent='';}
 }
 if(el.closest('#m-reserve-form')){
  sheetFormDirty=true;
  const eb=sheet?.querySelector('#m-reserve-err');
  if(eb){eb.hidden=true;eb.textContent='';}
 }
 if(el.closest('#messager-auth-import-form')){
  sheetFormDirty=Boolean(String(el.value||'').trim());
  state.messagerAuthErr='';
  const eb=sheet?.querySelector('#messager-auth-err');
  if(eb){eb.hidden=true;eb.textContent='';}
 }
 if(el.dataset.adjustField){
  const ctx=findAdjustContext(el.dataset.adjustSlot||'');
  if(!ctx)return;
  const k=el.dataset.adjustField;
  if(el.type==='checkbox')ctx.draft[k]=el.checked;
  else if(el.type==='number')ctx.draft[k]=el.value===''?'':Number(el.value);
  else ctx.draft[k]=el.value;
  ctx.draft.dirty=true;
  syncAdjustBoxDom(el.closest('.messager-adjust-box'),ctx.draft,ctx.runtime);
 }
});

document.addEventListener('change',ev=>{
 const el=ev.target;
 if(el.closest('#m-preset-edit-form')){
  sheetFormDirty=true;
  const eb=sheet?.querySelector('#m-preset-edit-err');
  if(eb){eb.hidden=true;eb.textContent='';}
  if(el.name==='total_count'||el.name==='batch_size'){
   const tot=Number(sheet?.querySelector('#m-edit-total')?.value);
   const bat=Number(sheet?.querySelector('#m-edit-batch')?.value);
   const needR=Number.isInteger(tot)&&Number.isInteger(bat)&&bat>1&&bat<tot;
   const rMinInp=sheet?.querySelector('#m-edit-rest-min'),rMaxInp=sheet?.querySelector('#m-edit-rest-max');
   if(rMinInp){rMinInp.disabled=!needR;rMinInp.required=needR;}
   if(rMaxInp){rMaxInp.disabled=!needR;rMaxInp.required=needR;}
  }
 }
 if(el.closest('#m-qr-pwd-form')){
  sheetFormDirty=Boolean(String(el.value||'').length);
 }
 if(el.closest('#m-reserve-form')){
  sheetFormDirty=true;
  const eb=sheet?.querySelector('#m-reserve-err');
  if(eb){eb.hidden=true;eb.textContent='';}
 }
 if(el.closest('#messager-auth-import-form')){
  sheetFormDirty=Boolean(String(el.value||'').trim());
  state.messagerAuthErr='';
  const eb=sheet?.querySelector('#messager-auth-err');
  if(eb){eb.hidden=true;eb.textContent='';}
 }
 if(el.id==='m-start-ignore-wins'){
  const confirmBtn=sheet?.querySelector('[data-action="m-confirm-start"]');
  const errBox=sheet?.querySelector('#m-start-err');
  const blocked=el.dataset.allEnded==='1'&&!el.checked;
  if(confirmBtn)confirmBtn.disabled=blocked;
  if(errBox){
   errBox.hidden=!blocked;
   errBox.textContent=blocked?'今日所有设定时间段均已结束，请勾选「忽略今日已过时间段限制」后再启动':'';
  }
  const etaEl=sheet?.querySelector('#m-start-eta');
  if(etaEl&&state.startSheetTask){
   const zone=state.status?.automation?.settings?.timezone||'Asia/Hong_Kong';
   const nowMs=(liveServerSeconds(state.status)||Date.now()/1000)*1000;
   const src=el.checked?{...state.startSheetTask,windows_enabled:false,windows:[]}:state.startSheetTask;
   const eta=estimateMessagerCompletion(src,{nowMs,zone,startMsOverride:nowMs});
   etaEl.textContent=`${formatDuration(eta.totalSeconds)}${eta.clockText?`（约 ${eta.clockText}）`:''}`;
  }
  return;
 }
 if(el.id==='m-account-filter'){state.accountFilter=el.value;el.blur();render({force:true});return;}
 if(el.id==='m-log-level'){state.logLevel=el.value;el.blur();loadLogs(false).catch(()=>{});return;}
 if(el.id==='m-edit-stop-enabled'){const b=sheet?.querySelector('#m-edit-stop-body');if(b)b.hidden=!el.checked;const inp=sheet?.querySelector('#m-edit-stop-time');if(inp)inp.disabled=!el.checked;return;}
 if(el.id==='m-edit-mpm-enabled'){const b=sheet?.querySelector('#m-edit-mpm-body');if(b)b.hidden=!el.checked;const inp=sheet?.querySelector('#m-edit-mpm-value');if(inp){inp.disabled=!el.checked;if(el.checked&&(!Number.isInteger(Number(inp.value))||Number(inp.value)<MESSAGER_MIN_MAX_PER_MINUTE))inp.value='5';}return;}
 if(el.id==='m-edit-del-enabled'){const b=sheet?.querySelector('#m-edit-del-body');if(b)b.hidden=!el.checked;const inp=sheet?.querySelector('#m-edit-del-seconds');if(inp)inp.disabled=!el.checked;return;}
 if(el.closest('#m-reserve-form')&&el.name==='schedule_mode'){
  const w=sheet?.querySelector('#m-reserve-weekdays');
  if(w)w.hidden=el.value!=='weekly';
  return;
 }
 if(el.closest('#m-automation-form')&&state.automationDraft){
  if(el.id==='m-sch-enabled')state.automationDraft.enabled=el.checked;
  else if(el.id==='m-sch-time'){const norm=normalizeHmTime(el.value);el.value=norm;state.automationDraft.time=norm;}
  else if(el.id==='m-noti-enabled')state.automationDraft.notiEnabled=el.checked;
  else if(el.id==='m-noti-issues')state.automationDraft.notiIssues=el.checked;
  syncMobileAutomationDirty();
  return;
 }
 if(el.dataset.adjustField){
  const ctx=findAdjustContext(el.dataset.adjustSlot||'');
  if(!ctx)return;
  const k=el.dataset.adjustField;
  if(el.type==='checkbox')ctx.draft[k]=el.checked;
  else if(el.type==='number')ctx.draft[k]=el.value===''?'':Number(el.value);
  else ctx.draft[k]=el.value;
  ctx.draft.dirty=true;
  syncAdjustBoxDom(el.closest('.messager-adjust-box'),ctx.draft,ctx.runtime);
 }
});

document.addEventListener('submit',ev=>{
 const form=ev.target;
 const fid=form.id;
 if(!['token-form','m-preset-edit-form','m-reserve-form','m-automation-form','m-qr-pwd-form','messager-auth-import-form'].includes(fid))return;
 ev.preventDefault();
 if(form.dataset.submitting==='1')return;
 form.dataset.submitting='1';
 const submitBtn=form.querySelector('button[type="submit"],input[type="submit"]');
 const wasDisabled=Boolean(submitBtn?.disabled);
 if(submitBtn)submitBtn.disabled=true;
 (async()=>{
  if(fid==='token-form'){
   const tok=document.querySelector('#token-input').value.trim();
   const errEl=document.querySelector('#token-error');
   if(errEl){errEl.hidden=true;errEl.textContent='';}
   if(!tok){if(errEl){errEl.textContent='请输入访问令牌';errEl.hidden=false;}return;}
   try{
    await api('/api/status',undefined,{tokenOverride:tok});
   }catch(err){
    const errMsg=err?.status===401?'访问令牌不正确，请核对后重试':(err?.message||'访问令牌不正确或无法连接');
    if(errEl){errEl.textContent=errMsg;errEl.hidden=false;}
    return;
   }
   const rem=Boolean(document.querySelector('#token-remember')?.checked);
   saveToken(tok,rem);
   state.authBlockedMsg='';
   state.accessDeniedMsg='';
   state.last403Toast='';
   const tokInp=document.querySelector('#token-input');if(tokInp)tokInp.value='';
   if(errEl){errEl.hidden=true;errEl.textContent='';}
   delete form.dataset.submitting;
   document.querySelector('#token-dialog').close();
   const okTok=await refreshAll(true);
   if(okTok)await ensureTabData(state.tab,{skipMessagerIfLoaded:true});
   render({force:true});
   return;
  }
  if(fid==='m-preset-edit-form'){
   const fd=new FormData(form);
   const pid=form.dataset.presetId;
   const errBox=form.querySelector('#m-preset-edit-err');
   const showErr=msg=>{if(errBox){errBox.hidden=false;errBox.textContent=msg;errBox.scrollIntoView({block:'nearest'});}else throw new Error(msg);};
   const stopOn=Boolean(form.querySelector('#m-edit-stop-enabled')?.checked);
   const stopVal=stopOn?normalizeHmTime(fd.get('stop_time')):'';
   if(stopOn&&!/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(stopVal))return showErr('最晚停止时间须为 HH:MM（00:00–23:59）');
   const mpmOn=Boolean(form.querySelector('#m-edit-mpm-enabled')?.checked);
   const mpmVal=mpmOn?Number(fd.get('max_per_minute')):0;
   if(mpmOn&&(!Number.isInteger(mpmVal)||mpmVal<MESSAGER_MIN_MAX_PER_MINUTE||mpmVal>MESSAGER_MAX_PER_MINUTE)){
    return showErr(`每分钟发送上限须为 ${MESSAGER_MIN_MAX_PER_MINUTE}–${MESSAGER_MAX_PER_MINUTE} 之间的整数`);
   }
   const list=copy(state.messager?.tasks||[]);
   const idx=list.findIndex(t=>t.id===pid);
   if(idx<0)return showErr('找不到目标方案');
   if(stopOn&&Boolean(list[idx].reservation?.enabled)){
    const rStart=normalizeHmTime(list[idx].reservation?.start_time||'');
    const rEnd=normalizeHmTime(list[idx].reservation?.end_time||'');
    if(/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(rStart)&&/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(rEnd)){
     const toMin=hm=>Number(hm.slice(0,2))*60+Number(hm.slice(3,5));
     const sm=toMin(rStart),em=toMin(rEnd),stm=toMin(stopVal);
     const span=(em>sm)?(em-sm):(em+1440-sm);
     const stopOff=(stm>=sm)?(stm-sm):(stm+1440-sm);
     if(stopOff===0||stopOff<span){
      return showErr(stopOff===0?`最晚停止时间（${stopVal}）不能与预约开始时间相同`:`最晚停止时间（${stopVal}）早于预约启动窗口结束时间（${rEnd}），请调晚停止时间`);
     }
    }
   }
   const maxTotal=Number(state.messager?.guardrails?.max_total_count)||MESSAGER_MAX_TOTAL;
   const totVal=Number(fd.get('total_count'));
   const batchVal=Number(fd.get('batch_size'));
   const iMin=Number(fd.get('interval_min_seconds'));
   const iMax=Number(fd.get('interval_max_seconds'));
   const rawRMin=String(fd.get('rest_min_seconds')??'').trim();
   const rawRMax=String(fd.get('rest_max_seconds')??'').trim();
   const rMin=rawRMin===''?NaN:Number(rawRMin);
   const rMax=rawRMax===''?NaN:Number(rawRMax);
   if(!Number.isInteger(totVal)||totVal<1||totVal>maxTotal)return showErr(`计划总条数须为 1–${maxTotal} 之间的整数`);
   if(!Number.isInteger(batchVal)||batchVal<1||batchVal>MESSAGER_MAX_BATCH)return showErr(`每批连续条数须为 1–${MESSAGER_MAX_BATCH} 之间的整数`);
   if(!Number.isInteger(iMin)||iMin<MESSAGER_MIN_INTERVAL||iMin>MESSAGER_MAX_INTERVAL)return showErr(`句间最短时间须为 ${MESSAGER_MIN_INTERVAL}–${MESSAGER_MAX_INTERVAL} 之间的整数`);
   if(!Number.isInteger(iMax)||iMax<iMin||iMax>MESSAGER_MAX_INTERVAL)return showErr('句间最长时间须为大于等于最短时间的整数');
   const needRest=batchVal>1&&batchVal<totVal;
   if(needRest){
    if(!Number.isInteger(rMin)||rMin<MESSAGER_REST_MIN_FLOOR||rMin>MESSAGER_MAX_REST_SECONDS)return showErr(`批间最短休息须为 ${MESSAGER_REST_MIN_FLOOR}–${MESSAGER_MAX_REST_SECONDS} 之间的整数`);
    if(!Number.isInteger(rMax)||rMax<rMin||rMax>MESSAGER_MAX_REST_SECONDS)return showErr('批间最长休息须为大于等于最短休息的整数');
   }
   const origRMin=Number.isInteger(Number(list[idx].rest_min_seconds))&&Number(list[idx].rest_min_seconds)>=MESSAGER_REST_MIN_FLOOR&&Number(list[idx].rest_min_seconds)<=MESSAGER_MAX_REST_SECONDS?Number(list[idx].rest_min_seconds):MESSAGER_DEFAULT_REST_MIN;
   const origRMax=Number.isInteger(Number(list[idx].rest_max_seconds))&&Number(list[idx].rest_max_seconds)>=origRMin&&Number(list[idx].rest_max_seconds)<=MESSAGER_MAX_REST_SECONDS?Number(list[idx].rest_max_seconds):Math.max(origRMin,MESSAGER_DEFAULT_REST_MAX);
   const validOptionalRest=Number.isInteger(rMin)&&Number.isInteger(rMax)&&rMin>=MESSAGER_REST_MIN_FLOOR&&rMin<=MESSAGER_MAX_REST_SECONDS&&rMax>=rMin&&rMax<=MESSAGER_MAX_REST_SECONDS;
   const effRMin=needRest?rMin:(validOptionalRest?rMin:origRMin);
   const effRMax=needRest?rMax:(validOptionalRest?rMax:origRMax);
   if(list[idx].windows_enabled&&Array.isArray(list[idx].windows)&&list[idx].windows.length){
    const winSum=list[idx].windows.reduce((acc,w)=>acc+Math.max(0,Number(w?.count)||0),0);
    if(totVal<winSum)return showErr(`总发送条数（${totVal}）不能小于各时间段配额之和（${winSum}）`);
   }
   const delOn=Boolean(form.querySelector('#m-edit-del-enabled')?.checked);
   let delSec=list[idx].delete_after_seconds;
   if(delOn){
    const rawDel=String(fd.get('delete_after_seconds')??'').trim();
    const parsedDel=rawDel===''?NaN:Number(rawDel);
    if(!Number.isInteger(parsedDel)||parsedDel<MESSAGER_MIN_DELETE_AFTER||parsedDel>MESSAGER_MAX_DELETE_AFTER){
     return showErr(`发送后自动撤回秒数须为 ${MESSAGER_MIN_DELETE_AFTER}–${MESSAGER_MAX_DELETE_AFTER} 之间的整数`);
    }
    delSec=parsedDel;
   }
   const updated={
    ...list[idx],
    name:String(fd.get('name')||'').trim()||list[idx].name,
    total_count:totVal,
    batch_size:batchVal,
    interval_min_seconds:iMin,
    interval_max_seconds:iMax,
    rest_min_seconds:effRMin,
    rest_max_seconds:effRMax,
    max_per_minute_enabled:mpmOn,
    max_per_minute:mpmOn?mpmVal:0,
    stop_time_enabled:stopOn,
    stop_time:stopVal,
    delete_after_enabled:delOn,
    delete_after_seconds:delSec,
    join_checkin:Boolean(form.querySelector('input[name="join_checkin"]')?.checked),
   };
   if(updated.reservation&&typeof updated.reservation==='object')updated.reservation={...updated.reservation,stop_time:stopVal};
   list[idx]=updated;
   const mySheetSeq=sheetOpenSeq;
   try{
    const saved=await api('/api/messager/tasks',{tasks:list});
    ++messagerReqSeq;
    state.messager=saved;
    state.messagerSig='';
    closeSheetIf(mySheetSeq);
    await refreshAll(true);
    render({force:true});
    notify('方案参数已保存');
   }catch(err){showErr(err.message);}
   return;
  }
  if(fid==='m-reserve-form'){
   const fd=new FormData(form);
   const pid=form.dataset.presetId;
   const errBox=form.querySelector('#m-reserve-err');
   const showErr=msg=>{if(errBox){errBox.hidden=false;errBox.textContent=msg;errBox.scrollIntoView({block:'nearest'});}else throw new Error(msg);};
   const startTime=normalizeHmTime(fd.get('start_time'));
   const endTime=normalizeHmTime(fd.get('end_time'));
   if(!/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(startTime)||!/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(endTime)){
    return showErr('启动时间窗须为 HH:MM（00:00–23:59）');
   }
   if(startTime===endTime){
    return showErr('预约开始时间与结束时间不能相同');
   }
   const mode=String(fd.get('schedule_mode')||'once');
   const weekdays=mode==='weekly'?[...form.querySelectorAll('input[name="weekdays"]:checked')].map(el=>Number(el.value)):[];
   if(mode==='weekly'&&!weekdays.length)return showErr('每周预约请至少选择一天');
   const checkinSch=resolveCheckinSchedule(state.messager,null,state.status);
   if(checkinSch.enabled){
    const gap=windowCheckinGapMinutes(startTime,endTime,checkinSch.time);
    if(gap!==null&&gap<MESSAGER_CHECKIN_BUFFER_MINUTES){
     return showErr(`预约启动窗（${startTime}–${endTime}）须与每日定时签到（${checkinSch.time}）至少间隔 ${MESSAGER_CHECKIN_BUFFER_MINUTES} 分钟（请避开 ${checkinSch.avoid_start}–${checkinSch.avoid_end}）`);
    }
   }
   const targetTask=(state.messager?.tasks||[]).find(t=>t.id===pid);
   const checkStop=normalizeHmTime(targetTask?.stop_time||targetTask?.reservation?.stop_time||'');
   if(/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(checkStop)){
    const toMin=hm=>Number(hm.slice(0,2))*60+Number(hm.slice(3,5));
    const sm=toMin(startTime),em=toMin(endTime),stm=toMin(checkStop);
    const span=(em>sm)?(em-sm):(em+1440-sm);
    const stopOff=(stm>=sm)?(stm-sm):(stm+1440-sm);
    if(stopOff===0||stopOff<span){
     return showErr(stopOff===0?`方案最晚停止时间（${checkStop}）不能与预约开始时间相同`:`方案最晚停止时间（${checkStop}）早于预约启动窗口结束时间（${endTime}），请先调晚停止时间或调整预约窗`);
    }
   }
   const mySheetSeq=sheetOpenSeq;
   try{
    const resSaved=await api('/api/messager/reserve',{
     preset_id:pid,
     schedule_mode:mode,
     start_time:startTime,
     end_time:endTime,
     weekdays,
     random_start:Boolean(form.querySelector('input[name="random_start"]')?.checked),
    });
    ++messagerReqSeq;
    state.messager=resSaved;
    state.messagerSig='';
    closeSheetIf(mySheetSeq);
    await refreshAll(true);
    render({force:true});
    notify(`已设置预约（${startTime}–${endTime}）`);
   }catch(err){showErr(err.message);}
   return;
  }
  if(fid==='m-automation-form'){
   const a=state.automation;if(!a)return;
   const schEnabled=Boolean(form.querySelector('#m-sch-enabled')?.checked);
   const schTime=normalizeHmTime(form.querySelector('#m-sch-time')?.value);
   if(!/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(schTime))throw new Error('每日签到时间须为 HH:MM');
   if(schEnabled){
    const conflict=findCheckinScheduleConflict(schTime,a.messager_windows,30);
    if(conflict)throw new Error(`定时签到时间（${schTime}）与发言时间段（${conflict.start_time}–${conflict.end_time}）间隔不足 30 分钟`);
   }
   const payload={
    schedule:{...a.settings,enabled:schEnabled,time:schTime},
    notifications:{...a.notifications,enabled:Boolean(form.querySelector('#m-noti-enabled')?.checked),only_on_issues:Boolean(form.querySelector('#m-noti-issues')?.checked)},
    revision:a.revision,
   };
   let savedAuto=null;
   try{
    savedAuto=await api('/api/automation',payload);
   }catch(err){
    const isRevConflict=err?.code==='revision_conflict'||(err?.status===409&&/其他窗口|其他页面|配置已被.*修改|revision/i.test(String(err?.message||'')));
    if(isRevConflict){
     const fresh=await api('/api/automation').catch(()=>null);
     if(fresh){
      state.automation=fresh;
      state.automationDraft={
       enabled:Boolean(fresh?.settings?.enabled),
       time:fresh?.settings?.time||'09:00',
       notiEnabled:Boolean(fresh?.notifications?.enabled),
       notiIssues:Boolean(fresh?.notifications?.only_on_issues),
      };
      state.automationDirty=false;
      render({force:true});
      notify('检测到配置已被其他端更新，已自动重载最新配置，请核对后再保存','warn');
      return;
     }
    }
    throw err;
   }
   state.automationDirty=false;
   const nextAuto=(savedAuto&&savedAuto.settings)?savedAuto:await api('/api/automation');
   state.automation=nextAuto;
   state.automationDraft={
    enabled:Boolean(nextAuto?.settings?.enabled),
    time:nextAuto?.settings?.time||'09:00',
    notiEnabled:Boolean(nextAuto?.notifications?.enabled),
    notiIssues:Boolean(nextAuto?.notifications?.only_on_issues),
   };
   await refreshAll(true);
   render({force:true});
   notify('定时与通知设置已保存');
   return;
  }
  if(fid==='messager-auth-import-form'){
   const rawTokens=String(form.querySelector('#messager-auth-tokens-input')?.value||'').trim();
   const errEl=form.querySelector('#messager-auth-err');
   if(errEl){errEl.hidden=true;errEl.textContent='';}
   state.messagerAuthErr='';
   try{
    const res=await api('/api/messager/auth/import',{tokens:rawTokens});
    ++authRefreshSeq;
    ++messagerReqSeq;
    state.messagerSig='';
    if(res.auth){if(!state.messager)state.messager={};state.messager.auth=res.auth;state.lastRenderSig='';}
    const inp=form.querySelector('#messager-auth-tokens-input');
    if(inp)inp.value='';
    sheetFormDirty=false;
    const imp=Number(res.imported_count||0),dup=Array.isArray(res.skipped_duplicates)?res.skipped_duplicates.length:0,rej=Array.isArray(res.rejected)?res.rejected.length:0;
    const notes=[];
    if(imp>0)notes.push(`已激活 ${imp} 条`);
    if(dup>0)notes.push(`${dup} 条重复`);
    if(rej>0)notes.push(`${rej} 条无效`);
    if(rej>0&&res.rejected?.[0]?.reason)state.messagerAuthErr=`部分未导入：${res.rejected[0].reason}`;
    delete form.dataset.submitting;
    renderMessagerAuthUi({forceModal:true});
    notify(notes.join(' · ')||'已校验授权码');
   }catch(err){
    state.messagerAuthErr=err.message;
    if(errEl){errEl.textContent=err.message;errEl.hidden=false;errEl.scrollIntoView({block:'nearest'});}
    else notify(err.message,true);
   }
   return;
  }
  if(fid==='m-qr-pwd-form'){
   const pwd=String(form.querySelector('#m-qr-pwd-input')?.value||'');
   if(!pwd)throw new Error('请输入两步验证密码');
   const sessionRef=state.qrLogin;
   qrStateEpoch++;
   stopQrPoll();
   qrPasswordSubmitting=true;
   qrDismissedPwdErr='';
   if(state.qrLogin){state.qrLogin.password_submitting=true;state.qrLogin.password_error='';delete state.qrLogin._localPwdErr;}
   renderQrSheetBody(state.qrLogin);
   try{
    const snap=await api('/api/web_login/password',{password:pwd},{timeoutMs:35000});
    if(!sheet?.open||state.qrLogin!==sessionRef)return;
    const nextSnap={...snap,account:snap.account||sessionRef?.account||''};
    if(QR_ACTIVE_STATUSES.has(String(nextSnap.status||'')))nextSnap.password_submitting=false;
    state.qrLogin=nextSnap;
    qrPasswordSubmitting=false;
    renderQrSheetBody(nextSnap);
    if(QR_ACTIVE_STATUSES.has(String(nextSnap.status||''))){
     if(nextSnap.password_error){
      const inp=sheet?.querySelector('#m-qr-pwd-input');if(inp){inp.value='';inp.focus();}
      sheetFormDirty=false;
     }
     stopQrPoll();
     qrPollTimer=setTimeout(()=>pollQrLogin().catch(()=>{}),1200);
    }else{
     await refreshAll(true);
     if(nextSnap.status==='completed')notify('登录成功，会话已保存');
    }
   }catch(err){
    qrPasswordSubmitting=false;
    if(!sheet?.open||state.qrLogin!==sessionRef)return;
    if(state.qrLogin){state.qrLogin.password_submitting=false;state.qrLogin.password_error=err.message;state.qrLogin._localPwdErr=err.message;}
    renderQrSheetBody(state.qrLogin);
    const inp=sheet?.querySelector('#m-qr-pwd-input');if(inp)inp.focus();
    if(isQrSessionActive(state.qrLogin)){
     stopQrPoll();
     qrPollTimer=setTimeout(()=>pollQrLogin().catch(()=>{}),1200);
    }
   }finally{
    qrPasswordSubmitting=false;
   }
  }
 })().catch(err=>notify(err.message,true)).finally(()=>{
  delete form.dataset.submitting;
  if(submitBtn&&submitBtn.isConnected)submitBtn.disabled=(fid==='m-qr-pwd-form'&&Boolean(state.qrLogin?.password_submitting))?true:wasDisabled;
 });
});

document.addEventListener('focusout',ev=>{
 composing=false;
 const el=ev?.target;
 if(!el)return;
 const isAdjustStop=el.dataset?.adjustField==='stop_time';
 const isReserveTime=Boolean(el.closest?.('#m-reserve-form')&&(el.name==='start_time'||el.name==='end_time'));
 if(el.id==='m-edit-stop-time'||isReserveTime||isAdjustStop){
  const pad=normalizeHmTime(el.value);
  if(/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(pad)&&pad!==el.value){
   el.value=pad;
   if(isAdjustStop){
    const box=el.closest('.messager-adjust-box');
    const ctx=box?findAdjustContext(box.dataset.adjustSlot||''):null;
    if(ctx){ctx.draft.stop_time=pad;ctx.draft.dirty=true;syncAdjustBoxDom(box,ctx.draft,ctx.runtime);}
   }
  }
 }
});

if(main)main.addEventListener('focusout',ev=>{
 const target=ev?.target;
 if(target?.id==='m-sch-time'&&state.automationDraft){
  const norm=normalizeHmTime(target.value);
  if(norm&&norm!==target.value){
   target.value=norm;
   state.automationDraft.time=norm;
   syncMobileAutomationDirty();
  }
 }
 if(!pendingDeferredRender&&!pendingBannerRender)return;
 setTimeout(flushDeferredMobileRender,0);
});

if(sheet)sheet.addEventListener('cancel',ev=>{
 if(isQrSessionActive(state.qrLogin)){
  ev.preventDefault();
  notify('扫码登录正在进行中，如需终止请点击「取消扫码」按钮');
  return;
 }
 if(hasDirtyProtectedSheetForm()){
  ev.preventDefault();
  notify('表单存在未保存输入，请使用「取消」或「关闭」按钮关闭');
 }
});
if(sheet)sheet.addEventListener('close',()=>{
 sheetFormDirty=false;
 sheet.style.transform='';
 sheet.style.transition='';
 unwindSheetHistory();
 const activeQr=isQrSessionActive(state.qrLogin);
 const wasAuthOpen=Boolean(state.messagerAuthOpen);
 qrStateEpoch++;
 qrPasswordSubmitting=false;
 stopQrPoll();
 state.qrLogin=null;
 state.qrPrevStatus=undefined;
 state.qrPrevSeq=undefined;
 state.qrPollFailCount=0;
 state.startSheetTask=null;
 state.messagerAuthOpen=false;
 state.messagerAuthErr='';
 state._lastAuthSheetHtml='';
 if(activeQr)api('/api/cancel',{}).catch(()=>{}).finally(()=>refreshAll(true).catch(()=>{}));
 if(wasAuthOpen&&state.tab==='messager')render({force:true});
 if(state.pendingProbeResult){
  const pr=state.pendingProbeResult;
  state.pendingProbeResult=null;
  setTimeout(()=>{if(!sheet?.open)showProbeResultSheet(pr);},0);
 }
});

// 移动端返回键（popstate）优先关闭已打开的底部抽屉，并遵循扫码/脏表单保护
window.addEventListener('popstate',()=>{
 if(pendingSheetBacks>0){
  pendingSheetBacks--;
  if(sheet?.open&&!sheetHistoryPushed&&!history.state?.mSheet){
   try{history.pushState({mSheet:true},'',location.href);sheetHistoryPushed=true;}catch{}
  }
  return;
 }
 if(!sheet?.open){
  sheetHistoryPushed=false;
  return;
 }
 const cancelEv=new Event('cancel',{cancelable:true});
 const allowed=sheet.dispatchEvent(cancelEv);
 if(!allowed){
  try{history.pushState({mSheet:true},'',location.href);sheetHistoryPushed=true;}catch{}
  return;
 }
 sheetHistoryPushed=false;
 closeSheet();
});

// 底部抽屉顶部抓手/标题栏下拉关闭手势
if(sheet){
 let dragY0=0,dragDy=0,draggingSheet=false,dragPointerId=null;
 sheet.addEventListener('pointerdown',ev=>{
  if(!sheet.open||ev.button!==0)return;
  if(!ev.target?.closest?.('.m-sheet-grab, .dialog-heading'))return;
  if(ev.target.closest('button, a, input, select, textarea'))return;
  if(sheet.scrollTop>4)return;
  draggingSheet=true;
  dragPointerId=ev.pointerId;
  dragY0=ev.clientY;
  dragDy=0;
  try{sheet.setPointerCapture?.(ev.pointerId);}catch{}
 });
 sheet.addEventListener('pointermove',ev=>{
  if(!draggingSheet||ev.pointerId!==dragPointerId)return;
  const dy=ev.clientY-dragY0;
  if(dy<=0){dragDy=0;sheet.style.transform='';return;}
  dragDy=dy;
  sheet.style.transform=`translateY(${Math.round(dy)}px)`;
 });
 const finishSheetDrag=ev=>{
  if(!draggingSheet||(ev?.pointerId!==undefined&&ev.pointerId!==dragPointerId))return;
  const pid=dragPointerId;
  draggingSheet=false;
  dragPointerId=null;
  const dy=dragDy;
  dragDy=0;
  try{if(pid!==null)sheet.releasePointerCapture?.(pid);}catch{}
  sheet.style.transform='';
  if(dy>72){
   const cancelEv=new Event('cancel',{cancelable:true});
   const allowed=sheet.dispatchEvent(cancelEv);
   if(allowed){
    closeSheet();
    return;
   }
  }
 };
 const cancelSheetDrag=ev=>{
  if(!draggingSheet||(ev?.pointerId!==undefined&&ev.pointerId!==dragPointerId))return;
  const pid=dragPointerId;
  draggingSheet=false;
  dragPointerId=null;
  dragDy=0;
  try{if(pid!==null)sheet.releasePointerCapture?.(pid);}catch{}
  sheet.style.transform='';
 };
 sheet.addEventListener('pointerup',finishSheetDrag);
 sheet.addEventListener('pointercancel',cancelSheetDrag);
}

if(window.visualViewport){
 const vvBaseByOrient={portrait:0,landscape:0};
 const syncVisualViewport=()=>{
  const vv=window.visualViewport;
  if(!vv)return;
  const h=Math.max(240,Math.round(vv.height));
  const offsetBottom=Math.max(0,Math.round(window.innerHeight-vv.height-vv.offsetTop));
  document.documentElement.style.setProperty('--vv-height',`${h}px`);
  document.documentElement.style.setProperty('--vv-offset-bottom',`${offsetBottom}px`);
  const orientKey=window.innerWidth>window.innerHeight?'landscape':'portrait';
  const ae=document.activeElement;
  const textEditing=Boolean(ae&&main?.contains(ae)&&!ae.closest('dialog')&&(ae.tagName==='TEXTAREA'||(ae.tagName==='INPUT'&&!['checkbox','radio','button','submit','reset','range','color'].includes(String(ae.type||'text').toLowerCase()))));
  if(!textEditing&&offsetBottom<40){
   vvBaseByOrient[orientKey]=Math.max(vvBaseByOrient[orientKey]||0,h,Math.round(window.innerHeight||0));
  }
  const baseH=vvBaseByOrient[orientKey]||Math.round(window.innerHeight||0);
  const shrunk=offsetBottom>120||(baseH>0&&(baseH-vv.height)>120&&vv.height<baseH*0.78);
  document.body.classList.toggle('is-kb-open',Boolean(textEditing&&shrunk));
 };
 window.visualViewport.addEventListener('resize',syncVisualViewport,{passive:true});
 window.visualViewport.addEventListener('scroll',syncVisualViewport,{passive:true});
 window.addEventListener('orientationchange',()=>setTimeout(syncVisualViewport,120),{passive:true});
 document.addEventListener('focusin',()=>setTimeout(syncVisualViewport,40),true);
 document.addEventListener('focusout',()=>setTimeout(syncVisualViewport,60),true);
 syncVisualViewport();
}

window.addEventListener('beforeunload',ev=>{
 if(state.automationDirty||hasDirtyProtectedSheetForm()){
  ev.preventDefault();
  ev.returnValue='';
 }
});

function scheduleNextPoll(){
 clearTimeout(pollTimer);
 if(document.hidden)return;
 const reconnecting=state.reconnectingUntil>Date.now();
 const updating=Boolean(state.applyingUpdate||state.updateStatus?.progress?.in_progress||reconnecting);
 const active=Boolean(state.status?.busy||extractMessagerRuns(state.messager,state.status?.messager).some(isMessagerSlotActive));
 const baseMs=updating?1000:(active?2500:10000);
 const ms=pollFailCount>0
  ?(reconnecting?Math.min(2500,1000*Math.pow(1.5,Math.min(pollFailCount-1,3))):Math.min(12000,1500*Math.pow(2,Math.min(pollFailCount-1,4))))
  :baseMs;
 pollTimer=setTimeout(()=>{runMobilePoll().catch(()=>{});},ms);
}

async function runMobilePoll(){
 if(document.hidden)return;
 if(pollInFlight){scheduleNextPoll();return;}
 if(!getSavedToken()&&(document.querySelector('#token-dialog')?.open||state.authBlockedMsg)){scheduleNextPoll();return;}
 pollInFlight=true;
 try{await refreshAll(true);}finally{pollInFlight=false;scheduleNextPoll();}
}

document.addEventListener('visibilitychange',()=>{
 if(document.hidden){
  clearTimeout(pollTimer);
 }else{
  clearTimeout(pollTimer);
  if(!getSavedToken()&&(document.querySelector('#token-dialog')?.open||state.authBlockedMsg)){
   scheduleNextPoll();
   return;
  }
  if(Date.now()-lastLoadedAt>1500&&!pollInFlight){
   pollInFlight=true;
   refreshAll(true).catch(()=>{}).finally(()=>{pollInFlight=false;scheduleNextPoll();});
  }else{
   scheduleNextPoll();
  }
 }
});

window.addEventListener('hashchange',()=>{
 const prevTab=state.tab;
 const hadTok=handleMobileHash();
 const tabChanged=state.tab!==prevTab;
 if(sheet?.open&&tabChanged){
  if(isQrSessionActive(state.qrLogin)||hasDirtyProtectedSheetForm()){
   state.tab=prevTab;
   try{history.replaceState(null,'',`${location.pathname}${location.search}#${prevTab}`);}catch{}
   syncTabbarUi();
   notify(isQrSessionActive(state.qrLogin)?'扫码登录正在进行中，请先完成或点击「取消扫码」':'表单存在未保存输入，请先关闭或保存当前面板');
   return;
  }
  closeSheet();
 }
 const seq=++tabReqSeq;
 syncTabbarUi();
 if(tabChanged){
  composing=false;
  pendingDeferredRender=false;
  render({force:true});
  window.scrollTo({top:0,behavior:'instant'});
 }
 if(hadTok){
  state.authBlockedMsg='';
  const dlg=document.querySelector('#token-dialog');
  if(dlg?.open)dlg.close();
  (async()=>{
   const ok=await refreshAll(true);
   if(seq!==tabReqSeq)return;
   if(ok)await ensureTabData(state.tab);
   if(seq===tabReqSeq){if(!isUserEditingInMain()&&!isPointerDown)render({force:true});else pendingDeferredRender=true;}
  })();
 }else{
  ensureTabData(state.tab).then(()=>{if(seq===tabReqSeq){if(!isUserEditingInMain()&&!isPointerDown)render({force:true});else pendingDeferredRender=true;}});
 }
});

setInterval(()=>{
 if(!document.hidden&&state.tab==='messager'){
  const zone=state.status?.automation?.settings?.timezone||'Asia/Hong_Kong';
  const nowMs=(liveServerSeconds(state.status)||Date.now()/1000)*1000;
  const runs=extractMessagerRuns(state.messager,state.status?.messager);
  if(runs.some(r=>isMessagerSlotActive(r)||r?.next_send_at||r?.next_auto_retry_at)){
   const box=main?.querySelector('#m-messager-runtime');
   if(box&&!box.hidden&&!isPointerDown&&!hasSelectionIn(box)){
    patchMessagerCountdowns(box,runs,zone,nowMs);
   }
  }
  const upcoming=Array.isArray(state.messager?.upcoming_reservations)?state.messager.upcoming_reservations:(Array.isArray(state.status?.messager?.upcoming_reservations)?state.status.messager.upcoming_reservations:[]);
  if(upcoming.length){
   const resBox=main?.querySelector('#m-messager-reservations');
   if(resBox&&!resBox.hidden&&!isPointerDown&&!hasSelectionIn(resBox)){
    patchReservationCountdowns(resBox,nowMs);
   }
  }
 }
},1000);

const tokDlgEl=document.querySelector('#token-dialog');
if(tokDlgEl)tokDlgEl.addEventListener('close',()=>{
 if(!getSavedToken()&&state.authBlockedMsg)renderBanner();
});
initTheme();
setUnauthorizedHandler(msg=>lockMobileWorkspace(msg));
handleMobileHash();
await refreshAll(true);
const lockedOut=Boolean(!state.status||state.authBlockedMsg||state.accessDeniedMsg||(document.querySelector('#token-dialog')?.open&&!getSavedToken()));
if(!lockedOut)await ensureTabData(state.tab,{skipMessagerIfLoaded:true});
try{
 const upgradedVer=sessionStorage.getItem('checkin_upgraded_ver');
 if(upgradedVer){
  sessionStorage.removeItem('checkin_upgraded_ver');
  notify(`已更新并重连至 v${upgradedVer}`);
 }
}catch{}
render({force:true});
scheduleNextPoll();
