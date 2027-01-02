import {api,download,uploadFile,hydrateAuthImages,clearAuthImageCache,notify,promoteNotificationsPopover,copy,esc,icon,button,pages,flatten,keyOf,option,range,words,normalizeValue,actionsOf,lines,formatTime,isRunnableTodo,getSavedToken,clearSavedToken,saveToken,consumeHashToken,syncLockButton,handleUnauthorized,setUnauthorizedHandler,proxyCheckResultHtml} from './core.js';
import {inspector,accountsView,groupEditor,topicEditor,imagePreviewStripHtml,historyView,statsView,logsView,logsBodyHtml} from './views.js';
import {automationView,cloudDiagnoseHtml,updateLiveCardHtml,scheduleConflictHtml,parseTimeParts,renderTimezoneList,tzOffset,timePopoverHtml,timezonePopoverHtml,findCheckinScheduleConflict,windowCheckinGapMinutes} from './automation.js';
import {messagerView,createMessagerDraft,evaluateMessagerRisk,parseMessagerMessages,cleanMessagerMessages,extractMessagerRuns,findMessagerRunForAccount,isMessagerSlotActive,hasAvailableLocalCorpus,messagerPrecheckHtml,messagerTopicsFieldHtml,messagerRuntimeCardHtml,patchMessagerCountdowns,patchReservationCountdowns,messagerReservationsBarHtml,messagerPresetsHtml,messagerTargetProbeHtml,messagerWindowsListHtml,messagerWindowsSummaryText,messagerAuthBarHtml,messagerAuthModalHtml,messagerAccountAuthInfo,nextWindowSuggestion,resolveCheckinSchedule,suggestMessagerName,generateMessagerCorpus,splitCoherentText,inspectWindowStatusForNow,isMessagerDraftDirty,normalizeSchemeReservation,normalizeWeekdays,formatWeekdaysLabel,estimateMessagerCompletion,formatDuration,messagerAdjustSlotKey,buildMessagerAdjustDraft,validateMessagerAdjustDraft,normalizeHhmmInput,WEEKDAY_OPTIONS,MESSAGER_DEFAULT_DELETE_AFTER,MESSAGER_MAX_WINDOWS,MESSAGER_MAX_TOTAL,MESSAGER_MAX_POOL,MESSAGER_MAX_CORPUS_FILE_LINES,MESSAGER_MAX_MSG_LEN,MESSAGER_MIN_MAX_PER_MINUTE,MESSAGER_MAX_PER_MINUTE,MESSAGER_CHECKIN_BUFFER_MINUTES} from './messager.js';
import {workbench,syncLinkedMessagerDom} from './workbench.js';
import {initTheme,setTheme} from './theme.js';
import {qrSvgMarkup} from './qrcode.js';

const main=document.querySelector('#main'),modal=document.querySelector('#modal'),chooser=document.querySelector('#chooser');
const state={page:'overview',status:null,statusError:'',selected:null,checkedOverview:new Set(),query:'',accountFilter:'',filter:'all',focus:false,kindFilter:'',methodFilter:'',structureFilter:'',systemFilter:'',catalogOpen:false,
 cfg:null,draft:null,configError:'',revision:null,dirty:false,origins:new WeakMap(),accountIndex:0,checkedGroups:new Set(),globalOpen:false,groupQuery:'',
 history:null,historyError:'',historyFilter:{q:'',account:'',status:'',from:'',to:''},historyPage:1,stats:null,statsError:'',statsDays:30,logs:null,logsError:'',logLevel:'',logQuery:'',logAutoFollow:true,editor:null,
 chooser:{dialogs:[],folders:[],checked:new Set(),query:'',folder:'',loading:false,error:''},chooserTarget:'accounts',chooserMode:'',pendingPlan:null,pendingDelete:null,dismissedJobKey:null,
 automation:null,automationDraft:null,automationError:'',automationKey:'',automationClearKey:false,prevNotifyEnabled:false,automationScope:'all',automationDirty:false,testingNotification:false,
 automationExtra:null,lowResourceMode:true,autoUpdate:null,messagerMaxConcurrency:3,automationAdvOpen:false,automationHasExtApi:false,automationExtDirty:false,automationExtBaseline:null,updateStatus:null,updateLiveSig:'',checkingUpdate:false,applyingUpdate:false,applyReqInFlight:false,maxUpdatePct:0,authBlockedMsg:'',exportingCloud:false,cloudExportIncludeMessager:false,cloudExportIncludeHistory:true,
 messager:null,messagerDraft:null,messagerError:'',messagerAdjustDrafts:{},pendingCorpusDeleteId:'',pendingMessagerSwitch:null,messagerTopics:null,messagerTopicsLoading:false,messagerTopicsError:'',messagerTopicReq:null,messagerPrevActive:false,messagerPrevSig:'',messagerProbe:null,messagerProbeReq:0,messagerAuthSyncing:false,messagerAuthDetecting:'',messagerAuthOpen:false,messagerAuthErr:'',_lastAuthModalHtml:'',
 pendingMessagerPresetId:null,pendingStartPresetId:null,pendingStartFromDirty:false,
 openPicker:null,tzQuery:'',tzShowAll:false,lastStartedJobId:null,qrLogin:null,cloudDiagnose:null,cloudDiagnosing:false,testingProxyDraft:false,testingProxyCloud:false,draftProxyCheckResult:null,cloudProxyCheckResult:null,importingCloud:false,effectiveLowResourceMode:true,bootId:'',reconnectingUntil:0,reconnectingDeadline:0,reconnectingStartErr:'',reconnectingTargetVer:'',reconnectingForRemoteAccess:false};
const reqSeq={status:0,history:0,stats:0,logs:0,nav:0,messager:0,proxyDraft:0,proxyCloud:0,config:0,automation:0};
let authEpoch=0;
let composing=false;
let messagerFetching=false;
let isPointerDown=false;
let lastPointerDownEl=null;
let pendingOverviewRender=false;
let pendingBannerUpdate=false;
let pendingLogsRender=false;
let pendingLogsFullRender=false;
let pendingMessagerPresetsRender=false;
let pendingMessagerRuntimeRender=false;
let pendingMessagerResRender=false;
let pendingMessagerPrecheckRender=false;
let enablingRemoteAccess=false;
let qrPollTimer=null;
let qrPollInFlight=0;
let qrPollFailCount=0;
let qrPasswordSubmitting=false;
let qrDismissedPwdErr='';
let qrStateEpoch=0;
let pollInFlight=false;
let tzSearchTimer=null;
const activeActionLocks=new Set();
let bootAppVersion='';

function normalizeHmTime(v){
 return normalizeHhmmInput(v);
}
function filterVisibleCheckedGroups(){
 const groups=state.draft?.accounts?.[state.accountIndex]?.groups||[];
 const q=(state.groupQuery||'').trim().toLocaleLowerCase();
 if(!q)return;
 const visible=new Set(groups.map((g,i)=>({g,i})).filter(({g})=>[g.title,g.chat,g.topic,g.share_group].filter(Boolean).join(' ').toLocaleLowerCase().includes(q)).map(({i})=>i));
 for(const idx of [...state.checkedGroups]){if(!visible.has(idx))state.checkedGroups.delete(idx);}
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

function hasSelectionIn(container){
 const sel=window.getSelection();
 if(!sel||sel.isCollapsed||!sel.toString().trim()||!container)return false;
 for(let i=0;i<sel.rangeCount;i++){
  const range=sel.getRangeAt(i);
  const ancestor=range.commonAncestorContainer;
  if(ancestor&&(ancestor===container||container.contains(ancestor)))return true;
  try{if(range.intersectsNode(container))return true;}catch{}
 }
 return false;
}

function actionLockKey(el){
 if(!el||!el.dataset)return '';
 const actKey=el.dataset.action||'';
 const scopedPart=el.dataset.account||el.dataset.id||el.dataset.key||el.dataset.jti||el.dataset.adjustSlot||'';
 return scopedPart?`${actKey}::${scopedPart}`:actKey;
}

function syncOverviewMessager(){
 if(state.page!=='overview'||!state.status)return false;
 const mSummary=state.status.messager||{};
 const mTasks=Array.isArray(mSummary.tasks_summary)?mSummary.tasks_summary:[];
 const linkedMessager=mTasks.filter(t=>t.join_checkin&&(!state.accountFilter||t.account===state.accountFilter));
 const queuedIds=new Set(Array.isArray(mSummary.queued_ids)?mSummary.queued_ids:[]);
 const mActive=Boolean(mSummary.active);
 const busy=Boolean(state.status.busy);
 const {zone,nowMs}=messagerClockContext();
 return syncLinkedMessagerDom(main,linkedMessager,mSummary,mActive,queuedIds,busy,zone,nowMs,hasSelectionIn,el=>activeActionLocks.has(actionLockKey(el)));
}

function isEditingFormInMain(){
 const ae=document.activeElement;
 return Boolean(composing||state.openPicker||(ae&&main.contains(ae)&&ae.matches('input,textarea,select')));
}

function lockWorkspaceDom(msg){
 // 递增全部请求序列号与认证代际，防止锁屏前在途 200 慢响应或待弹体检窗口覆写锁屏界面泄露敏感数据
 authEpoch++;
 for(const k of Object.keys(reqSeq))reqSeq[k]++;
 chooserReqSeq++;
 qrStateEpoch++;
 state.messagerProbeReq=(state.messagerProbeReq||0)+1;
 state.messagerTopicReq=Symbol();
 state._pendingProbeResult=null;
 state.pendingMessagerSwitch=null;
 stopQrPoll();state.qrLogin=null;
 clearAuthImageCache();
 if(modal.open)closeModal();
 if(chooser.open)chooser.close();
 state.status=null;state.statusError='';state.cfg=null;state.draft=null;state.configError='';state.messager=null;state.messagerDraft=null;state.messagerError='';state.history=null;state.stats=null;state.logs=null;state.automation=null;state.automationDraft=null;state.automationError='';state.updateStatus=null;
 state.dirty=false;state.automationDirty=false;state.checkedOverview.clear();state.checkedGroups.clear();
 pendingOverviewRender=false;pendingMessagerRender=false;pendingLogsRender=false;pendingLogsFullRender=false;pendingMessagerPresetsRender=false;pendingMessagerRuntimeRender=false;pendingMessagerResRender=false;pendingMessagerPrecheckRender=false;
 state.authBlockedMsg=msg;
 document.querySelector('#connection').textContent='等待访问令牌验证';
 document.querySelector('.connection-dot')?.classList.add('offline');
 const lastUpd=document.querySelector('#last-update');if(lastUpd)lastUpd.textContent='';
 const rtEl=document.querySelector('#sidebar-runtime');if(rtEl)rtEl.textContent='已锁定 · 等待验证';
 syncDraftIndicator();
 banner();
 main.innerHTML=`<section class="panel"><div class="empty-state"><h3>工作台已锁定</h3><p>${esc(msg)}</p><div class="empty-actions">${button('reopen-token-dialog','输入访问令牌',{primary:true,iconName:'shield'})}</div></div></section>`;
}

function syncAccountsGroupSelectionDom(){
 const account=state.draft?.accounts?.[state.accountIndex];
 if(!account||state.page!=='accounts')return;
 const checks=[...main.querySelectorAll('[data-group-check]')];
 checks.forEach(cb=>{
  const idx=Number(cb.dataset.groupCheck);
  cb.checked=state.checkedGroups.has(idx);
 });
 const selectAll=main.querySelector('[data-control="select-all-groups"]');
 if(selectAll){
  selectAll.disabled=!checks.length;
  selectAll.checked=checks.length>0&&checks.every(cb=>state.checkedGroups.has(Number(cb.dataset.groupCheck)));
 }
 const bulkBar=main.querySelector('.bulk-bar');
 if(bulkBar){
  bulkBar.hidden=!state.checkedGroups.size;
  const label=bulkBar.querySelector(':scope > span');
  if(label)label.textContent=`已选 ${state.checkedGroups.size} 个会话`;
 }
}

function flushDeferredUiUpdates(){
 if(isPointerDown||main.querySelector('form[data-submitting="1"]'))return;
 if(pendingBannerUpdate){
  const bEl=document.querySelector('#job-banner');
  if(!bEl||!hasSelectionIn(bEl)){pendingBannerUpdate=false;banner();}
 }
 if(pendingMessagerRender){
  if(state.page==='messager'&&!composing){
   if(!isEditingFormInMain()&&!hasSelectionIn(main)){pendingMessagerRender=false;render();if(modal.open&&state.messagerAuthOpen)renderMessagerAuthBarOnly();}
  }else{
   pendingMessagerRender=false;
  }
 }
 if(pendingMessagerPresetsRender){
  if(state.page==='messager'&&state.messager&&state.messagerDraft){
   const presetsEl=main.querySelector('#messager-presets');
   if(!presetsEl||(!hasSelectionIn(presetsEl)&&!presetsEl.contains(document.activeElement))){
    pendingMessagerPresetsRender=false;
    renderMessagerAuthBarOnly();
   }
  }else{
   pendingMessagerPresetsRender=false;
  }
 }
 if(pendingMessagerRuntimeRender){
  if(state.page==='messager'&&state.messager){
   const card=main.querySelector('#messager-runtime-card');
   if(!card||!hasSelectionIn(card)){
    pendingMessagerRuntimeRender=false;
    renderMessagerRuntimeCard();
   }
  }else{
   pendingMessagerRuntimeRender=false;
  }
 }
 if(pendingMessagerResRender){
  if(state.page==='messager'&&state.messager){
   const bar=main.querySelector('#messager-reservations-bar');
   if(!bar||(!hasSelectionIn(bar)&&!bar.contains(document.activeElement))){
    pendingMessagerResRender=false;
    renderMessagerReservationsBar();
   }
  }else{
   pendingMessagerResRender=false;
  }
 }
 if(pendingMessagerPrecheckRender){
  if(state.page==='messager'&&state.messagerDraft){
   const box=main.querySelector('#messager-precheck');
   if(!box||(!hasSelectionIn(box)&&!box.contains(document.activeElement))){
    pendingMessagerPrecheckRender=false;
    syncMessagerPrecheck();
   }
  }else{
   pendingMessagerPrecheckRender=false;
  }
 }
 if(pendingOverviewRender){
  if(state.page==='overview'&&!composing){
   const ae=document.activeElement;
   const selectFocused=Boolean(ae&&main.contains(ae)&&ae.tagName==='SELECT');
   if(!hasSelectionIn(main)&&!selectFocused&&!state.openPicker){pendingOverviewRender=false;render();}
  }else{
   pendingOverviewRender=false;
  }
 }
 if(pendingLogsRender){
  if(state.page==='logs'&&!composing){
   const bodyHost=main.querySelector('#logs-body');
   const box=main.querySelector('.log-output');
   if(!box||!hasSelectionIn(box)){
    pendingLogsRender=false;
    if(pendingLogsFullRender&&!isEditingFormInMain()){
     pendingLogsFullRender=false;
     render();
     if(state.logAutoFollow)scrollLogsBottom();
    }else if(bodyHost){
     pendingLogsFullRender=false;
     const prevScroll=box?box.scrollTop:0;
     const nearBottom=!box||(box.scrollHeight-box.scrollTop-box.clientHeight<=40);
     bodyHost.innerHTML=logsBodyHtml(state);
     if(state.logAutoFollow&&nearBottom)scrollLogsBottom();
     else{const nb=main.querySelector('.log-output');if(nb)nb.scrollTop=prevScroll;}
    }
   }
  }else{
   pendingLogsRender=false;
   pendingLogsFullRender=false;
  }
 }
}

let pendingMessagerRender=false;
let pendingEditorRedraw=false;
let chooserReqSeq=0;
function resetMessagerTransientContext({clearTarget=false}={}){
 state.messagerProbeReq=(state.messagerProbeReq||0)+1;
 state.messagerTopicReq=Symbol();
 state.messagerTopics=null;
 state.messagerTopicsError='';
 state.messagerTopicsLoading=false;
 state.messagerProbe=null;
 if(clearTarget&&state.messagerDraft){
  state.messagerDraft.chat='';
  state.messagerDraft.title='';
  state.messagerDraft.folder='';
  state.messagerDraft.is_forum=false;
  state.messagerDraft.topic='';
  state.messagerDraft.topic_id='';
 }
}
function selectAccount(index){
 state.accountIndex=Math.max(0,Math.min(index,Math.max(0,(state.draft?.accounts?.length||1)-1)));
 state.checkedGroups.clear();
 state.groupQuery='';
}

function syncExecutionButtons(){
 const busy=state.status?.busy,accounts=state.status?.accounts||[],rows=flatten(state.status);
 const hasAccounts=accounts.length>0;
 const visibleOverviewKeys=new Set([...main.querySelectorAll('[data-overview-check]')].map(x=>x.dataset.overviewCheck));
 main.querySelectorAll('[data-action="run"],[data-action="run-chat"],[data-action="run-selected-chats"],[data-action="run-account"],[data-action="run-account-filter"],[data-action="recheck"],[data-action="recheck-all"],[data-action="recheck-selected-chats"],[data-action="probe"],[data-action="probe-chat"]').forEach(el=>{
  let unavailable=busy||(state.page==='accounts'&&state.dirty);
  const action=el.dataset.action;
  if(action==='run')unavailable||=!rows.some(r=>isRunnableTodo(r,rows));
  if(action==='run-selected-chats')unavailable||=!rows.some(r=>{const k=keyOf(r);return state.checkedOverview.has(k)&&visibleOverviewKeys.has(k);});
  if(action==='recheck-selected-chats')unavailable||=!rows.some(r=>{const k=keyOf(r);return state.checkedOverview.has(k)&&visibleOverviewKeys.has(k)&&r.confirm!=='success'&&r.can_recheck;});
  if(action==='run-account-filter')unavailable||=!state.accountFilter||!rows.some(r=>r.account===state.accountFilter&&isRunnableTodo(r,rows));
  if(action==='run-account'){const accObj=accounts.find(a=>a.name===el.dataset.account);unavailable||=!accObj||accObj.enabled===false;}
  if(action==='recheck')unavailable||=!selectedRow(el.dataset.key)?.can_recheck;
  if(action==='recheck-all')unavailable||=!rows.some(r=>(!state.accountFilter||r.account===state.accountFilter)&&r.enabled!==false&&r.account_enabled!==false&&r.confirm!=='success'&&r.can_recheck);
  if(action==='probe')unavailable||=(!rows.some(r=>!state.accountFilter||r.account===state.accountFilter)&&!(state.accountFilter?accounts.some(a=>a.name===state.accountFilter):hasAccounts));
  el.disabled=!!unavailable||activeActionLocks.has(actionLockKey(el));
 });
}
function isMessagerDirty(){
 return isMessagerDraftDirty(state.messagerDraft,state.messager?.tasks||[]);
}
function syncDraftIndicator(){
 const el=document.querySelector('#draft-indicator'),msgDirty=isMessagerDirty();
 if(el){
  const hasDirty=Boolean(state.dirty||state.automationDirty||msgDirty);
  el.hidden=!hasDirty;
  const dirtyNames=[state.dirty?'账号规则':'',state.automationDirty?'定时通知':'',msgDirty?'群聊发言':''].filter(Boolean);
  if(dirtyNames.length)el.textContent=`${dirtyNames.join('、')}有未保存修改 · 去保存`;
 }
 for(const [id,isDirty] of [['#nav-accounts',state.dirty],['#nav-automation',state.automationDirty],['#nav-messager',msgDirty]]){
  const navBtn=document.querySelector(id);if(!navBtn)continue;
  const dot=navBtn.querySelector('.nav-dirty-dot');
  if(isDirty&&!dot){const span=document.createElement('span');span.className='nav-dirty-dot';span.setAttribute('aria-hidden','true');navBtn.append(span);}
  else if(!isDirty&&dot)dot.remove();
 }
}
function syncActivityRows(){
 main.querySelectorAll('[data-row-key]').forEach(el=>{
  const [account,chat]=JSON.parse(el.dataset.rowKey),progress=state.status?.progress?.[account];
  const active=!!(state.status?.busy&&progress?.chat===chat),stage=el.querySelector('.row-stage');
  el.classList.toggle('is-running',active);
  if(stage){stage.hidden=!active;stage.textContent=active?'进行中 · '+progress.stage+sendElapsed(progress):'';}
 });
}
function sendElapsed(progress){return progress?.sent_at?' · 发送后 '+Math.max(0,Math.floor((state.status?.server_time||Date.now()/1000)-progress.sent_at))+' 秒':'';}
function activeConversation(){
 if(!state.status?.busy||!['checkin','recheck','probe'].includes(state.status.job?.mode))return null;
 for(const [account,item] of Object.entries(state.status.progress||{})){
  if(!item.chat||['已完成','已取消'].includes(item.stage))continue;
  const row=flatten(state.status).find(row=>row.account===account&&row.chat===item.chat);
  if(row)return row;
 }
 return null;
}
function stableJson(value){
 if(Array.isArray(value))return '['+value.map(v=>stableJson(v)).join(',')+']';
 if(value&&typeof value==='object'){
  const keys=Object.keys(value).filter(k=>value[k]!==undefined).sort();
  return '{'+keys.map(k=>JSON.stringify(k)+':'+stableJson(value[k])).join(',')+'}';
 }
 return JSON.stringify(value);
}
function canonicalCfgSnapshot(raw){
 if(!raw||typeof raw!=='object')return {};
 const snap=copy(raw);
 delete snap._revision;
 delete snap._effective_low_resource_mode;
 if(typeof snap.web_proxy==='string')snap.web_proxy=snap.web_proxy.trim();
 if(!snap.web_proxy)delete snap.web_proxy;
 if(typeof snap.web_proxy_host==='string')snap.web_proxy_host=snap.web_proxy_host.trim();
 if(!snap.web_proxy_host)delete snap.web_proxy_host;
 if(typeof snap.web_browser_channel==='string')snap.web_browser_channel=snap.web_browser_channel.trim();
 if(!snap.web_browser_channel)delete snap.web_browser_channel;
 if(!snap.reply_mode||snap.reply_mode==='reply_only')delete snap.reply_mode;
 if(!snap.web_headless)delete snap.web_headless;
 if(!snap.reply_second_pass)delete snap.reply_second_pass;
 if(!snap.skip_proxy_preflight)delete snap.skip_proxy_preflight;
 const effLowRes=snap.low_resource_mode!==undefined?Boolean(snap.low_resource_mode):Boolean(state.effectiveLowResourceMode);
 snap.low_resource_mode=effLowRes;
 if(Array.isArray(snap.success_keywords)&&!snap.success_keywords.length)delete snap.success_keywords;
 if(Array.isArray(snap.fail_keywords)&&!snap.fail_keywords.length)delete snap.fail_keywords;
 snap.group_delay_seconds=range(snap.group_delay_seconds,[1,3]);
 snap.account_delay_seconds=range(snap.account_delay_seconds,[0,0]);
 if(snap.reply_wait_seconds===6||snap.reply_wait_seconds===''||snap.reply_wait_seconds===null)delete snap.reply_wait_seconds;
 if(Array.isArray(snap.accounts)){
  snap.accounts=snap.accounts.map(a=>{
   const acc={...a};
   if(acc.enabled!==false)delete acc.enabled;
   if(typeof acc.web_proxy==='string')acc.web_proxy=acc.web_proxy.trim();
   if(!acc.web_proxy)delete acc.web_proxy;
   if(Array.isArray(acc.groups)){
    acc.groups=acc.groups.map(g=>{
     const grp={...g};
     if(grp.enabled!==false)delete grp.enabled;
     if(grp.reply_wait_seconds===''||grp.reply_wait_seconds===null||grp.reply_wait_seconds===undefined)delete grp.reply_wait_seconds;
     if(!grp.share_group){delete grp.share_group;delete grp.primary;}
     return grp;
    });
   }
   return acc;
  });
 }
 return snap;
}
function syncConfigDirty(){
 if(!state.draft||!state.cfg)return false;
 const dirty=stableJson(canonicalCfgSnapshot(state.draft))!==stableJson(canonicalCfgSnapshot(state.cfg));
 state.dirty=dirty;
 syncDraftIndicator();
 main.querySelectorAll('.save-state').forEach(el=>el.textContent=dirty?'草稿有未保存修改，保存后才会对签到任务生效':'所有配置已保存');
 const bar=main.querySelector('.save-bar');
 if(bar){
  bar.classList.toggle('is-dirty',dirty);
  const acts=bar.querySelector('.actions');
  const disc=acts?.querySelector('[data-action="discard-config"]');
  if(dirty&&acts&&!disc)acts.insertAdjacentHTML('afterbegin',button('discard-config','放弃草稿'));
  else if(!dirty&&disc)disc.remove();
 }
 syncExecutionButtons();
 return dirty;
}
function markDirty(){
 syncConfigDirty();
}
function isMessagerBlockedByJob(accountName=''){
 const st=state.status;
 if(!st?.busy)return false;
 if(!st.scanning)return true;
 const scanAcc=String(st.job?.scan_account||'').trim();
 if(!scanAcc)return true;
 return !accountName||scanAcc===String(accountName||'').trim();
}
function messagerReqScope(el){
 const acc=el?.dataset?.account||'';
 const rid=el?.dataset?.runId||'';
 if(!acc||acc==='__all__')return {};
 return {account:acc,...(rid?{run_id:rid}:{})};
}
function activeMessagerAccountsSet(){
 const live=state.status?.messager;
 if(Array.isArray(live?.active_accounts)&&live.active_accounts.length)return new Set(live.active_accounts);
 const runs=extractMessagerRuns(state.messager,live);
 return new Set(runs.filter(isMessagerSlotActive).map(r=>r.account).filter(Boolean));
}
function isDraftAccountActive(){
 const live=state.status?.messager;
 const runs=extractMessagerRuns(state.messager,live);
 const cleanupBusy=Boolean(live?.cleanup_mode||runs.some(r=>r.cleanup_mode&&isMessagerSlotActive(r)));
 if(cleanupBusy)return true;
 const acc=state.messagerDraft?.account||'';
 const run=findMessagerRunForAccount(runs,acc,live);
 if(run)return isMessagerSlotActive(run);
 return Boolean(!runs.length&&live?.active&&(!live.account||!acc||live.account===acc));
}
function messagerRunsSig(live,payload){
 const runs=extractMessagerRuns(payload,live);
 const meta={
  tasks:(Array.isArray(live?.tasks_summary)?live.tasks_summary:[]).map(t=>[t.id||'',t.name||'',t.account||'',t.chat||'',t.topic||'',t.today_sent||0,t.total_count||0,Boolean(t.join_checkin),t.stop_time||'',t.max_per_minute||0,t.batch_size||0,t.interval_min_seconds||0,t.interval_max_seconds||0,t.rest_min_seconds||0,t.rest_max_seconds||0,Boolean(t.delete_after_enabled),t.delete_after_seconds||0,t.corpus_file||'',Boolean(t.windows_enabled),t.reservation||null]),
  res:(Array.isArray(live?.upcoming_reservations)?live.upcoming_reservations:[]).map(r=>[r.task_id||'',r.window_id||'',r.active_now?1:0,r.start_time||'',r.end_time||'',r.stop_time||'',r.schedule_mode||'',r.weekday_label||'',r.anchor_date||'',Number(r.count||0)]),
  queued:Array.isArray(live?.queued_ids)?live.queued_ids:[],
  auth:live?.auth_sig||'',
  corpus:live?.corpus_sig||'',
 };
 if(runs.length){
  return JSON.stringify({n:runs.length,rows:runs.map(r=>{
   return [r.account,r.run_id,r.status,String(r.phase||''),String(r.stop_reason||''),String(r.risk_error||''),Boolean(r.cleanup_mode),Boolean(r.sending_finished),Boolean(r.sending_now),Boolean(r.can_adjust),Number(r.adjustable_remaining||0),Array.isArray(r.unmet_conditions)?r.unmet_conditions.length:0,Number(r.sent_count||0),Number(r.total_count||0),Number(r.deleted_count||0),Number(r.pending_delete_count||0),Boolean(r.pause_requested),Number(r.queued_count||0),String(r.corpus_file||''),Number(r.batch_size||0),Number(r.interval_min_seconds||0),Number(r.interval_max_seconds||0),Number(r.rest_min_seconds||0),Number(r.rest_max_seconds||0),Number(r.max_per_minute??r.task?.max_per_minute??0),Boolean(r.delete_after_enabled),Number(r.delete_after_seconds||0),Boolean(r.show_browser),String(r.stop_time||r.hard_stop_time||''),Boolean(r.recoverable_failure),Number(r.auto_retry_count||0),String(r.next_auto_retry_at||'')];
  }),meta});
 }
 return JSON.stringify({n:0,idle:[live?.run_id||'',live?.status||'idle',String(live?.phase||''),String(live?.stop_reason||''),String(live?.risk_error||''),Boolean(live?.cleanup_mode),Boolean(live?.sending_now),Boolean(live?.can_adjust),Number(live?.sent_count||0),Number(live?.deleted_count||0),Number(live?.pending_delete_count||0),Number(live?.queued_count||0),String(live?.corpus_file||''),Number(live?.max_per_minute||0),String(live?.stop_time||live?.hard_stop_time||''),Boolean(live?.recoverable_failure),Number(live?.auto_retry_count||0),String(live?.next_auto_retry_at||'')],meta});
}

function syncNavigationDom(){
 const nav=document.querySelector('#navigation');
 if(!nav)return;
 const msgDirty=isMessagerDirty();
 const updNav=state.updateStatus||state.status?.update_status||{};
 const entries=Object.entries(pages);
 const existingBtns=[...nav.querySelectorAll('button[data-page]')];
 if(existingBtns.length!==entries.length||entries.some(([key],i)=>existingBtns[i]?.dataset.page!==key)){
  nav.innerHTML=entries.map(([key,[label,iconName]])=>`<button type="button" id="nav-${key}" data-page="${key}">${icon(iconName)}<span>${label}</span></button>`).join('');
 }
 for(const [key] of entries){
  const btn=nav.querySelector(`button[data-page="${key}"]`);
  if(!btn)continue;
  if(state.page===key)btn.setAttribute('aria-current','page');
  else btn.removeAttribute('aria-current');
  const updBadgeInfo=(key==='automation')
   ?(updNav.restart_required
     ?{cls:'nav-badge is-warn',title:'新版本已就绪，点击查看重启启用',text:'待重启'}
     :((updNav.update_available&&updNav.latest_version)?{cls:'nav-badge is-info',title:'发现新版本',text:'新'}:null))
   :null;
  let badgeEl=btn.querySelector('.nav-badge');
  if(updBadgeInfo){
   if(!badgeEl){badgeEl=document.createElement('span');btn.appendChild(badgeEl);}
   if(badgeEl.className!==updBadgeInfo.cls)badgeEl.className=updBadgeInfo.cls;
   if(badgeEl.title!==updBadgeInfo.title)badgeEl.title=updBadgeInfo.title;
   if(badgeEl.textContent!==updBadgeInfo.text)badgeEl.textContent=updBadgeInfo.text;
  }else if(badgeEl){
   badgeEl.remove();
  }
  const hasDirty=(key==='accounts'&&state.dirty)||(key==='automation'&&state.automationDirty)||(key==='messager'&&msgDirty);
  let dotEl=btn.querySelector('.nav-dirty-dot');
  if(hasDirty){
   if(!dotEl){dotEl=document.createElement('span');dotEl.className='nav-dirty-dot';dotEl.setAttribute('aria-hidden','true');btn.appendChild(dotEl);}
  }else if(dotEl){
   dotEl.remove();
  }
 }
}

let lastRenderedPage=null;

function selectOverviewRow(key){
 state.selected=key;
 const row=selectedRow(key);
 main.querySelectorAll('.task-table tbody tr[data-row-key]').forEach(tr=>{
  tr.classList.toggle('selected',tr.dataset.rowKey===key);
 });
 const ws=main.querySelector('.workspace');
 if(ws&&row){
  const tpl=document.createElement('template');
  tpl.innerHTML=inspector(row,Boolean(state.status?.busy)).trim();
  const nextIns=tpl.content.firstElementChild;
  const curIns=ws.querySelector('.inspector');
  if(curIns&&nextIns)curIns.replaceWith(nextIns);
  else if(nextIns)ws.appendChild(nextIns);
  if(nextIns)hydrateAuthImages(nextIns);
 }else{
  render();
  return;
 }
 syncExecutionButtons();
 syncActivityRows();
}

function syncOverviewSelectionDom(){
 const checks=[...main.querySelectorAll('[data-overview-check]')];
 const enabledChecks=checks.filter(x=>!x.disabled);
 const visibleKeys=enabledChecks.map(x=>x.dataset.overviewCheck);
 const validRowKeys=new Set(flatten(state.status).filter(r=>r.enabled!==false&&r.account_enabled!==false).map(r=>keyOf(r)));
 for(const k of [...state.checkedOverview]){if(!validRowKeys.has(k))state.checkedOverview.delete(k);}
 checks.forEach(cb=>{
  const on=!cb.disabled&&state.checkedOverview.has(cb.dataset.overviewCheck);
  cb.checked=on;
  cb.closest('tr')?.classList.toggle('is-checked',on);
 });
 const allChecked=visibleKeys.length>0&&visibleKeys.every(k=>state.checkedOverview.has(k));
 main.querySelectorAll('[data-control="select-all-overview"],[data-control="select-all-overview-mobile"]').forEach(cb=>{cb.checked=allChecked;cb.disabled=!visibleKeys.length;});
 const bulkBar=main.querySelector('#overview-bulk-bar');
 if(!bulkBar){render();return;}
 const allRows=flatten(state.status);
 const visibleSet=new Set(visibleKeys);
 const checkedRows=allRows.filter(r=>{const k=keyOf(r);return state.checkedOverview.has(k)&&visibleSet.has(k);});
 const checkedAccCount=new Set(checkedRows.map(r=>r.account)).size;
 const checkedRecheckRows=checkedRows.filter(r=>r.confirm!=='success'&&r.can_recheck);
 const busy=Boolean(state.status?.busy);
 bulkBar.hidden=!checkedRows.length;
 if(checkedRows.length){
  bulkBar.innerHTML=`<span class="overview-bulk-summary">已选 <strong>${checkedRows.length}</strong> 个群聊${checkedAccCount>1?`（跨 ${checkedAccCount} 个账号）`:checkedAccCount===1?`（${esc(checkedRows[0].account)}）`:''}</span><div class="actions">${button('run-selected-chats',`批量补签选中（${checkedRows.length}）`,{kind:'small',primary:true,iconName:'play',disabled:busy})}${checkedRecheckRows.length?button('recheck-selected-chats',`批量补查反馈（${checkedRecheckRows.length}）`,{kind:'small',iconName:'search',disabled:busy}):''}${button('clear-selected-chats','清空选择',{kind:'small ghost'})}</div>`;
 }else{
  bulkBar.innerHTML='';
 }
 syncExecutionButtons();
}

function render(){
 if(state.authBlockedMsg&&!state.status){
  syncNavigationDom();
  document.querySelector('#breadcrumb').textContent=pages[state.page][0];
  syncDraftIndicator();
  main.innerHTML=`<section class="panel"><div class="empty-state"><h3>工作台已锁定</h3><p>${esc(state.authBlockedMsg)}</p><div class="empty-actions">${button('reopen-token-dialog','输入访问令牌',{primary:true,iconName:'shield'})}</div></div></section>`;
  return;
 }
 const focused=document.activeElement?.id,selStart=document.activeElement?.selectionStart,selEnd=document.activeElement?.selectionEnd;
 const inspectorEl=main.querySelector('.inspector'),inspected=inspectorEl?.dataset.inspectedKey,evidenceOpen=inspectorEl?.querySelector('details')?.open;
 const prevScrollEl=state.page===lastRenderedPage?main.querySelector('.table-scroll'):null;
 const prevTableScrollTop=prevScrollEl?prevScrollEl.scrollTop:0;
 const prevTableScrollLeft=prevScrollEl?prevScrollEl.scrollLeft:0;
 syncNavigationDom();
 document.querySelector('#breadcrumb').textContent=pages[state.page][0];
 syncDraftIndicator();
 main.innerHTML=({overview:workbench,accounts:accountsView,messager:messagerView,automation:automationView,history:historyView,stats:statsView,logs:logsView}[state.page])(state);
 lastRenderedPage=state.page;
 if(state.page==='messager'){
  state.messagerPrevActive=isDraftAccountActive();
  state.messagerPrevSig=messagerRunsSig(state.status?.messager,state.messager);
 }
 hydrateAuthImages(main);
 syncExecutionButtons();
 syncActivityRows();
 const nextScrollEl=main.querySelector('.table-scroll');
 if(nextScrollEl&&(prevTableScrollTop||prevTableScrollLeft)){
  nextScrollEl.scrollTop=prevTableScrollTop;
  nextScrollEl.scrollLeft=prevTableScrollLeft;
 }
 const nextInspector=main.querySelector('.inspector');
 const details=nextInspector?.querySelector('details');
 if(evidenceOpen&&inspected===nextInspector?.dataset.inspectedKey&&details)details.open=true;
 if(focused){const next=document.getElementById(focused);if(next){next.focus();if(typeof selStart==='number'&&next.setSelectionRange){try{next.setSelectionRange(selStart,typeof selEnd==='number'?selEnd:selStart);}catch{}}}}
}

function bannerKeyOf(status){
 const job=status?.job;
 if(status?.cfg_error)return 'cfg:'+status.cfg_error;
 if(job)return `${job.id}:${job.status}`;
 return '';
}
function patchBannerHtml(el,cls,html){
 if(isPointerDown||hasSelectionIn(el)){pendingBannerUpdate=true;return;}
 pendingBannerUpdate=false;
 el.hidden=false;
 if(el.className!==cls)el.className=cls;
 const tpl=document.createElement('template');
 tpl.innerHTML=html.trim();
 const curHead=el.querySelector('.job-head');
 const nextHead=tpl.content.querySelector('.job-head');
 const curAct=curHead?.querySelector('.actions');
 const nextAct=nextHead?.querySelector('.actions');
 if(curHead&&nextHead&&curAct&&nextAct&&curAct.isEqualNode(nextAct)){
  const curSpan=curHead.querySelector(':scope > span'),nextSpan=nextHead.querySelector(':scope > span');
  if(curSpan&&nextSpan&&!curSpan.isEqualNode(nextSpan))curSpan.replaceWith(nextSpan.cloneNode(true));
  while(curHead.nextSibling)curHead.nextSibling.remove();
  let sib=nextHead.nextSibling;
  while(sib){el.append(sib.cloneNode(true));sib=sib.nextSibling;}
  return;
 }
 el.replaceChildren(tpl.content);
}
function banner(){
 const el=document.querySelector('#job-banner'),job=state.status?.job,key=bannerKeyOf(state.status);
 if(state.authBlockedMsg){
  patchBannerHtml(el,'job-banner is-error',`<div class="job-head"><span>${esc(state.authBlockedMsg)}</span><div class="actions">${button('reopen-token-dialog','输入令牌',{kind:'small',primary:true})}</div></div>`);
  return;
 }
 if(state.status?.busy){
  state.dismissedJobKey=null;
  const modes={checkin:'正在签到',probe:'正在只读体检',recheck:'仅补查反馈',scan:'读取会话列表',login:'等待扫码登录',qr_login:'等待网页扫码登录',cloud_export:'导出云端迁移包',cloud_diagnose:'执行环境与网络自检',messager_probe:'校验发言目标权限',detect_uid:'识别账号 UID'};
  patchBannerHtml(el,'job-banner is-running',`<div class="job-head"><span>${esc(modes[job?.mode]||'任务运行中')} · ${esc(job?.status==='queued'?'准备执行':job?.status==='cancelling'?'正在停止并释放浏览器':state.status.activity||'请稍候')} · ${job?.show_browser===false?'后台浏览器':'显示浏览器过程'}</span><div class="actions">${activeConversation()?button('follow-active','查看当前会话',{iconName:'search',kind:'small'}):''}${button('cancel','取消任务',{iconName:'stop',kind:'small',disabled:job?.status==='cancelling'})}</div></div><div class="job-accounts">${Object.entries(state.status.progress||{}).map(([name,item])=>`<span>${esc(name)} · ${esc(item.stage)} ${esc(item.name||'')}${esc(sendElapsed(item))}</span>`).join('')}</div>`);
 }else if(state.status?.cfg_error||job?.status==='failed'){
  if(state.dismissedJobKey===key){pendingBannerUpdate=false;el.hidden=true;return;}
  patchBannerHtml(el,'job-banner is-error',`<div class="job-head"><span>${esc(state.status.cfg_error||job.error||'任务失败，请查看运行日志')}</span><div class="actions">${button('go-logs','查看运行日志',{kind:'small',iconName:'terminal'})}${button('dismiss-banner','',{kind:'small ghost icon-only',iconName:'close',extra:'aria-label="关闭提示" title="关闭提示"'})}</div></div>`);
 }else if(job?.status==='completed'&&['checkin','recheck'].includes(job.mode)){
  if(state.dismissedJobKey===key){pendingBannerUpdate=false;el.hidden=true;return;}
  const unresolved=Object.values(job.retry_map||{}).reduce((total,chats)=>total+chats.length,0);
  const drafts=flatten(state.status).filter(row=>row.draft_warning).length;
  const hasWarn=Boolean(unresolved||drafts||job.notification?.ok===false);
  const notifyErr=job.notification?.ok===false?`<div class="notification-error">微信推送未完成：${esc(job.notification.error)} ${button('go-automation','检查通知设置',{kind:'small'})}</div>`:'';
  patchBannerHtml(el,'job-banner '+(hasWarn?'is-warn':'is-done'),`<div class="job-head"><span>${job.mode==='recheck'?'反馈补查':'签到任务'}已结束 · ${unresolved?`${unresolved} 个会话需要核对`:'所选范围已确认完成'}${drafts?` · ${drafts} 份原草稿恢复需处理`:''}</span><div class="actions">${unresolved||drafts?button('show-issues','查看待处理',{kind:'small',iconName:'search'}):''}${button('dismiss-banner','',{kind:'small ghost icon-only',iconName:'close',extra:'aria-label="关闭提示" title="关闭提示"'})}</div></div>${notifyErr}`);
 }else if(state.status?.messager?.active){
  const m=state.status.messager;
  state.dismissedJobKey=null;
  const liveRuns=(Array.isArray(m.runs)?m.runs:[]).filter(isMessagerSlotActive);
  if(liveRuns.length>1){
   const summaryBits=liveRuns.map(r=>`${r.account} ${Number(r.sent_count||0)}/${Number(r.total_count||0)}`).join(' · ');
   const pausableRuns=liveRuns.filter(r=>!r.cleanup_mode&&!r.sending_finished);
   const allPaused=pausableRuns.length>0&&pausableRuns.every(r=>r.status==='paused');
   const pauseCtrl=pausableRuns.length
    ?(allPaused
      ?button('resume-messager','全部继续',{kind:'small',primary:true,iconName:'play',extra:'data-account="__all__"'})
      :`${button('pause-messager','全部暂停',{kind:'small',extra:'data-account="__all__"'})}${pausableRuns.some(r=>r.status==='paused')?button('resume-messager','全部继续',{kind:'small',iconName:'play',extra:'data-account="__all__"'}):''}`)
    :'';
   patchBannerHtml(el,'job-banner '+(allPaused?'is-warn':'is-running'),`<div class="job-head"><span>多账号群聊发言并行中（${liveRuns.length} 个账号） · ${esc(summaryBits)}</span><div class="actions">${state.page!=='messager'?button('go-messager','查看发言进度',{kind:'small',iconName:'send'}):''}${pauseCtrl}${button('stop-messager','全部停止',{kind:'small',iconName:'stop',extra:'data-account="__all__"'})}</div></div>`);
  }else{
   const cur=liveRuns[0]||m;
   const isCleanup=Boolean(cur.cleanup_mode);
   const accAttr=isCleanup?'data-account="__cleanup__"':(cur.account?`data-account="${esc(cur.account)}"`:'');
   const pauseRequested=Boolean(cur.status!=='paused'&&cur.status!=='stopping'&&cur.pause_requested);
   const canPauseCur=Boolean(!isCleanup&&!cur.sending_finished);
   const title=isCleanup?'正在清理待删消息':cur.status==='paused'?'群聊发言已暂停':pauseRequested?'群聊发言正在暂停':'群聊发言进行中';
   const pauseBtn=canPauseCur
    ?(cur.status==='paused'
      ?button('resume-messager','继续发言',{kind:'small',primary:true,iconName:'play',extra:accAttr})
      :pauseRequested
       ?`${button('pause-messager','正在暂停…',{kind:'small',disabled:true,extra:accAttr})}${button('resume-messager','继续发言',{kind:'small',primary:true,iconName:'play',disabled:cur.status==='stopping',extra:accAttr})}`
       :button('pause-messager','暂停发言',{kind:'small',disabled:cur.status==='stopping',extra:accAttr}))
    :'';
   const stopLbl=isCleanup?'停止清理':'停止发言';
   patchBannerHtml(el,'job-banner '+(cur.status==='paused'?'is-warn':'is-running'),`<div class="job-head"><span>${title} · ${esc(cur.account)} → ${esc(cur.target_name||cur.chat)}${cur.topic?` (${esc(cur.topic)})`:''} · ${Number(cur.sent_count||0)}/${Number(cur.total_count||0)} · ${esc(cur.phase||'请稍候')}</span><div class="actions">${state.page!=='messager'?button('go-messager','查看发言进度',{kind:'small',iconName:'send'}):''}${pauseBtn}${button('stop-messager',stopLbl,{kind:'small',iconName:'stop',disabled:cur.status==='stopping',extra:accAttr})}</div></div>`);
  }
 }else{
  const issueRuns=extractMessagerRuns(state.messager,state.status?.messager);
  const issueRun=issueRuns.find(r=>['halted_risk','failed','interrupted'].includes(String(r?.status||''))&&r?.run_id)
   ||(['halted_risk','failed','interrupted'].includes(state.status?.messager?.status)&&state.status.messager.run_id?state.status.messager:null);
  if(issueRun){
   const mKey=`messager-issue:${issueRun.status}:${issueRun.run_id}`;
   if(state.dismissedJobKey===mKey){pendingBannerUpdate=false;el.hidden=true;return;}
   const accTag=issueRun.account?`（${esc(issueRun.account)}）`:'';
   const msgPrefix=issueRun.status==='halted_risk'?`群聊发言${accTag}已触发风控熔断停止：`:issueRun.status==='interrupted'?`群聊发言${accTag}因服务重启已中断：`:`群聊发言${accTag}执行异常停止：`;
   patchBannerHtml(el,'job-banner is-error',`<div class="job-head"><span>${msgPrefix}${esc(issueRun.risk_error||issueRun.stop_reason||issueRun.phase||'请查看详情')}</span><div class="actions">${state.page!=='messager'?button('go-messager','查看详情',{kind:'small'}):''}${button('dismiss-messager-banner','',{kind:'small ghost icon-only',iconName:'close',extra:`data-issue-key="${esc(mKey)}" aria-label="关闭提示" title="关闭提示"`})}</div></div>`);
  }else if(state.reconnectingForRemoteAccess&&state.reconnectingUntil>Date.now()){
   patchBannerHtml(el,'job-banner is-running',`<div class="job-head"><span>正在重启服务以应用局域网 / 远程监听配置，控制台将自动重连…</span><div class="actions"></div></div>`);
  }else if(state.applyingUpdate||state.status?.update_status?.progress?.in_progress||state.reconnectingUntil>Date.now()){
   const upd=state.updateStatus||state.status?.update_status||{};
   const prog=upd.progress||{};
   const reconnecting=state.reconnectingUntil>Date.now()||['restarting','swapping','deferred_swap'].includes(String(prog.phase||''));
   const rawPct=Number(prog.percent);
   const curPct=reconnecting?100:Math.round(Math.max(5,Math.min(100,Number.isFinite(rawPct)&&rawPct>0?rawPct:5)));
   state.maxUpdatePct=Math.max(state.maxUpdatePct||0,curPct);
   const pct=state.maxUpdatePct;
   const msg=reconnecting?(prog.phase_text||'正在重启并启用新版本，控制台将自动重连…'):`${prog.phase_text||'正在下载并安装新版本…'}${prog.via?` · 通道：${prog.via}`:''}`;
   const cancelAct=(!reconnecting&&prog.cancellable)?button('cancel-update',prog.cancelling?'正在取消…':'取消下载',{kind:'small ghost',iconName:'close',disabled:Boolean(prog.cancelling)}):'';
   const jumpAct=state.page!=='automation'?button('go-automation','查看升级详情',{kind:'small',iconName:'settings'}):'';
   patchBannerHtml(el,'job-banner is-running',`<div class="job-head"><span>${esc(msg)}（${pct}%）</span><div class="actions">${jumpAct}${cancelAct}</div></div>`);
  }else{
   state.maxUpdatePct=0;
   pendingBannerUpdate=false;
   el.hidden=true;
   el.className='job-banner';
  }
 }
}

const overviewStructuralSig=s=>{
 const mTasks=Array.isArray(s?.messager?.tasks_summary)?s.messager.tasks_summary:[];
 const linked=mTasks.filter(t=>t.join_checkin);
 const mRuns=Array.isArray(s?.messager?.runs)?s.messager.runs:[];
 const activeAccs=new Set((Array.isArray(s?.messager?.active_accounts)&&s.messager.active_accounts.length?s.messager.active_accounts:mRuns.filter(isMessagerSlotActive).map(r=>r.account)).filter(Boolean));
 const queuedSet=new Set(Array.isArray(s?.messager?.queued_ids)?s.messager.queued_ids:[]);
 const isWaitingRes=t=>Boolean(t?.reservation?.enabled||(t?.has_reservation&&t?.next_reservation&&!t.next_reservation.active_now));
 const visibleLinked=state.accountFilter?linked.filter(t=>t.account===state.accountFilter):linked;
 const topPending=(!s?.busy)
  ?visibleLinked.filter(t=>Math.max(0,Number(t.total_count||0)-Number(t.today_sent||0))>0&&!isWaitingRes(t)&&!activeAccs.has(t.account)&&!queuedSet.has(t.id)).length
  :0;
 return JSON.stringify({
  today:s?.today,
  accounts:s?.accounts,
  busy:Boolean(s?.busy),
  auto:{enabled:Boolean(s?.automation?.settings?.enabled),time:s?.automation?.settings?.time,tz:s?.automation?.settings?.timezone},
  notifyOk:s?.notification?.ok??null,
  linkedRoster:linked.map(t=>[t.id,t.account,t.chat,t.topic,t.name,t.title,t.total_count]),
  topPending,
 });
};

async function refreshStatus(){
 const seq=++reqSeq.status;
 try{
  const data=await api('/api/status');
  if(seq!==reqSeq.status)return;
  state.statusReceivedAt=Date.now();
  const prevVersion=bootAppVersion,prevBootId=state.bootId;
  if(data.version&&!bootAppVersion)bootAppVersion=data.version;
  if(data.boot_id)state.bootId=data.boot_id;
  if(state.reconnectingUntil>0&&data.version){
   const restarted=Boolean((prevBootId&&data.boot_id&&data.boot_id!==prevBootId)||(prevVersion&&data.version!==prevVersion));
   if(restarted){
    const targetVer=state.reconnectingTargetVer||'';
    const forRemote=Boolean(state.reconnectingForRemoteAccess);
    state.reconnectingUntil=0;state.reconnectingDeadline=0;state.reconnectingStartErr='';state.reconnectingTargetVer='';state.reconnectingForRemoteAccess=false;
    state.applyingUpdate=false;state.maxUpdatePct=0;
    if(forRemote){
     bootAppVersion=data.version;
     notify('已开启局域网/远程访问，服务已重启并更新二维码');
     if(modal.open&&modal.querySelector('#remote-qr-frame')){
      api('/api/remote-info').then(info=>{if(modal.open&&modal.querySelector('#remote-qr-frame'))modal.innerHTML=remoteMobileModalHtml(info);}).catch(()=>{});
     }
    }else{
     const updInfo=data.update_status||{};
     const swapRes=String(updInfo.last_swap_result||'');
     const swapErr=String(updInfo.last_swap_error||updInfo.last_error||'');
     const swapFailed=swapRes==='failed'||Boolean(updInfo.restart_required&&((prevVersion&&data.version===prevVersion)||(targetVer&&data.version!==targetVer)));
     if(swapFailed){
      notify(`服务已重连（v${data.version}），但更新替换未生效${swapErr?'：'+swapErr:'；请查看 logs/updater-swap.log'}`,true);
     }else if(swapRes==='succeeded_with_warning'){
      if(!(state.dirty||state.automationDirty||isMessagerDirty())){
       try{sessionStorage.setItem('checkin_upgraded_warn',JSON.stringify({ver:String(data.version),err:swapErr}));}catch{}
       location.reload();
       return;
      }
      bootAppVersion=data.version;
      notify(`已重启至 v${data.version}（带警告：${swapErr||'依赖同步未完成'}），请保存草稿后手动刷新页面`,'warn');
     }else{
      if(!(state.dirty||state.automationDirty||isMessagerDirty())){
       try{sessionStorage.setItem('checkin_upgraded_ver',String(data.version));}catch{}
       location.reload();
       return;
      }
      bootAppVersion=data.version;
      notify(`服务已重启并启用新版本 v${data.version}，当前页面有未保存草稿，请保存后手动刷新页面`);
     }
    }
   }else{
    const curUpdErr=String(data.update_status?.last_error||data.update_status?.progress?.error||'');
    const hasNewErr=Boolean(!state.reconnectingForRemoteAccess&&curUpdErr&&curUpdErr!==state.reconnectingStartErr);
    if(hasNewErr){
     state.reconnectingUntil=0;state.reconnectingDeadline=0;state.reconnectingTargetVer='';state.reconnectingForRemoteAccess=false;state.applyingUpdate=false;state.maxUpdatePct=0;
     notify(`自动更新或重启未成功：${curUpdErr}`,true);
    }else if(state.reconnectingDeadline>0&&Date.now()>state.reconnectingDeadline){
     const forRemote=Boolean(state.reconnectingForRemoteAccess);
     state.reconnectingUntil=0;state.reconnectingDeadline=0;state.reconnectingTargetVer='';state.reconnectingForRemoteAccess=false;state.applyingUpdate=false;state.maxUpdatePct=0;
     notify(forRemote?'等待远程监听重启超时，请检查端口或服务运行状态':'等待新版本重启超时，请检查 logs/updater-swap.log 或服务运行状态',true);
    }else if(!state.reconnectingForRemoteAccess&&!data.update_status?.progress?.in_progress&&!data.update_status?.restart_required&&!data.update_status?.deferred_swap){
     state.reconnectingUntil=0;state.reconnectingDeadline=0;state.reconnectingTargetVer='';
    }
   }
  }
  const changed=overviewStructuralSig(data)!==overviewStructuralSig(state.status);
  const previous=state.status?.job;
  const previousMessagerActive=Boolean(state.status?.messager?.active);
  state.status=data;
  state.statusError='';
  state.authBlockedMsg='';
  syncLockButton();
  if(data.update_status){
   const prevProg=state.updateStatus?.progress;
   state.updateStatus=data.update_status;
   const prog=data.update_status.progress||{};
   const phase=String(prog.phase||'');
   const isRestartPhase=['restarting','swapping','deferred_swap'].includes(phase);
   if(prog.in_progress&&isRestartPhase){
    if(!state.reconnectingDeadline)state.reconnectingDeadline=Date.now()+180000;
    state.reconnectingUntil=state.reconnectingDeadline;
   }
   if(state.applyingUpdate&&!state.applyReqInFlight&&!prog.in_progress){
    if(phase==='failed'||phase==='cancelled'||phase==='restart_deferred'){
     state.applyingUpdate=false;state.maxUpdatePct=0;
     notify(prog.phase_text||prog.error||(phase==='cancelled'?'已取消自动更新':phase==='restart_deferred'?'新版本已就绪，当前有任务执行已推迟重启':'自动更新未完成'),phase==='failed');
    }else if(phase==='completed'||((!phase||phase==='idle')&&!data.update_status.restart_required&&!data.update_status.deferred_swap)){
     state.applyingUpdate=false;state.maxUpdatePct=0;
    }
   }else if(isRestartPhase&&(state.applyingUpdate||!['restarting','swapping','deferred_swap'].includes(String(prevProg?.phase||'')))){
    state.applyingUpdate=false;
    if(!state.reconnectingDeadline)state.reconnectingDeadline=Date.now()+180000;
    state.reconnectingUntil=state.reconnectingDeadline;
   }
  }
  const verTag=data.version?' · v'+data.version:'';
  document.querySelector('#connection').textContent='服务已连接'+verTag;
  document.querySelector('.connection-dot').classList.remove('offline');
  const runtimeEl=document.querySelector('#sidebar-runtime');
  if(runtimeEl){
   const sch=data.automation?.settings;
   runtimeEl.textContent=sch?.enabled?`每天 ${sch.time} · 自动调度已启用`:'自动调度未启用 · 手动模式';
  }
  document.querySelector('#last-update').textContent='更新于 '+new Date().toLocaleTimeString('zh-CN',{hour12:false});
  if(data.job?.id&&!data.busy&&!['cloud_export','cloud_diagnose','scan','qr_login','messager_probe','detect_uid'].includes(data.job.mode)&&((previous&&previous.id===data.job.id&&['queued','running','cancelling'].includes(previous.status))||state.lastStartedJobId===data.job.id)){
   if(state.lastStartedJobId===data.job.id)state.lastStartedJobId=null;
   notify(data.job.status==='cancelled'?'任务已取消，已发出的消息请核对反馈':data.job.status==='failed'?data.job.error:'本轮执行结束，结果已更新',data.job.status==='failed');
   if(data.job.mode==='probe'&&data.probe?.result){
    if(modal.open){
     state._pendingProbeResult=data.probe.result;
     notify('只读体检已完成（当前窗口未关闭，关闭弹窗后可查看或再次点击查看结果）');
    }else{
     showProbe(data.probe.result);
    }
   }
  }else if(data.job?.id&&!data.busy&&state.lastStartedJobId===data.job.id){
   state.lastStartedJobId=null;
  }
  banner();
  syncExecutionButtons();
  syncActivityRows();
  syncAccountsRuntime();
  if(state.page==='automation')syncAutomationRuntime();
  if(state.page==='messager')syncMessagerRuntime();
  if(state.page==='logs'&&state.logAutoFollow&&(data.busy||data.messager?.active||previousMessagerActive||data.update_status?.progress?.in_progress||['queued','running','cancelling'].includes(previous?.status)))loadLogs({fromPoll:true}).catch(()=>{});
  if(state.page==='overview'){
   const ae=document.activeElement;
   const selectFocused=Boolean(ae&&main.contains(ae)&&ae.tagName==='SELECT');
   if(changed){
    if(composing||isPointerDown||hasSelectionIn(main)||selectFocused||state.openPicker){pendingOverviewRender=true;}
    else{pendingOverviewRender=false;render();}
   }else if(!composing&&!isPointerDown&&!hasSelectionIn(main)){
    syncOverviewMessager();
   }
  }
 }catch(error){
  if(seq===reqSeq.status){
   if(error?.status===401){
    if(enablingRemoteAccess)return;
    lockWorkspaceDom('当前会话需要有效访问令牌，请点击「输入令牌」完成验证');
    return;
   }
   if(!state.status){
    state.statusError=error?.message||'无法连接到工作台服务，请检查服务运行状态或访问权限';
   }
   const curPhase=String(state.updateStatus?.progress?.phase||'');
   const mayBeRestarting=['installing','dependencies','restarting','swapping','deferred_swap'].includes(curPhase)||Boolean(state.updateStatus?.restart_required||state.updateStatus?.deferred_swap);
   if(state.applyingUpdate||(state.updateStatus?.progress?.in_progress&&mayBeRestarting)){
    state.applyingUpdate=false;
    if(!state.reconnectingDeadline)state.reconnectingDeadline=Date.now()+180000;
    state.reconnectingUntil=state.reconnectingDeadline;
   }
   const deadlineOk=!state.reconnectingDeadline||Date.now()<=state.reconnectingDeadline;
   if(state.reconnectingUntil>Date.now()&&deadlineOk){
    document.querySelector('#connection').textContent=state.reconnectingForRemoteAccess?'正在重启服务以应用远程监听…':'服务正在重启以启用新版本…';
    document.querySelector('.connection-dot').classList.add('offline');
    banner();
    if(state.page==='automation')syncAutomationRuntime();
   }else{
    if(state.reconnectingUntil>0&&!deadlineOk)notify(state.reconnectingForRemoteAccess?'等待远程监听重启超时，请检查端口或服务运行状态':'等待新版本重启超时，请检查 logs/updater-swap.log 或服务运行状态',true);
    state.reconnectingUntil=0;state.reconnectingDeadline=0;state.reconnectingTargetVer='';state.reconnectingForRemoteAccess=false;state.maxUpdatePct=0;
    document.querySelector('#connection').textContent='连接中断：'+error.message;
    document.querySelector('.connection-dot').classList.add('offline');
    if(!state.status&&state.page==='overview'&&!state.authBlockedMsg)render();
   }
  }
 }
}

async function loadConfig(force=false){
 if(state.draft&&!force)return;
 const seq=++reqSeq.config,ep=authEpoch;
 try{
  const {_revision,_effective_low_resource_mode,...cfg}=await api('/api/config');
  if(seq!==reqSeq.config||ep!==authEpoch)return;
  cfg.accounts??=[];
  state.effectiveLowResourceMode=_effective_low_resource_mode!==undefined?Boolean(_effective_low_resource_mode):(cfg.low_resource_mode!==false);
  state.cfg=cfg;state.draft=copy(cfg);state.configError='';state.revision=_revision;state.dirty=false;state.origins=new WeakMap();
  state.draft.accounts.forEach(a=>{a.groups??=[];state.origins.set(a,a.name);});
  state.accountIndex=Math.max(0,Math.min(state.accountIndex,state.draft.accounts.length-1));
  state.checkedGroups.clear();
 }catch(err){
  if(seq!==reqSeq.config||ep!==authEpoch)return;
  if(!state.draft&&err?.status!==401)state.configError=err?.message||'读取配置失败';
  throw err;
 }
}

function syncAccountsRuntime(){
 if(state.page!=='accounts'||!state.draft)return;
 const busy=Boolean(state.status?.busy),accounts=state.status?.accounts||[];
 main.querySelectorAll('.account-card').forEach((card,idx)=>{
  const a=state.draft.accounts[idx];if(!a)return;
  const live=accounts.find(x=>x.name===state.origins.get(a));
  const loggedIn=live?.status==='上次已登录';
  const accDisabled=a.enabled===false;
  const extraMeta=(accDisabled?' · 已停用':'')+(!loggedIn&&live?.staged_session?' · 离线会话待注入':'');
  card.classList.toggle('is-disabled',accDisabled);
  const sub=card.querySelector('p');
  if(sub)sub.textContent=`${live?.status||'尚未保存或登录'} · ${a.groups?.length||0} 个会话${extraMeta}`;
  const loginBtn=card.querySelector('[data-action="login"]');
  if(loginBtn){
   loginBtn.textContent=loggedIn?'重新扫码':'扫码登录';
   loginBtn.className=loggedIn?'small ghost':'small';
   loginBtn.disabled=busy||activeActionLocks.has('login');
  }
 });
 const activeAcc=state.draft.accounts[state.accountIndex];
 const liveActive=activeAcc?accounts.find(x=>x.name===state.origins.get(activeAcc)):null;
 const clearBtn=main.querySelector('[data-action="clear-session"]');
 if(clearBtn){
  const liveLoggedIn=liveActive?.status==='上次已登录';
  clearBtn.hidden=!liveLoggedIn;
  clearBtn.disabled=busy||state.dirty||!liveLoggedIn||activeActionLocks.has('clear-session');
 }
 main.querySelectorAll('[data-action="save-config"],[data-action="delete-account"],[data-action="batch-add-groups"]').forEach(el=>{
  el.disabled=busy||activeActionLocks.has(el.dataset.action);
 });
}

async function loadMessager(resetDraft=false){
 const seq=++reqSeq.messager;
 let data;
 try{
  data=await api('/api/messager');
 }catch(err){
  if(seq===reqSeq.messager&&!state.messager&&err?.status!==401)state.messagerError=err?.message||'读取群聊发言配置失败';
  throw err;
 }
 if(seq!==reqSeq.messager)return;
 state.messagerError='';
 state.messager=data;
 if(state.pendingMessagerPresetId){
  const reqPid=state.pendingMessagerPresetId;
  state.pendingMessagerPresetId=null;
  const picked=(data.tasks||[]).find(t=>t.id===reqPid);
  if(picked){
   state.messagerDraft=createMessagerDraft(state.cfg||state.draft,state.status,picked);
   resetMessagerTransientContext();
   return;
  }
 }
 if(!state.messagerDraft||resetDraft){
  const rtStatus=data.state?.status;
  const rtActive=['running','waiting','waiting_checkin','paused','stopping'].includes(rtStatus);
  const rtTaskId=data.state?.task?.id;
  const matchingSaved=rtTaskId?(data.tasks||[]).find(t=>t.id===rtTaskId):null;
  const base=rtActive
   ?(matchingSaved||data.state?.task||data.tasks?.[0]||null)
   :(data.tasks?.[0]||data.state?.task||null);
  state.messagerDraft=createMessagerDraft(state.cfg||state.draft,state.status,base);
  resetMessagerTransientContext();
 }else{
  const accs=(state.cfg?.accounts?.length?state.cfg.accounts:state.status?.accounts)||[];
  if(state.messagerDraft.account&&accs.length&&!accs.some(a=>a.name===state.messagerDraft.account)){
   state.messagerDraft.account=accs[0].name;
   resetMessagerTransientContext({clearTarget:true});
  }
  const cfId=String(state.messagerDraft.corpus_file||'').trim();
  if(cfId&&Array.isArray(data.corpus_files)){
   const cfEntry=data.corpus_files.find(f=>String(f.id)===cfId);
   if(cfEntry){
    state.messagerDraft.corpus_file_name=cfEntry.name||'';
    state.messagerDraft.corpus_file_count=Number(cfEntry.line_count||0);
   }
  }
 }
}
function buildMessagerPayload(draft){
 const winEnabled=Boolean(draft.windows_enabled);
 const rawWins=Array.isArray(draft.windows)?draft.windows:[];
 const windows=rawWins.map((w,idx)=>{
  const smode=['manual','once','daily'].includes(String(w?.schedule_mode||'').trim().toLowerCase())
   ?String(w.schedule_mode).trim().toLowerCase()
   :(w?.daily_enabled?'daily':(w?.once_enabled?'once':'manual'));
  const rawMin=w?.min_count;
  const minCount=(rawMin===''||rawMin===null||rawMin===undefined)?0:Math.max(0,Number(rawMin)||0);
  return {
   id:String(w?.id||`win-${idx+1}`).trim()||`win-${idx+1}`,
   start_time:normalizeHmTime(w?.start_time||'20:00'),
   end_time:normalizeHmTime(w?.end_time||'22:00'),
   count:Number(w?.count),
   min_count:minCount,
   schedule_mode:winEnabled?smode:'manual',
   daily_enabled:Boolean(winEnabled&&smode==='daily'),
   once_enabled:Boolean(winEnabled&&smode==='once'),
   ...(winEnabled&&smode==='once'&&w?.once_anchor_date?{once_anchor_date:String(w.once_anchor_date)}:{})
  };
 });
 return {
  ...(draft.id?{id:draft.id}:{}),
  name:String(draft.name||'').trim()||String(draft.title||draft.chat||'').trim(),
  account:String(draft.account||'').trim(),
  chat:String(draft.chat||'').trim().replace(/^#/,''),
  title:String(draft.title||'').trim(),
  folder:String(draft.folder||'').trim(),
  is_forum:Boolean(draft.is_forum),
  topic:String(draft.topic||'').trim(),
  topic_id:String(draft.topic_id||'').trim(),
  corpus_file:String(draft.corpus_file||'').trim(),
  ...(String(draft.corpus_file||'').trim()?{
   corpus_file_name:String(draft.corpus_file_name||''),
   corpus_file_count:Number(draft.corpus_file_count||0),
   messages:[],
  }:{
   messages:parseMessagerMessages(draft.messagesText),
  }),
  order:draft.order==='sequential'?'sequential':'random',
  mode:winEnabled?'window':'interval',
  windows_enabled:winEnabled,
  windows,
  total_count:Number(draft.total_count),
  interval_min_seconds:Number(draft.interval_min_seconds),
  interval_max_seconds:Number(draft.interval_max_seconds),
  batch_size:Number(draft.batch_size||10),
  ...(()=>{
   const tot=Number(draft.total_count),bs=Number(draft.batch_size||10);
   let rMin=Number(draft.rest_min_seconds||300),rMax=Number(draft.rest_max_seconds||600);
   if(Number.isFinite(tot)&&Number.isFinite(bs)&&bs>=tot){
    if(!Number.isFinite(rMin)||rMin<1||!Number.isFinite(rMax)||rMax<1||rMin>rMax){rMin=300;rMax=600;}
   }
   return {rest_min_seconds:rMin,rest_max_seconds:rMax};
  })(),
  start_time:windows[0]?.start_time||normalizeHmTime(draft.start_time||'20:00'),
  end_time:windows[0]?.end_time||normalizeHmTime(draft.end_time||'22:00'),
  daily_enabled:Boolean(winEnabled&&windows.some(w=>w.daily_enabled)),
  once_enabled:Boolean(winEnabled&&windows.some(w=>w.once_enabled)),
  stop_time_enabled:Boolean(draft.stop_time_enabled),
  stop_time:draft.stop_time_enabled?normalizeHmTime(draft.stop_time||'23:00'):'',
  reservation:(()=>{const r=normalizeSchemeReservation(draft.reservation);r.stop_time=draft.stop_time_enabled?normalizeHmTime(draft.stop_time||'23:00'):'';return r;})(),
  delete_after_enabled:Boolean(draft.delete_after_enabled),
  delete_after_seconds:draft.delete_after_enabled?Number(draft.delete_after_seconds||MESSAGER_DEFAULT_DELETE_AFTER):MESSAGER_DEFAULT_DELETE_AFTER,
  max_per_minute:draft.max_per_minute_enabled?Math.floor(Number(draft.max_per_minute)||0):0,
  join_checkin:Boolean(draft.join_checkin),
  show_browser:Boolean(draft.show_browser),
 };
}
function parseMessagerWinPicker(kind){
 const m=/^messager-win-(start|end)-(\d+)$/.exec(String(kind||''));
 if(!m)return null;
 return {field:m[1]==='start'?'start_time':'end_time',index:Number(m[2]),inputSel:`#${kind}`};
}
function renderMessagerWindowsOnly(){
 if(state.page!=='messager'||!state.messagerDraft)return;
 const draft=state.messagerDraft;
 const msgActive=isDraftAccountActive();
 const bodyEl=main.querySelector('[data-messager-windows-body]');
 if(bodyEl)bodyEl.hidden=!draft.windows_enabled;
 const listEl=main.querySelector('#messager-windows-list');
 const maxTotal=Number(state.messager?.guardrails?.max_total_count)||MESSAGER_MAX_TOTAL;
 if(listEl)listEl.innerHTML=messagerWindowsListHtml(draft,state.openPicker,msgActive,maxTotal);
 syncMessagerPrecheck();
}
function renderMessagerAuthBarOnly({forceModal=false}={}){
 const bar=main.querySelector('#messager-auth-bar');
 const authBusy=Boolean(state.status?.busy||state.status?.scanning);
 if(bar&&state.messager){
  const html=messagerAuthBarHtml(state.messager,state.messagerDraft?.account||'',{busy:authBusy,syncing:Boolean(state.messagerAuthSyncing),detectingAcc:state.messagerAuthDetecting||''});
  bar.hidden=!html;
  bar.innerHTML=html;
 }
 const presetsEl=main.querySelector('#messager-presets');
 if(state.page==='messager'&&presetsEl&&state.messagerDraft&&state.messager){
  if(isPointerDown||hasSelectionIn(presetsEl)||presetsEl.contains(document.activeElement)){
   pendingMessagerPresetsRender=true;
  }else{
   pendingMessagerPresetsRender=false;
   const {zone,nowMs}=messagerClockContext();
   const live=state.status?.messager;
   const summaryMap=new Map((live?.tasks_summary||[]).map(x=>[x.id,x]));
   presetsEl.innerHTML=messagerPresetsHtml(state.messager.tasks||[],Boolean(state.status?.busy&&!state.status?.scanning),state.messagerDraft.id||'',state.messager.today_task_counts||{},live?.queued_ids||[],{zone,nowMs,summaryMap,activeAccounts:activeMessagerAccountsSet(),messagerPayload:state.messager});
  }
 }
 if(modal.open&&state.messagerAuthOpen&&state.messager&&(forceModal||!modal.querySelector('#messager-auth-import-form[data-submitting="1"]'))){
  const modalHtml=messagerAuthModalHtml(state.messager,{closeAction:'close-modal',busy:authBusy,syncing:Boolean(state.messagerAuthSyncing),detectingAcc:state.messagerAuthDetecting||'',error:state.messagerAuthErr||''});
  if(modalHtml!==state._lastAuthModalHtml){
   const prevInp=modal.querySelector('#messager-auth-tokens-input');
   const savedDraft=prevInp?.value||'';
   const savedSelStart=typeof prevInp?.selectionStart==='number'?prevInp.selectionStart:null;
   const savedSelEnd=typeof prevInp?.selectionEnd==='number'?prevInp.selectionEnd:savedSelStart;
   const prevScroll=modal.scrollTop;
   const focusId=modal.contains(document.activeElement)?document.activeElement.id:'';
   modal.innerHTML=modalHtml;
   state._lastAuthModalHtml=modalHtml;
   const nextInp=modal.querySelector('#messager-auth-tokens-input');
   if(nextInp&&savedDraft)nextInp.value=savedDraft;
   modal.scrollTop=prevScroll;
   if(focusId==='messager-auth-tokens-input'&&nextInp){
    nextInp.focus({preventScroll:true});
    if(savedSelStart!==null&&nextInp.setSelectionRange){try{nextInp.setSelectionRange(savedSelStart,savedSelEnd??savedSelStart);}catch{}}
   }
   const authErr=modal.querySelector('#messager-auth-err');
   if(authErr&&!authErr.hidden&&authErr.textContent.trim())authErr.scrollIntoView({block:'nearest'});
  }
 }
 if(state.page==='messager'&&state.messager){
  const accSelect=main.querySelector('#messager-account');
  if(accSelect){
   const statusMap=new Map((state.status?.accounts||[]).map(a=>[a.name,a.status]));
   [...accSelect.options].forEach(opt=>{
    if(!opt.value)return;
    const st=statusMap.get(opt.value);
    const aInfo=messagerAccountAuthInfo(state.messager,opt.value);
    const authTag=aInfo.available?(aInfo.authorized?' · 已授权':aInfo.status==='not_logged_in'?' · 尚未登录':aInfo.status==='uid_unknown'?' · 待识别UID':' · 未授权'):'';
    opt.textContent=`${opt.value}${st?` (${st})`:''}${authTag}`;
   });
  }
 }
 syncMessagerPrecheck();
}
function renderMessagerProbeOnly(){
 const box=main.querySelector('#messager-probe-result');
 if(box)box.innerHTML=messagerTargetProbeHtml(state.messagerProbe);
}
function findAdjustContext(slotKey){
 const live=state.status?.messager;
 const runs=extractMessagerRuns(state.messager,live);
 const runtime=runs.find(r=>messagerAdjustSlotKey(r)===slotKey)||null;
 if(!runtime)return null;
 const base=buildMessagerAdjustDraft(runtime);
 const cur=state.messagerAdjustDrafts[slotKey];
 const draft=(cur&&cur.run_id===base.run_id)?cur:base;
 state.messagerAdjustDrafts[slotKey]=draft;
 return {runtime,draft};
}
function syncMessagerAdjustBoxDom(box,draft,runtime){
 if(!box||!draft||!runtime)return;
 const maxTotal=Number(state.messager?.guardrails?.max_total_count)||MESSAGER_MAX_TOTAL;
 const check=validateMessagerAdjustDraft(draft,runtime,maxTotal);
 const sent=Math.max(0,Number(runtime.sent_count||0));
 const tag=box.querySelector('.messager-adjust-total-tag');
 if(tag)tag.textContent=`调整后共 ${check.nextTotal} 条（已发 ${sent} + 剩余 ${check.rem}）`;
 const errBox=box.querySelector('.messager-adjust-error');
 if(errBox){
  errBox.textContent=check.error||'';
  errBox.hidden=check.ok;
 }
 const delSecInput=box.querySelector('[data-adjust-field="delete_after_seconds"]');
 if(delSecInput)delSecInput.disabled=!draft.delete_after_enabled;
 const mpmInput=box.querySelector('[data-adjust-field="max_per_minute"]');
 if(mpmInput)mpmInput.disabled=!draft.max_per_minute_enabled;
 box.querySelectorAll('[data-action="apply-messager-adjust"],[data-action="apply-resume-messager-adjust"]').forEach(btn=>{
  btn.disabled=!check.ok;
 });
}
function renderMessagerRuntimeCard(){
 const card=main.querySelector('#messager-runtime-card');
 if(!card||!state.messager)return;
 if(isPointerDown||hasSelectionIn(card)){pendingMessagerRuntimeRender=true;return;}
 pendingMessagerRuntimeRender=false;
 const live=state.status?.messager;
 const runs=extractMessagerRuns(state.messager,live);
 const validAdjustKeys=new Set(runs.filter(r=>r?.status==='paused'&&!r?.cleanup_mode).map(r=>messagerAdjustSlotKey(r)));
 for(const k of Object.keys(state.messagerAdjustDrafts)){
  if(!validAdjustKeys.has(k))delete state.messagerAdjustDrafts[k];
 }
 const has=runs.length>0;
 card.hidden=!has;
 if(!has){card.innerHTML='';return;}
 const ae=document.activeElement;
 const aeSlot=ae&&card.contains(ae)&&ae.closest('.messager-adjust-box')&&ae.matches('input,select,textarea')
  ?ae.closest('.messager-adjust-box')
  :null;
 const protectedAccounts=new Set();
 runs.forEach(r=>{
  const acc=String(r?.account||'');
  const sk=messagerAdjustSlotKey(r);
  const isPausedSlot=r?.status==='paused'&&!r?.cleanup_mode;
  const slotEditing=Boolean(isPausedSlot&&aeSlot&&((runs.length===1)||(aeSlot.closest('.messager-runtime-slot')?.dataset.runAccount===acc)));
  if(slotEditing||(isPausedSlot&&state.messagerAdjustDrafts[sk]?.dirty))protectedAccounts.add(acc);
 });
 const zone=state.status?.automation?.settings?.timezone||'Asia/Hong_Kong';
 const nowMs=state.status?.server_time?state.status.server_time*1000+Math.max(0,Date.now()-(state.statusReceivedAt||Date.now())):Date.now();
 const corpusFiles=Array.isArray(state.messager.corpus_files)?state.messager.corpus_files:[];
 const visibleOk=state.status?.browser?.visible_available!==false;
 const maxTotal=Number(state.messager?.guardrails?.max_total_count)||MESSAGER_MAX_TOTAL;
 const html=messagerRuntimeCardHtml(runs,zone,nowMs/1000,{adjustDrafts:state.messagerAdjustDrafts,corpusFiles,visibleOk,maxTotal});
 if(!html){card.hidden=true;card.innerHTML='';return;}
 const syncProtectedSlotMeta=(curBox,freshBox)=>{
  if(!curBox||!freshBox)return;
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
 };
 if(protectedAccounts.size>0&&runs.length===1){
  const hasSingleSlotDom=Boolean(!card.querySelector('.messager-multi-head')&&card.querySelector('.messager-adjust-box'));
  if(hasSingleSlotDom){
   const tpl=document.createElement('template');
   tpl.innerHTML=html;
   syncProtectedSlotMeta(card,tpl.content);
   return;
  }
 }
 if(protectedAccounts.size>0&&runs.length>1){
  const tpl=document.createElement('template');
  tpl.innerHTML=html;
  const freshHead=tpl.content.querySelector('.messager-multi-head');
  const curHead=card.querySelector('.messager-multi-head');
  if(freshHead&&curHead&&!curHead.isEqualNode(freshHead))curHead.replaceWith(freshHead);
  const freshSlots=[...tpl.content.querySelectorAll('.messager-runtime-slot')];
  const curSlots=[...card.querySelectorAll('.messager-runtime-slot')];
  if(freshSlots.length===curSlots.length&&freshSlots.every((fs,i)=>fs.dataset.runAccount===curSlots[i].dataset.runAccount)){
   runs.forEach((r,idx)=>{
    const acc=String(r?.account||'');
    const curSlot=curSlots[idx];
    const freshSlot=freshSlots[idx];
    if(protectedAccounts.has(acc)){
     syncProtectedSlotMeta(curSlot,freshSlot);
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
  // 槽位增减导致列表结构变更：保留仍处于编辑/脏草稿的槽位 DOM、焦点光标及各槽位日志展开态
  const grid=card.querySelector('.messager-slots-grid');
  if(grid&&freshSlots.length){
   const curByAcc=new Map(curSlots.map(el=>[el.dataset.runAccount||'',el]));
   const openAccsNow=new Set(curSlots.filter(s=>s.querySelector('.messager-logs')?.open).map(s=>s.dataset.runAccount||''));
   const scrollAccsNow=new Map(curSlots.map(s=>[s.dataset.runAccount||'',s.querySelector('.messager-log-list')?.scrollTop||0]));
   const aeField=ae&&card.contains(ae)?{slot:ae.dataset?.adjustSlot||'',field:ae.dataset?.adjustField||'',s:ae.selectionStart,e:ae.selectionEnd}:null;
   const nextChildren=freshSlots.map(fs=>{
    const acc=fs.dataset.runAccount||'';
    const existing=curByAcc.get(acc);
    if(existing&&protectedAccounts.has(acc)){
     syncProtectedSlotMeta(existing,fs);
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
    const targetInp=card.querySelector(`[data-adjust-slot="${CSS.escape(aeField.slot)}"][data-adjust-field="${CSS.escape(aeField.field)}"]`);
    if(targetInp&&document.activeElement!==targetInp){
     targetInp.focus({preventScroll:true});
     if(typeof aeField.s==='number'&&targetInp.setSelectionRange){try{targetInp.setSelectionRange(aeField.s,typeof aeField.e==='number'?aeField.e:aeField.s);}catch{}}
    }
   }
   return;
  }
 }
 const aeBeforeFull=ae&&card.contains(ae)&&ae.dataset?.adjustField?{slot:ae.dataset?.adjustSlot||'',field:ae.dataset?.adjustField||'',s:ae.selectionStart,e:ae.selectionEnd}:null;
 const openAccs=new Set([...card.querySelectorAll('.messager-runtime-slot')].filter(s=>s.querySelector('.messager-logs')?.open).map(s=>s.dataset.runAccount||''));
 const logScrollByAcc=new Map([...card.querySelectorAll('.messager-runtime-slot')].map(s=>[s.dataset.runAccount||'',s.querySelector('.messager-log-list')?.scrollTop||0]));
 const singleLogScroll=card.querySelector('.messager-log-list')?.scrollTop||0;
 const singleOpen=Boolean(!card.querySelector('.messager-runtime-slot')&&card.querySelector('.messager-logs')?.open);
 card.innerHTML=html;
 if(runs.length===1){
  const d=card.querySelector('.messager-logs');if(d&&singleOpen)d.open=true;
  const lst=card.querySelector('.messager-log-list');if(lst&&singleLogScroll)lst.scrollTop=singleLogScroll;
 }else{
  card.querySelectorAll('.messager-runtime-slot').forEach(s=>{
   const acc=s.dataset.runAccount||'';
   if(openAccs.has(acc)){const d=s.querySelector('.messager-logs');if(d)d.open=true;}
   const lst=s.querySelector('.messager-log-list');const st=logScrollByAcc.get(acc)||0;if(lst&&st)lst.scrollTop=st;
  });
 }
 if(aeBeforeFull?.field){
  const targetInp=card.querySelector(`[data-adjust-slot="${CSS.escape(aeBeforeFull.slot)}"][data-adjust-field="${CSS.escape(aeBeforeFull.field)}"]`);
  if(targetInp){
   targetInp.focus({preventScroll:true});
   if(typeof aeBeforeFull.s==='number'&&targetInp.setSelectionRange){try{targetInp.setSelectionRange(aeBeforeFull.s,typeof aeBeforeFull.e==='number'?aeBeforeFull.e:aeBeforeFull.s);}catch{}}
  }
 }
}
function syncMessagerPrecheck(){
 if(state.page!=='messager'||!state.messagerDraft)return;
 const visibleOk=state.status?.browser?.visible_available!==false;
 const cfg=state.cfg||state.draft;
 const liveNowMs=messagerClockContext().nowMs;
 const box=main.querySelector('#messager-precheck');
 if(box){
  const nextPreHtml=messagerPrecheckHtml(state.messagerDraft,visibleOk,state.messager,cfg,state.status,liveNowMs);
  if(box.dataset.lastHtml!==nextPreHtml){
   if(isPointerDown||hasSelectionIn(box)||box.contains(document.activeElement)){
    pendingMessagerPrecheckRender=true;
   }else{
    pendingMessagerPrecheckRender=false;
    box.dataset.lastHtml=nextPreHtml;
    box.innerHTML=nextPreHtml;
   }
  }
 }
 const risk=evaluateMessagerRisk(state.messagerDraft,state.messager,cfg,state.status,liveNowMs);
 const countEl=main.querySelector('#messager-corpus-count'),uniqEl=main.querySelector('#messager-corpus-unique');
 if(countEl)countEl.textContent=String(risk.messageCount);
 if(uniqEl)uniqEl.textContent=String(risk.uniqueCount);
 const winSummaryEl=main.querySelector('#messager-windows-summary');
 if(winSummaryEl)winSummaryEl.textContent=messagerWindowsSummaryText(state.messagerDraft);
 const msgActive=isDraftAccountActive();
 const busy=isMessagerBlockedByJob(state.messagerDraft.account||'');
 const startBtn=main.querySelector('[data-action="start-messager"]');
 if(startBtn)startBtn.disabled=busy||msgActive||!risk.ok||state.messagerTopicsLoading;
 const saveBtn=main.querySelector('[data-action="save-messager-preset"]');
 if(saveBtn)saveBtn.disabled=busy||msgActive||risk.hasViolations;
 const saveNewBtn=main.querySelector('[data-action="messager-save-new-preset"]');
 if(saveNewBtn)saveNewBtn.disabled=busy||msgActive||risk.hasViolations;
 const probeBtn=main.querySelector('[data-action="messager-probe-target"]');
 if(probeBtn)probeBtn.disabled=msgActive||Boolean(state.status?.busy||state.status?.scanning)||Boolean(state.messagerProbe?.loading)||!state.messagerDraft.account||!String(state.messagerDraft.chat||'').trim();
 const restDisabled=msgActive||!risk.needRest;
 const rMin=main.querySelector('#messager-rest-min'),rMax=main.querySelector('#messager-rest-max');
 if(rMin)rMin.disabled=restDisabled;
 if(rMax)rMax.disabled=restDisabled;
 const rMinHint=main.querySelector('[data-messager-rest-hint="min"]'),rMaxHint=main.querySelector('[data-messager-rest-hint="max"]');
 if(rMinHint)rMinHint.textContent=risk.needRest?`约 ${formatDuration(state.messagerDraft.rest_min_seconds)}`:'每批条数 ≥ 总条数时单批即可发完';
 if(rMaxHint)rMaxHint.textContent=risk.needRest?`约 ${formatDuration(state.messagerDraft.rest_max_seconds)}`:'多批次时在最短与最长之间随机休息';
 main.querySelectorAll('[data-action="messager-rest-preset"]').forEach(btn=>btn.disabled=restDisabled);
 const mpmDisabled=msgActive||!state.messagerDraft.max_per_minute_enabled;
 const mpmInput=main.querySelector('#messager-max-per-minute');
 if(mpmInput)mpmInput.disabled=mpmDisabled;
 main.querySelectorAll('[data-action="messager-mpm-preset"]').forEach(btn=>btn.disabled=mpmDisabled);
 const dirtyTag=main.querySelector('#messager-dirty-tag');
 if(dirtyTag)dirtyTag.hidden=!isMessagerDraftDirty(state.messagerDraft,state.messager?.tasks||[]);
 syncDraftIndicator();
 const syncBtn=main.querySelector('[data-action="messager-sync-total"]');
 if(syncBtn)syncBtn.disabled=msgActive||risk.windowSum<1||risk.windowSum>risk.maxTotal;
 const addWinBtn=main.querySelector('[data-action="messager-add-window"]');
 if(addWinBtn)addWinBtn.disabled=msgActive||(state.messagerDraft.windows||[]).length>=MESSAGER_MAX_WINDOWS;
}
function renderMessagerTopicsOnly(){
 const wrap=main.querySelector('#messager-topics-wrap');
 if(wrap&&state.messagerDraft){
  wrap.innerHTML=messagerTopicsFieldHtml(state.messagerDraft,{loading:state.messagerTopicsLoading,error:state.messagerTopicsError,data:state.messagerTopics});
 }
 syncMessagerPrecheck();
}
function renderMessagerReservationsBar(){
 const bar=main.querySelector('#messager-reservations-bar');
 if(!bar||!state.messager)return;
 if(isPointerDown||hasSelectionIn(bar)){pendingMessagerResRender=true;return;}
 const live=state.status?.messager;
 const runs=extractMessagerRuns(state.messager,live);
 const cleanupBusy=Boolean(live?.cleanup_mode||runs.some(r=>r.cleanup_mode&&isMessagerSlotActive(r)));
 const busy=Boolean(state.status?.busy&&!state.status?.scanning);
 const list=Array.isArray(live?.upcoming_reservations)?live.upcoming_reservations:(Array.isArray(state.messager.upcoming_reservations)?state.messager.upcoming_reservations:[]);
 const {zone,nowMs}=messagerClockContext();
 const actAccs=activeMessagerAccountsSet();
 const activeItems=list.filter(r=>r&&!r.expired);
 const structSig=JSON.stringify({
  busy,cleanupBusy,zone,
  accs:[...actAccs].sort(),
  items:activeItems.map(r=>[r.task_id||'',r.window_id||'',r.kind||'',r.task_name||'',r.target_name||'',r.chat||'',r.account||'',r.schedule_mode||'',r.weekday_label||'',r.start_time||'',r.end_time||'',r.stop_time||'',r.anchor_date||'',Number(r.count||0),r.active_now?1:0,r.estimated_finish_at||'']),
 });
 bar.hidden=!activeItems.length;
 if(!activeItems.length){
  bar.dataset.lastSig='';
  bar.innerHTML='';
  pendingMessagerResRender=false;
  return;
 }
 if(bar.dataset.lastSig!==structSig||!bar.childElementCount){
  if(bar.contains(document.activeElement)){pendingMessagerResRender=true;return;}
  pendingMessagerResRender=false;
  bar.dataset.lastSig=structSig;
  bar.innerHTML=messagerReservationsBarHtml(activeItems,busy,{zone,nowMs,activeAccounts:actAccs,cleanupBusy});
 }else{
  pendingMessagerResRender=false;
  patchReservationCountdowns(bar,nowMs);
 }
}
function syncMessagerRuntime(){
 if(state.page!=='messager'||!state.messager)return;
 const live=state.status?.messager;
 const draftActive=isDraftAccountActive();
 const curSig=messagerRunsSig(live,state.messager);
 const activeEl=document.activeElement;
 const editingForm=Boolean(composing||isPointerDown||hasSelectionIn(main)||(activeEl&&main.contains(activeEl)&&activeEl.matches('input,textarea,select')));
 if(draftActive!==state.messagerPrevActive){
  state.messagerPrevActive=draftActive;
  state.messagerPrevSig=curSig;
  loadMessager(false).then(()=>{
   if(state.page!=='messager')return;
   const aeNow=document.activeElement;
   const stillEditing=Boolean(state.openPicker||composing||isPointerDown||hasSelectionIn(main)||(aeNow&&main.contains(aeNow)&&aeNow.matches('input,textarea,select')));
   if(!stillEditing){pendingMessagerRender=false;render();if(modal.open&&state.messagerAuthOpen)renderMessagerAuthBarOnly();return;}
   pendingMessagerRender=true;
   renderMessagerAuthBarOnly();renderMessagerRuntimeCard();renderMessagerReservationsBar();syncMessagerPrecheck();
  }).catch(()=>{});
  return;
 }
 const parseRunLen=sig=>{try{const p=JSON.parse(sig||'{}');return Array.isArray(p)?p.length:Number(p?.n||0);}catch{return 0;}};
 if(live&&curSig!==state.messagerPrevSig&&!messagerFetching){
  const prevLen=parseRunLen(state.messagerPrevSig);
  const nextLen=parseRunLen(curSig);
  state.messagerPrevSig=curSig;
  messagerFetching=true;
  loadMessager(false).then(()=>{
   if(state.page!=='messager')return;
   const aeNow=document.activeElement;
   const stillEditing=Boolean(state.openPicker||composing||isPointerDown||hasSelectionIn(main)||(aeNow&&main.contains(aeNow)&&aeNow.matches('input,textarea,select')));
   if(prevLen!==nextLen){
    if(!stillEditing){pendingMessagerRender=false;render();if(modal.open&&state.messagerAuthOpen)renderMessagerAuthBarOnly();return;}
    pendingMessagerRender=true;
   }
   renderMessagerAuthBarOnly();
   renderMessagerRuntimeCard();
   renderMessagerReservationsBar();
  }).catch(()=>{}).finally(()=>{messagerFetching=false;});
 }else{
  const card=main.querySelector('#messager-runtime-card');
  const runs=extractMessagerRuns(state.messager,live);
  if(runs.length>0&&card&&!card.hidden&&card.childElementCount>0){
   if(!isPointerDown&&!hasSelectionIn(card)){
    const {zone,nowMs}=messagerClockContext();
    patchMessagerCountdowns(card,runs,zone,nowMs);
   }
  }else{
   renderMessagerRuntimeCard();
  }
  renderMessagerReservationsBar();
 }
 syncMessagerPrecheck();
}
async function loadMessagerTopics(refresh=false){
 const draft=state.messagerDraft;if(!draft)return;
 const chat=String(draft.chat||'').trim().replace(/^#/,'');
 if(!/^-?[1-9]\d*$/.test(chat))throw new Error('请填写数字群聊 ID 或从列表选择后再识别话题');
 if(!draft.account)throw new Error('请先选择发送账号');
 const draftAcc=draft.account;
 const reqId=Symbol();state.messagerTopicReq=reqId;state.messagerTopicsLoading=true;state.messagerTopicsError='';state.messagerTopics=null;
 renderMessagerTopicsOnly();
 try{
  const result=/^\d+$/.test(chat)?{is_forum:false,topics:[]}:await api('/api/topics?'+new URLSearchParams({account:draftAcc,chat,title:draft.title||'',folder:draft.folder||'',refresh:refresh?'1':'0'}),undefined,{timeoutMs:310000});
  if(state.messagerTopicReq!==reqId||state.messagerDraft?.account!==draftAcc||String(state.messagerDraft?.chat||'').trim().replace(/^#/,'')!==chat)return;
  state.messagerTopics=result;draft.is_forum=result.is_forum;
  if(!result.is_forum){draft.topic='';draft.topic_id='';}
  else{
   const matches=result.topics.filter(t=>t.title===draft.topic&&(!draft.topic_id||t.id===draft.topic_id));
   if(matches.length===1)draft.topic_id=matches[0].id;
   else{draft.topic='';draft.topic_id='';}
  }
  if(refresh)notify(result.is_forum?`已刷新 ${result.topics.length} 个话题`:'已确认此会话没有话题');
 }catch(error){if(state.messagerTopicReq===reqId)state.messagerTopicsError='识别未完成：'+error.message;}
 finally{if(state.messagerTopicReq===reqId){state.messagerTopicsLoading=false;renderMessagerTopicsOnly();}}
}

function syncScheduleConflictDom(){
 const box=main.querySelector('#schedule-conflict-box');
 if(box&&state.automationDraft?.schedule)box.innerHTML=scheduleConflictHtml(state.automationDraft.schedule,state.automation?.messager_windows);
}
function syncAutomationRuntime(){
 const runtime=state.status?.automation,delivery=state.status?.notification;
 const next=main.querySelector('.automation-next'),last=main.querySelector('.automation-last'),notification=main.querySelector('.notification-summary'),detail=main.querySelector('.notification-detail'),service=main.querySelector('.automation-service');
 if(next&&runtime)next.textContent=runtime.settings?.enabled?formatTime(runtime.next_run,runtime.settings.timezone)||'等待执行':'定时签到未启用';
 if(last&&runtime?.last_run?.status)last.textContent='上次：'+({queued:'已排队',running:'执行中',completed:'已结束',failed:'任务异常',cancelled:'已取消',interrupted:'进程中断，请核对已发送内容'}[runtime.last_run.status]||runtime.last_run.status)+' · '+formatTime(runtime.last_run.started,runtime.settings.timezone);
 if(service&&runtime)service.textContent=runtime.error||runtime.service_error||(runtime.active?'控制台服务正在管理计划':'定时服务未就绪，请检查服务进程');
 if(notification&&delivery?.time)notification.textContent=(delivery.ok?'Server酱已接受':'推送未完成')+' · '+formatTime(delivery.time,runtime?.settings?.timezone);
 if(detail&&delivery?.time)detail.textContent=delivery.error||delivery.message||'';
 main.querySelectorAll('[data-action="save-automation"]').forEach(el=>el.disabled=!!state.status?.busy);
 const liveBox=main.querySelector('#update-live-box');
 if(liveBox){
  const upd=state.updateStatus||state.status?.update_status||state.automation?.update_status||{};
  const sig=JSON.stringify([upd,state.checkingUpdate,state.applyingUpdate,state.reconnectingUntil>Date.now(),Boolean(state.status?.busy)]);
  const ae=document.activeElement;
  const editingLive=Boolean(ae&&liveBox.contains(ae)&&ae.matches('input,select,textarea,[contenteditable]'));
  if(sig!==state.updateLiveSig&&!editingLive&&!hasSelectionIn(liveBox)){
   const wasNotesOpen=Boolean(liveBox.querySelector('.release-notes-preview')?.open);
   state.updateLiveSig=sig;
   const savedZone=runtime?.settings?.timezone||state.automationDraft?.schedule?.timezone||'Asia/Hong_Kong';
   liveBox.innerHTML=updateLiveCardHtml(state,savedZone);
   if(wasNotesOpen){const d=liveBox.querySelector('.release-notes-preview');if(d)d.open=true;}
   const badgeWrap=main.querySelector('#update-badge-wrap');
   if(badgeWrap){
    const curVer=upd.current_version||state.status?.version||'';
    const updAvail=Boolean(upd.update_available&&upd.latest_version);
    badgeWrap.innerHTML=upd.restart_required
     ?`<span class="tag tag-selected">新版 v${esc(upd.applied_version||upd.latest_version)} 已就绪 · 待重启</span>`
     :updAvail
      ?`<span class="tag tag-checkin">发现新版本 v${esc(upd.latest_version)}</span>`
      :`<span class="tag">${curVer?`当前 v${esc(curVer)}`:'已是最新版本'}</span>`;
   }
  }
 }
}
function applyAutomationPayload(data){
 state.automation=data;
 state.automationDraft={schedule:copy(data.settings),notifications:{enabled:false,only_on_issues:false,...data.notifications}};
 state.automationScope=data.settings.accounts.length?'selected':'all';
 state.automationHasExtApi=Boolean(data.schedule_extra||data.auto_update||data.update_status||data.low_resource_mode!==undefined);
 state.automationExtra={
  auto_retry_failed:data.schedule_extra?.auto_retry_failed!==false,
  auto_retry_delay_seconds:Number(data.schedule_extra?.auto_retry_delay_seconds||30),
  auto_recheck:data.schedule_extra?.auto_recheck!==false,
  auto_recheck_delay_seconds:Number(data.schedule_extra?.auto_recheck_delay_seconds||45),
  auto_resume_messager:data.schedule_extra?.auto_resume_messager!==false,
 };
 state.lowResourceMode=data.low_resource_mode!==false;
 state.autoUpdate={
  enabled:Boolean(data.auto_update?.enabled),
  check_interval_hours:Number(data.auto_update?.check_interval_hours||24),
  apply_automatically:Boolean(data.auto_update?.apply_automatically),
  ...(data.auto_update?.repo!==undefined?{repo:String(data.auto_update.repo||'')}:{}),
  ...(data.auto_update?.proxy!==undefined?{proxy:String(data.auto_update.proxy||'')}:{}),
 };
 state.messagerMaxConcurrency=Number(data.messager_max_concurrency||3);
 state.automationExtBaseline=JSON.stringify({
  extra:state.automationExtra,
  lowRes:state.lowResourceMode,
  au:state.autoUpdate,
  conc:state.messagerMaxConcurrency,
  notiMsg:data.notifications?.messager_alerts!==false,
 });
 state.automationExtDirty=false;
 if(data.update_status)state.updateStatus=data.update_status;
 state.automationDirty=false;state.automationKey='';state.automationClearKey=false;state.prevNotifyEnabled=false;
}
async function loadAutomation(force=false){
 if(state.automationDraft&&!force)return;
 const seq=++reqSeq.automation,ep=authEpoch;
 try{
  const data=await api('/api/automation');
  if(seq!==reqSeq.automation||ep!==authEpoch)return;
  state.automationError='';
  applyAutomationPayload(data);
 }catch(err){
  if(seq!==reqSeq.automation||ep!==authEpoch)return;
  if(!state.automationDraft&&err?.status!==401){
   state.automationError=err?.message||'读取定时与通知设置失败';
   if(state.page==='automation')render();
  }
  throw err;
 }
}
function syncAutomationDirty(){
 if(!state.automation||!state.automationDraft)return;
 const normSch=s=>({...s,accounts:copy(s?.accounts||[]).sort()});
 const initial={schedule:normSch(state.automation.settings),notifications:{enabled:false,only_on_issues:false,...state.automation.notifications}};
 const current={schedule:normSch(state.automationDraft.schedule),notifications:state.automationDraft.notifications};
 const extNow=JSON.stringify({
  extra:state.automationExtra,
  lowRes:Boolean(state.lowResourceMode),
  au:state.autoUpdate,
  conc:Number(state.messagerMaxConcurrency||3),
  notiMsg:state.automationDraft.messagerAlerts!==undefined?Boolean(state.automationDraft.messagerAlerts):(state.automation.notifications?.messager_alerts!==false),
 });
 const extDirty=Boolean(state.automationExtBaseline&&extNow!==state.automationExtBaseline);
 state.automationExtDirty=extDirty;
 const dirty=JSON.stringify(current)!==JSON.stringify(initial)||extDirty||Boolean(state.automationKey||state.automationClearKey);
 state.automationDirty=dirty;
 syncDraftIndicator();
 main.querySelectorAll('.page-heading .save-state').forEach(el=>el.textContent=dirty?'有未保存修改':'设置已保存');
 const autoBar=main.querySelector('#automation-save-bar');
 if(autoBar){
  autoBar.hidden=!dirty;
  autoBar.classList.toggle('is-dirty',dirty);
 }
 const testBtn=main.querySelector('[data-action="test-notification"]');
 if(testBtn)testBtn.disabled=dirty||!state.automation.key?.configured||state.automationClearKey||state.testingNotification;
 const reload=main.querySelector('.page-heading [data-action="reload-automation"]');
 if(reload)reload.textContent=dirty?'放弃修改':'重新载入';
}
function markAutomationDirty(){syncAutomationDirty();}
async function saveAutomation(){
 state.automationDraft.schedule.time=normalizeHmTime(state.automationDraft.schedule.time);
 if(!/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(String(state.automationDraft.schedule.time||'')))throw new Error('定时签到时间必须为 HH:MM（00:00–23:59）');
 if(!String(state.automationDraft.schedule.timezone||'').trim())throw new Error('请填写有效的运行时区');
 if(state.automationScope==='selected'&&!state.automationDraft.schedule.accounts.length)throw new Error('请至少勾选一个定时账号，或明确选择全部账号');
 if(state.automationDraft.schedule.enabled){
  const conflict=findCheckinScheduleConflict(state.automationDraft.schedule.time,state.automation?.messager_windows,30);
  if(conflict)throw new Error(`定时签到时间（${state.automationDraft.schedule.time}）与已启用的群聊发言时间段「${conflict.name||conflict.start_time}」（${conflict.start_time}–${conflict.end_time}）间隔不足 30 分钟，请先调整`);
 }
 const payload={...state.automationDraft,revision:state.automation.revision,...(state.automationKey?{sendkey:state.automationKey}:state.automationClearKey?{clear_sendkey:true}:{})};
 if(state.automationHasExtApi||state.automationExtDirty){
  payload.schedule_extra=copy(state.automationExtra||{});
  payload.low_resource_mode=Boolean(state.lowResourceMode);
  payload.auto_update=copy(state.autoUpdate||{});
  payload.messager_max_concurrency=Math.max(1,Math.min(10,Number(state.messagerMaxConcurrency||3)));
  if(state.automationDraft.messagerAlerts!==undefined){
   payload.notifications={...payload.notifications,messager_alerts:Boolean(state.automationDraft.messagerAlerts)};
   delete payload.messagerAlerts;
  }
 }
 const hadExtChanges=Boolean(state.automationHasExtApi||state.automationExtDirty);
 let autoLowResChanged=false;
 try{
  const prevExtBase=state.automationExtBaseline?JSON.parse(state.automationExtBaseline):null;
  autoLowResChanged=Boolean(prevExtBase&&prevExtBase.lowRes!==Boolean(state.lowResourceMode));
 }catch{}
 let savedAuto=null;
 try{
  savedAuto=await api('/api/automation',payload);
 }catch(err){
  if(err?.code==='revision_conflict'||(err?.status===409&&/其他窗口|其他页面|配置已被.*修改|revision/i.test(String(err?.message||'')))){
   throw new Error('定时与通知配置已被其他窗口或移动端更新，请先点击「放弃修改 / 重新载入」获取最新配置后再保存');
  }
  throw err;
 }
 if(savedAuto&&savedAuto.settings)applyAutomationPayload(savedAuto);
 else await loadAutomation(true);
 if(hadExtChanges){
  state.effectiveLowResourceMode=Boolean(state.lowResourceMode);
 }
 if(state.dirty){
  state.draft.schedule=copy(state.automationDraft.schedule);
  state.draft.notifications=copy(state.automationDraft.notifications);
  if(hadExtChanges){
   if(autoLowResChanged||(state.draft.low_resource_mode===state.cfg?.low_resource_mode)){
    state.draft.low_resource_mode=Boolean(state.lowResourceMode);
   }
   state.draft.auto_update={...(state.draft.auto_update||{}),...copy(state.autoUpdate||{})};
   state.draft.messager_max_concurrency=Math.max(1,Math.min(10,Math.round(Number(state.messagerMaxConcurrency||3))));
   if(state.automationExtra&&typeof state.automationExtra==='object')state.draft.schedule={...state.draft.schedule,...copy(state.automationExtra)};
  }
  if(state.cfg){
   state.cfg.schedule=copy(state.draft.schedule);
   state.cfg.notifications=copy(state.draft.notifications);
   if(hadExtChanges){
    state.cfg.low_resource_mode=Boolean(state.lowResourceMode);
    state.cfg.auto_update={...(state.cfg.auto_update||{}),...copy(state.autoUpdate||{})};
    state.cfg.messager_max_concurrency=state.draft.messager_max_concurrency;
   }
  }
  state.revision=state.automation.revision;
  syncConfigDirty();
 }
 else await loadConfig(true);
 await refreshStatus();render();notify('定时与通知设置已保存');
}

async function saveConfig(){
 if(!state.draft)return;
 const renames={};
 for(const a of state.draft.accounts){
  a.name=String(a.name||'').trim();
  if(!safeAccountKey(a.name))throw new Error('账号名不能为空、点目录、系统保留名，或以下划线开头');
  const old=state.origins.get(a);if(old&&old!==a.name)renames[old]=a.name;
 }
 let saved;
 try{
  saved=await api('/api/config',{cfg:state.draft,revision:state.revision,renames});
 }catch(err){
  if(err?.code==='revision_conflict'||(err?.status===409&&/其他窗口|其他页面|配置已被.*修改|revision/i.test(String(err?.message||'')))){
   throw new Error('配置已被其他窗口或移动端更新，请先点击「重新载入」核对最新配置后再保存');
  }
  throw err;
 }
 let prevAutoBase=null;
 let autoLowResUnchanged=false;
 if(state.automation&&state.automationDirty){
  try{prevAutoBase=state.automationExtBaseline?JSON.parse(state.automationExtBaseline):null;}catch{prevAutoBase=null;}
  autoLowResUnchanged=Boolean(!prevAutoBase||prevAutoBase.lowRes===Boolean(state.lowResourceMode));
  state.automation.revision=saved.revision;
  const validNames=new Set((state.draft.accounts||[]).map(a=>a.name));
  if(state.automation.settings?.accounts?.length){
   state.automation.settings.accounts=[...new Set(state.automation.settings.accounts.map(n=>renames[n]||n).filter(n=>validNames.has(n)))];
  }
  if(state.automationDraft?.schedule?.accounts?.length){
   state.automationDraft.schedule.accounts=[...new Set(state.automationDraft.schedule.accounts.map(n=>renames[n]||n).filter(n=>validNames.has(n)))];
  }
  syncAutomationDirty();
 }else if(state.automation){state.automation=null;state.automationDraft=null;}
 if(state.accountFilter&&renames[state.accountFilter])state.accountFilter=renames[state.accountFilter];
 if(state.messagerDraft?.account&&renames[state.messagerDraft.account])state.messagerDraft.account=renames[state.messagerDraft.account];
 await loadConfig(true);
 if(state.automation&&state.automationDirty&&autoLowResUnchanged){
  const cfgLowRes=state.cfg?.low_resource_mode!==undefined?Boolean(state.cfg.low_resource_mode):Boolean(state.effectiveLowResourceMode);
  state.lowResourceMode=cfgLowRes;
  state.automation.low_resource_mode=cfgLowRes;
  if(prevAutoBase){prevAutoBase.lowRes=cfgLowRes;state.automationExtBaseline=JSON.stringify(prevAutoBase);}
 }
 await refreshStatus();
 if(state.messager||state.messagerDraft)await loadMessager(false);
 render();notify('配置已保存');
 for(const warning of saved.warnings||[])notify(warning,'warn');
}

function readLogForm(){
 const form=main.querySelector('#log-filters');
 if(!form)return;
 const data=new FormData(form);
 state.logLevel=String(data.get('level')||'');
 state.logQuery=String(data.get('q')||'');
}
function readHistoryForm(){
 const form=main.querySelector('#history-filters');
 if(!form)return;
 const next=Object.fromEntries(new FormData(form));
 if(next.from&&next.to&&next.from>next.to){[next.from,next.to]=[next.to,next.from];notify('已自动调整起止日期顺序');}
 state.historyFilter=next;
}
function shiftDay(baseStr,deltaDays){
 const [y,m,d]=baseStr.split('-').map(Number);
 return new Date(Date.UTC(y,m-1,d+deltaDays)).toISOString().slice(0,10);
}
function scrollLogsBottom(){
 if(state.page!=='logs'||!state.logAutoFollow)return;
 const box=main.querySelector('.log-output');
 if(box)box.scrollTop=box.scrollHeight;
}
const historyQuery=()=>new URLSearchParams({...state.historyFilter,page:state.historyPage,limit:100});
async function loadHistory(){
 const seq=++reqSeq.history;
 try{
  const data=await api('/api/history?'+historyQuery());
  if(seq!==reqSeq.history)return;
  state.historyError='';
  state.history=data;
  if(Number.isInteger(Number(data?.page))&&Number(data.page)>=1)state.historyPage=Number(data.page);
  if(state.page==='history')render();
 }catch(err){
  if(seq!==reqSeq.history)return;
  if(!state.authBlockedMsg&&err?.status!==401){
   state.historyError=err?.message||'读取执行记录失败';
   if(state.page==='history'&&!state.history)render();
  }
  throw err;
 }
}
async function loadStats(){
 const seq=++reqSeq.stats;
 try{
  const data=await api('/api/stats?days='+state.statsDays);
  if(seq!==reqSeq.stats)return;
  state.statsError='';
  state.stats=data;
  if(state.page==='stats')render();
 }catch(err){
  if(seq!==reqSeq.stats)return;
  if(!state.authBlockedMsg&&err?.status!==401){
   state.statsError=err?.message||'读取统计数据失败';
   if(state.page==='stats'&&!state.stats)render();
  }
  throw err;
 }
}
async function loadLogs({fromPoll=false}={}){
 if(composing)return;
 if(!fromPoll)pendingLogsFullRender=true;
 const seq=++reqSeq.logs;
 let data;
 try{
  data=await api('/api/logs?'+new URLSearchParams({level:state.logLevel,q:state.logQuery}));
 }catch(err){
  if(seq!==reqSeq.logs)return;
  if(!fromPoll){
   pendingLogsFullRender=false;
   if(!state.authBlockedMsg&&err?.status!==401){
    state.logsError=err?.message||'读取运行日志失败';
    if(state.page==='logs'&&state.logs===null){
     const bodyHost=main.querySelector('#logs-body');
     if(bodyHost)bodyHost.innerHTML=logsBodyHtml(state);
    }
   }
  }
  throw err;
 }
 if(seq!==reqSeq.logs||composing)return;
 state.logsError='';
 const unchanged=data.text===state.logs;
 state.logs=data.text;
 if(state.page==='logs'){
  const bodyHost=main.querySelector('#logs-body');
  const box=main.querySelector('.log-output');
  const needFull=(pendingLogsFullRender&&(!fromPoll||!isEditingFormInMain()))||!fromPoll||!bodyHost;
  if(!needFull&&unchanged)return;
  if(isPointerDown||(box&&hasSelectionIn(box))){pendingLogsRender=true;return;}
  pendingLogsRender=false;
  const prevScroll=box?box.scrollTop:0;
  const nearBottom=!box||(box.scrollHeight-box.scrollTop-box.clientHeight<=40);
  if(!needFull){
   if(fromPoll&&pendingLogsFullRender&&isEditingFormInMain())pendingLogsFullRender=false;
   bodyHost.innerHTML=logsBodyHtml(state);
   if(state.logAutoFollow&&nearBottom)scrollLogsBottom();
   else{const nb=main.querySelector('.log-output');if(nb)nb.scrollTop=prevScroll;}
   return;
  }
  pendingLogsFullRender=false;
  render();
  if(state.logAutoFollow)scrollLogsBottom();
  else{const nb=main.querySelector('.log-output');if(nb)nb.scrollTop=prevScroll;}
 }
}
function closePickerDom(){
 state.openPicker=null;
 main.querySelectorAll('.picker-popover').forEach(p=>p.remove());
 main.querySelectorAll('.picker-wrap.is-open').forEach(w=>w.classList.remove('is-open'));
 main.querySelectorAll('.picker-trigger[aria-expanded="true"]').forEach(b=>b.setAttribute('aria-expanded','false'));
}
function scrollPickerSelected(){
 main.querySelectorAll('.time-col-list,.tz-list').forEach(box=>{
  const item=box.querySelector('[data-selected="true"]');
  if(item)box.scrollTop=Math.max(0,item.offsetTop-box.clientHeight/2+item.clientHeight/2);
 });
}
function openPickerDom(kind,focusSearch=false){
 closePickerDom();
 const wrap=main.querySelector(`.picker-wrap[data-picker="${kind}"]`);
 if(!wrap)return;
 let html='';
 if(kind==='time'||kind==='timezone'){
  if(!state.automationDraft)return;
  if(kind==='timezone'){state.tzQuery='';state.tzShowAll=false;}
  html=kind==='time'?timePopoverHtml(state.automationDraft.schedule.time):timezonePopoverHtml(state.automationDraft.schedule.timezone,state.tzQuery,state.tzShowAll);
 }else if(kind==='messager-start'||kind==='messager-end'||kind==='messager-stop'){
  if(!state.messagerDraft)return;
  const val=kind==='messager-start'?state.messagerDraft.start_time:kind==='messager-end'?state.messagerDraft.end_time:(state.messagerDraft.stop_time||'23:00');
  html=timePopoverHtml(val);
 }else if(parseMessagerWinPicker(kind)){
  if(!state.messagerDraft)return;
  const spec=parseMessagerWinPicker(kind);
  const win=(state.messagerDraft.windows||[])[spec.index];
  if(!win)return;
  html=timePopoverHtml(win[spec.field]||'20:00');
 }else return;
 state.openPicker=kind;
 wrap.classList.add('is-open');
 wrap.querySelector('.picker-trigger')?.setAttribute('aria-expanded','true');
 wrap.insertAdjacentHTML('beforeend',html);
 const pop=wrap.querySelector('.picker-popover');
 if(pop){
  const rect=pop.getBoundingClientRect(),wrapRect=wrap.getBoundingClientRect();
  if(rect.right>window.innerWidth-12){
   pop.classList.add('is-right-aligned');
   const alignedRect=pop.getBoundingClientRect();
   if(alignedRect.left<12){
    pop.classList.remove('is-right-aligned');
    const shift=Math.max(12,window.innerWidth-12-alignedRect.width)-wrapRect.left;
    pop.style.left=`${Math.round(shift)}px`;
    pop.style.right='auto';
   }
  }
  const topbarBottom=document.querySelector('.topbar')?.getBoundingClientRect().bottom||0;
  if(rect.bottom>window.innerHeight-12&&(wrapRect.top-topbarBottom)>rect.height+12)pop.classList.add('is-flipped');
 }
 scrollPickerSelected();
 if(kind==='timezone'&&focusSearch)wrap.querySelector('#tz-search')?.focus();
}
function togglePicker(kind){
 if(state.openPicker===kind)closePickerDom();
 else openPickerDom(kind,kind==='timezone');
}
function syncTimePickerDom(value,pickerKind=state.openPicker||'time'){
 const winSpec=parseMessagerWinPicker(pickerKind);
 const inputSel=winSpec?winSpec.inputSel:(pickerKind==='messager-start'?'#messager-start-time':pickerKind==='messager-end'?'#messager-end-time':pickerKind==='messager-stop'?'#messager-stop-time':'#schedule-time');
 const inputEl=main.querySelector(inputSel);
 if(inputEl)inputEl.value=value;
 const scope=main.querySelector(`.picker-wrap[data-picker="${pickerKind}"]`)||main;
 const preview=scope.querySelector('.time-popover .picker-preview');
 if(preview)preview.textContent=value;
 const {hour,minute}=parseTimeParts(value);
 scope.querySelectorAll('.time-preset').forEach(btn=>btn.classList.toggle('active',btn.dataset.time===value));
 scope.querySelectorAll('[data-time-col="hour"] .time-cell').forEach(btn=>{
  const on=btn.dataset.hour===hour;btn.classList.toggle('active',on);btn.setAttribute('tabindex',on?'0':'-1');if(on)btn.dataset.selected='true';else delete btn.dataset.selected;
 });
 scope.querySelectorAll('[data-time-col="minute"] .time-cell').forEach(btn=>{
  const on=btn.dataset.minute===minute;btn.classList.toggle('active',on);btn.setAttribute('tabindex',on?'0':'-1');if(on)btn.dataset.selected='true';else delete btn.dataset.selected;
 });
}
async function navigate(page){
 composing=false;
 if(!pages[page])page='overview';
 if(chooser.open)chooser.close();
 if(modal.open){
  if(state.qrLogin&&['starting','waiting_qr','awaiting_password'].includes(state.qrLogin.status))await closeQrLoginModal().catch(()=>{});
  else closeModal();
 }
 if(state.authBlockedMsg&&!state.status){
  await refreshStatus().catch(()=>{});
  if(state.authBlockedMsg&&!state.status)return;
 }
 const prevPage=state.page,prevHash=location.hash;
 const seq=++reqSeq.nav;
 state.openPicker=null;
 state.page=page;location.hash=page;
 try{
  if(page==='accounts')await loadConfig();
  if(page==='messager'){await loadConfig();await loadMessager();}
  if(page==='automation'){
   const hadAutoDraft=Boolean(state.automationDraft);
   await loadAutomation();
   if(hadAutoDraft){
    api('/api/automation').then(fresh=>{
     if(state.automation&&fresh?.messager_windows){
      state.automation.messager_windows=fresh.messager_windows;
      if(state.page==='automation')syncScheduleConflictDom();
     }
    }).catch(()=>{});
   }
  }
  if(seq!==reqSeq.nav||state.authBlockedMsg)return;
  render();
  if(page==='history'){await loadHistory().catch(err=>{if(!state.authBlockedMsg)notify(err.message,true);});return;}
  if(page==='stats'){await loadStats().catch(err=>{if(!state.authBlockedMsg)notify(err.message,true);});return;}
  if(page==='logs'){await loadLogs().catch(err=>{if(!state.authBlockedMsg)notify(err.message,true);});return;}
 }catch(err){
  if(seq===reqSeq.nav&&state.page===page){
   state.page=prevPage;
   if(prevHash)location.hash=prevHash;
   if(!state.authBlockedMsg)render();
  }
  throw err;
 }
}

window.addEventListener('hashchange',()=>{
 const raw=location.hash.slice(1).split(/[?&]/)[0];
 const page=raw?(pages[raw]?raw:'overview'):'overview';
 if(consumeHashToken()){
  const tokDlg=document.querySelector('#token-dialog');
  if(tokDlg?.open)tokDlg.close();
  state.authBlockedMsg='';
  Promise.allSettled([
   loadConfig(true),
   refreshStatus(),
   page==='messager'?loadMessager(true):Promise.resolve(),
   page==='automation'?loadAutomation(true):Promise.resolve(),
   page==='history'?loadHistory():Promise.resolve(),
   page==='stats'?loadStats():Promise.resolve(),
   page==='logs'?loadLogs():Promise.resolve(),
  ]).then(()=>{
   if(page!==state.page)state.page=page;
   render();
  });
  return;
 }
 if(page!==state.page)navigate(page).catch(error=>notify(error.message,true));
});

function showModal(html,label='操作窗口',{keepEditor=false,keepAuth=false,keepQr=false}={}){
 if(!keepEditor)state.editor=null;
 if(!keepAuth){state.messagerAuthOpen=false;state._lastAuthModalHtml='';}
 if(!keepQr){stopQrPoll();if(state.qrLogin&&!['starting','waiting_qr','awaiting_password'].includes(state.qrLogin.status))state.qrLogin=null;}
 modal.setAttribute('aria-label',label);
 modal.innerHTML=html;
 if(!modal.open)modal.showModal();
 promoteNotificationsPopover();
}
function closeModal(){const cancelEditorTopicScan=Boolean(state.editor?.remoteTopicInFlightCount>0);pendingEditorRedraw=false;stopQrPoll();if(state.qrLogin&&!['starting','waiting_qr','awaiting_password'].includes(state.qrLogin.status))state.qrLogin=null;state.editor=null;state.pendingPlan=null;state.pendingDelete=null;state.pendingCopy=null;state.pendingMessagerSwitch=null;state.pendingStartPresetId=null;state.pendingStartFromDirty=false;state.pendingStartIsPreset=false;state.pendingStartTodaySent=0;state.messagerAuthOpen=false;state.messagerAuthErr='';state._lastAuthModalHtml='';modal.close();if(cancelEditorTopicScan)api('/api/cancel',{}).catch(()=>{});}
function stopQrPoll(){if(qrPollTimer){clearTimeout(qrPollTimer);qrPollTimer=null;}}
function qrLoginModalHtml(qr){
 const acc=esc(qr?.account||'');
 const visible=state.status?.browser?.visible_available!==false;
 const heading=`<div class="dialog-heading"><h2>远程扫码登录 · ${acc}</h2>${button('close-qr-modal','关闭',{kind:'dialog-close',iconName:'close'})}</div>`;
 if(!qr)return `${heading}<p class="muted">正在初始化登录会话…</p>`;
 if(qr.status==='awaiting_password'){
  const errHtml=qr.password_error?`<div id="qr-pwd-error" class="dialog-error" role="alert">${esc(qr.password_error)}</div>`:'<div id="qr-pwd-error" class="dialog-error" role="alert" hidden></div>';
  const hintHtml=qr.password_hint?`<p id="qr-pwd-hint" class="small-note">密码提示：${esc(qr.password_hint)}</p>`:'<p id="qr-pwd-hint" class="small-note" hidden></p>';
  return `${heading}<form id="qr-password-form" class="qr-login-box">
   <p class="qr-steps" id="qr-phase">${esc(qr.phase||'扫码已确认，请输入 Telegram 两步验证密码')}</p>
   ${errHtml}${hintHtml}
   <label class="field"><span>两步验证密码（Cloud Password）</span><input id="qr-2fa-password" name="password" type="password" autocomplete="current-password" placeholder="输入 Telegram 两步验证密码" required ${qr.password_submitting?'disabled':''}></label>
   <div class="qr-meta"><span id="qr-remaining">剩余有效时间 ${Number(qr.remaining_seconds||0)} 秒</span></div>
   <div class="dialog-actions">${button('close-qr-modal','取消登录')}<button type="submit" class="primary" ${qr.password_submitting?'disabled':''}>${qr.password_submitting?'正在验证…':'验证并登录'}</button></div>
  </form>`;
 }
 if(qr.status==='completed'){
  return `${heading}<div class="qr-login-box"><p class="qr-steps"><strong>✅ 登录成功</strong>：已保存账号「${acc}」的离线会话，后续可直接后台自动执行签到或发言。</p><div class="dialog-actions"><span></span>${button('close-qr-modal','完成',{primary:true})}</div></div>`;
 }
 if(qr.status==='failed'||qr.status==='cancelled'||qr.status==='idle'){
  const errDesc=qr.error||qr.phase||(qr.status==='idle'?'扫码会话已结束或已重置，请重新获取二维码':'登录未完成，请重试');
  return `${heading}<div class="qr-login-box"><div class="dialog-error" role="alert">${esc(errDesc)}</div><div class="dialog-actions">${button('close-qr-modal','关闭')}${button('retry-qr-login','重新获取二维码',{primary:true,extra:`data-account="${acc}"`})}</div></div>`;
 }
 const qrBody=qr.qr_image
  ?`<img class="qr-img" src="${esc(qr.qr_image)}" alt="Telegram 登录二维码">`
  :`<div class="qr-placeholder">${esc(qr.status==='starting'?'正在启动无头浏览器并拉取二维码…':'正在刷新二维码，请稍候…')}</div>`;
 const winBtn=visible?button('switch-window-login','改用桌面浏览器窗口扫码',{kind:'ghost small',extra:`data-account="${acc}"`}):'<span></span>';
 return `${heading}<div class="qr-login-box">
  <div class="qr-frame">${qrBody}</div>
  <p class="qr-steps" id="qr-phase">${esc(qr.phase||'请使用手机 Telegram 扫描二维码（Settings → Devices → Link Desktop Device）')}</p>
  <div class="qr-meta"><span>不需要服务器图形桌面</span><span id="qr-remaining">剩余有效时间 ${Number(qr.remaining_seconds||0)} 秒</span></div>
  <div class="dialog-actions">${winBtn}${button('close-qr-modal','取消登录')}</div>
 </div>`;
}
function renderQrModal(prev=null){
 const qr=state.qrLogin;
 if(!qr)return;
 if(modal.open&&qr.status==='awaiting_password'&&prev?.status==='awaiting_password'&&modal.querySelector('#qr-password-form')){
  const ph=modal.querySelector('#qr-phase');if(ph)ph.textContent=qr.phase||'';
  const rem=modal.querySelector('#qr-remaining');if(rem)rem.textContent=`剩余有效时间 ${Number(qr.remaining_seconds||0)} 秒`;
  const errEl=modal.querySelector('#qr-pwd-error');
  if(errEl){errEl.textContent=qr.password_error||'';errEl.hidden=!qr.password_error;}
  const hintEl=modal.querySelector('#qr-pwd-hint');
  if(hintEl){hintEl.textContent=qr.password_hint?`密码提示：${qr.password_hint}`:'';hintEl.hidden=!qr.password_hint;}
  const pwdInp=modal.querySelector('#qr-2fa-password');
  const subBtn=modal.querySelector('#qr-password-form button[type="submit"]');
  const sub=Boolean(qr.password_submitting);
  if(pwdInp)pwdInp.disabled=sub;
  if(subBtn){subBtn.disabled=sub;subBtn.textContent=sub?'正在验证…':'验证并登录';}
  return;
 }
 if(modal.open&&prev&&prev.status===qr.status&&prev.qr_seq===qr.qr_seq&&modal.querySelector('.qr-frame')){
  const ph=modal.querySelector('#qr-phase');if(ph)ph.textContent=qr.phase||'';
  const rem=modal.querySelector('#qr-remaining');if(rem)rem.textContent=`剩余有效时间 ${Number(qr.remaining_seconds||0)} 秒`;
  const placeholder=modal.querySelector('.qr-frame .qr-placeholder');
  if(placeholder&&!qr.qr_image&&qr.phase)placeholder.textContent=qr.phase;
  return;
 }
 showModal(qrLoginModalHtml(qr),'远程扫码登录',{keepQr:true});
 if(qr.status==='awaiting_password'&&prev?.status!=='awaiting_password')modal.querySelector('#qr-2fa-password')?.focus();
}
async function pollQrLogin(){
 if(!state.qrLogin||!modal.open||qrPasswordSubmitting)return;
 const epoch=qrStateEpoch;
 if(qrPollInFlight===epoch)return;
 qrPollInFlight=epoch;
 try{
  const res=await api('/api/web_login/state');
  if(epoch!==qrStateEpoch||!state.qrLogin||!modal.open||qrPasswordSubmitting)return;
  qrPollFailCount=0;
  const prev=state.qrLogin;
  if(res.password_error&&qrDismissedPwdErr&&res.password_error===qrDismissedPwdErr){
   res.password_error='';
  }else if(res.password_error&&res.password_error!==qrDismissedPwdErr){
   qrDismissedPwdErr='';
  }
  if(!res.password_error&&prev._localPwdErr&&res.status==='awaiting_password'){
   res.password_error=prev._localPwdErr;
   res._localPwdErr=prev._localPwdErr;
  }
  state.qrLogin=res;
  renderQrModal(prev);
  if(res.status==='completed'){
   stopQrPoll();
   await refreshStatus();
   if(state.page==='accounts')render();
   notify(`账号「${res.account||prev.account}」扫码登录成功`);
   return;
  }
  if(['failed','cancelled','idle'].includes(res.status)){
   stopQrPoll();
   await refreshStatus();
   return;
  }
 }catch(err){
  if(epoch===qrStateEpoch){
   qrPollFailCount++;
   if(qrPollFailCount===1&&state.qrLogin)notify('获取扫码状态未完成：'+err.message,true);
  }
 }finally{
  if(qrPollInFlight===epoch)qrPollInFlight=0;
  if(epoch===qrStateEpoch&&!qrPasswordSubmitting&&state.qrLogin&&modal.open&&['starting','waiting_qr','awaiting_password'].includes(state.qrLogin.status)){
   stopQrPoll();
   qrPollTimer=setTimeout(pollQrLogin,qrPollFailCount>=2?3000:1200);
  }
 }
}
async function startQrLogin(accountName){
 qrStateEpoch++;
 qrPollInFlight=0;
 qrDismissedPwdErr='';
 stopQrPoll();
 qrPollFailCount=0;
 state.qrLogin={account:accountName,status:'starting',phase:'正在启动无头浏览器并连接 Telegram Web…',qr_image:'',qr_seq:0,password_hint:'',password_submitting:false,password_error:'',error:'',remaining_seconds:300};
 try{
  const res=await api('/api/web_login',{account:accountName,mode:'qr'});
  if(res.login_mode==='window'){
   state.qrLogin=null;
   await refreshStatus();
   notify('浏览器已启动，请用手机扫码，登录完成后自动关闭');
   return;
  }
  renderQrModal();
  pollQrLogin();
 }catch(err){
  state.qrLogin=null;
  throw err;
 }
}
async function closeQrLoginModal(){
 const wasActive=Boolean(state.qrLogin&&['starting','waiting_qr','awaiting_password'].includes(state.qrLogin.status));
 stopQrPoll();
 state.qrLogin=null;
 closeModal();
 if(wasActive){
  await api('/api/cancel',{}).catch(()=>{});
  await refreshStatus().catch(()=>{});
 }
}
function selectedRow(key=state.selected){return flatten(state.status).find(row=>keyOf(row)===key);}
function cloneGroupRule(src,{clearTarget=false}={}){
 const cloned=copy(src);
 delete cloned.primary;
 if(clearTarget){
  cloned.chat='';
  cloned.title='';
  delete cloned.topic;
  delete cloned.topic_id;
  delete cloned.is_forum;
 }
 return cloned;
}
function openEditor(index,options={}){
 const account=state.draft.accounts[state.accountIndex];
 const baseGroup=options.groupTemplate?copy(options.groupTemplate):(index<0?{chat:'',method:'text',message:'签到',reply_mode:state.draft.reply_mode||'reply_only'}:account.groups[index]);
 const gCopy=copy(baseGroup);
 const hasReplyWait=gCopy.reply_wait_seconds!==undefined&&gCopy.reply_wait_seconds!==null&&gCopy.reply_wait_seconds!=='';
 const hasAdv=Boolean(gCopy.share_group||gCopy.primary||gCopy.folder||hasReplyWait||(gCopy.reply_mode&&gCopy.reply_mode!==(state.draft.reply_mode||'reply_only'))||gCopy.success_keywords?.length||gCopy.fail_keywords?.length);
 const origChat=String(gCopy.chat||'').trim().replace(/^#/,'');
 state.editor={index,group:gCopy,actions:[],advancedOpen:Boolean(options.advancedOpen||hasAdv),topicsRemotePending:false,lastError:'',origTarget:{chat:origChat,is_forum:gCopy.is_forum,topic:gCopy.topic,topic_id:gCopy.topic_id}};
 state.editor.actions=actionsOf(state.editor.group);
 drawEditor();
}
function drawEditor(){
 if(!state.editor){pendingEditorRedraw=false;return;}
 // 指针按下期间（如失焦触发话题读取同时点击“取消/保存”）暂缓重建弹窗 DOM，避免销毁按钮吞掉 click
 if(isPointerDown&&modal.open){pendingEditorRedraw=true;return;}
 pendingEditorRedraw=false;
 const prevScroll=modal.open?modal.scrollTop:0;
 const restoreErr=String(state.editor.lastError||'').trim();
 showModal(groupEditor(state.editor,state),'编辑签到规则',{keepEditor:true});
 if(restoreErr){
  const errBox=modal.querySelector('#editor-error');
  if(errBox){errBox.textContent=restoreErr;errBox.hidden=false;}
  state.editor.lastError=restoreErr;
 }
 if(prevScroll)modal.scrollTop=prevScroll;
 hydrateAuthImages(modal);
}

function patchEditorTopicField(editor){
 if(!editor||state.editor!==editor)return;
 if(modal.open){
  if(isPointerDown){pendingEditorRedraw=true;return;}
  const tf=modal.querySelector('.topic-field');
  if(tf){tf.outerHTML=topicEditor(editor);return;}
 }
 drawEditor();
}

async function loadEditorTopics(refresh=false){
 const editor=state.editor;if(!editor)return;
 const account=state.draft.accounts[state.accountIndex],name=state.origins.get(account);
 const chat=String(editor.group.chat||'').trim().replace(/^#/,'');
 if(!/^-?[1-9]\d*$/.test(chat))throw new Error('请从会话列表选择数字 ID，再识别话题');
 if(chat.startsWith('-')&&(!name||name!==account.name))throw new Error('请先保存账号名称，再读取会话话题');
 const requestId=Symbol();const isRemote=!/^\d+$/.test(chat);editor.topicRequest=requestId;editor.topicsLoading=true;editor.topicsRemotePending=isRemote;if(isRemote)editor.remoteTopicInFlightCount=(editor.remoteTopicInFlightCount||0)+1;editor.topicsError='';editor.topics=null;
 patchEditorTopicField(editor);
 try{
  const result=!isRemote?{is_forum:false,topics:[]}:await api('/api/topics?'+new URLSearchParams({account:name,chat,title:editor.group.title||'',folder:editor.group.folder||'',refresh:refresh?'1':'0'}),undefined,{timeoutMs:310000});
  if(state.editor!==editor||editor.topicRequest!==requestId||String(editor.group.chat).trim().replace(/^#/,'')!==chat)return;
  editor.lastError='';
  editor.topics=result;editor.group.is_forum=result.is_forum;
  if(!result.is_forum){delete editor.group.topic;delete editor.group.topic_id;}
  else{
   const matches=result.topics.filter(topic=>topic.title===editor.group.topic&&(!editor.group.topic_id||topic.id===editor.group.topic_id));
   if(matches.length===1)editor.group.topic_id=matches[0].id;
   else {delete editor.group.topic;delete editor.group.topic_id;}
  }
  if(refresh)notify(result.is_forum?`已刷新 ${result.topics.length} 个话题`:'已确认此会话没有话题');
 }catch(error){if(state.editor===editor&&editor.topicRequest===requestId)editor.topicsError='识别未完成：'+error.message+'。请重试后选择发送位置。';}
 finally{if(isRemote)editor.remoteTopicInFlightCount=Math.max(0,(editor.remoteTopicInFlightCount||1)-1);if(state.editor===editor&&editor.topicRequest===requestId){editor.topicsLoading=false;editor.topicsRemotePending=false;patchEditorTopicField(editor);}}
}

const RESERVED_DEVICES=new Set(['CON','CONIN$','CONOUT$','PRN','AUX','NUL',...Array.from({length:9},(_,i)=>`COM${i+1}`),...Array.from({length:9},(_,i)=>`LPT${i+1}`)]);
function safeAccountKey(name){
 const result=String(name||'').trim().replace(/[\\/:*?"<>|\x00-\x1f]/g,'_');
 if(!result||result==='.'||result==='..'||result.endsWith('.')||result.startsWith('_')||RESERVED_DEVICES.has(result.split('.')[0].toUpperCase()))return '';
 return result;
}
function validButtonMessageRef(raw){
 const value=String(raw||'').trim();
 if(!value)return true;
 if(/^[1-9]\d*$/.test(value))return true;
 try{
  const url=new URL(/^https?:\/\//i.test(value)?value:'https://'+value);
  if(!['http:','https:'].includes(url.protocol.toLowerCase())||!['t.me','www.t.me','telegram.me','www.telegram.me'].includes(url.hostname.toLowerCase())||url.hash)return false;
  if(!/^\/(?:(?:c\/[1-9]\d*)|[A-Za-z][A-Za-z0-9_]{2,})\/[1-9]\d*(?:\/[1-9]\d*)?$/.test(url.pathname))return false;
  for(const [k,v] of url.searchParams){
   if(k!=='thread'&&k!=='single')return false;
   if(k==='thread'&&!/^[1-9]\d*$/.test(v))return false;
  }
  if(url.searchParams.getAll('thread').length>1)return false;
  const match=url.pathname.match(/^\/(?:(?:c\/[1-9]\d*)|[A-Za-z][A-Za-z0-9_]{2,})\/([1-9]\d*)(?:\/([1-9]\d*))?$/);
  if(match&&match[2]&&url.searchParams.has('thread')&&match[1]!==url.searchParams.get('thread'))return false;
  return true;
 }catch{return false;}
}

function normalizeActions(actions,chat){
 return actions.map(a=>{
  const result={...a,method:a.method||'text'};
  if(result.method==='text'&&!lines(result.message).trim())throw new Error('文字签到必须配置发送文字');
  if(['image_text','image_only'].includes(result.method)&&!String(result.image||'').trim())throw new Error('图片签到必须配置图片路径');
  if(result.method==='image_text'&&!lines(result.message).trim())throw new Error('图片＋文字签到必须配置说明文字');
  if(result.method==='command_button'&&!(Array.isArray(result.click_button)?result.click_button.length:String(result.click_button||'').trim()))throw new Error('按钮签到必须配置按钮文字');
  if(['command','command_button'].includes(result.method)&&!lines(result.message).trim())throw new Error('请填写口令');
  if(result.method==='button_only'){
   result.click_button=String(result.click_button||'').trim();
   if(!result.click_button||/[\r\n]/.test(result.click_button))throw new Error('请填写一个按钮的完整文字');
   result.button_message=String(result.button_message||'').trim();
   if(String(chat||'').startsWith('-')&&!result.button_message)throw new Error('群聊的仅按钮签到需要指定消息链接或数字消息 ID');
   if(result.button_message&&!validButtonMessageRef(result.button_message))throw new Error('请输入有效的 Telegram 消息链接或数字消息 ID');
  }else delete result.button_message;
  if(!['image_text','image_only'].includes(result.method))delete result.image;
  if(!['command_button','button_only'].includes(result.method))delete result.click_button;
  if(['image_only','button_only'].includes(result.method))delete result.message;
  return result;
 });
}

async function saveEditor(){
 const {group:g,actions,index}=state.editor,account=state.draft.accounts[state.accountIndex];
 if(state.editor.topicsLoading)throw new Error('正在识别发送位置，请稍候');
 if(state.editor.topicsError)throw new Error('请先重试会话识别，确认发送位置后保存');
 if(g.is_forum&&(!g.topic||!g.topic_id))throw new Error('请先选择签到发送话题');
 g.chat=String(g.chat||'').trim().replace(/^#/,'');
 if(!/^-?\d+$|^@[A-Za-z0-9_]{3,}$/.test(g.chat))throw new Error('请输入有效的数字会话 ID 或 @用户名');
 if(account.groups.some((other,i)=>i!==index&&String(other.chat).toLowerCase()===g.chat.toLowerCase()))throw new Error('这个会话已经存在，请在原会话中添加动作');
 for(const key of ['title','folder','share_group']){if(typeof g[key]==='string')g[key]=g[key].trim();}
 if(!g.share_group)delete g.share_group;
 const normalized=normalizeActions(actions,g.chat);
 for(const key of ['method','message','image','click_button','button_message','actions'])delete g[key];
 if(normalized.length===1)Object.assign(g,normalized[0]);else g.actions=normalized;
 g.reply_mode??=state.draft.reply_mode||'reply_only';
 if(g.enabled!==false)delete g.enabled;
 if(g.reply_wait_seconds===''||g.reply_wait_seconds===null||g.reply_wait_seconds===undefined)delete g.reply_wait_seconds;
 else{
  const rw=Number(g.reply_wait_seconds);
  if(!Number.isFinite(rw)||rw<0||rw>3600)throw new Error('本群反馈等待上限必须是 0–3600 秒的数字');
  g.reply_wait_seconds=rw;
 }
 if(!g.success_keywords?.length)delete g.success_keywords;
 if(!g.fail_keywords?.length)delete g.fail_keywords;
 if(g.primary){if(!g.share_group)throw new Error('指定主群之前请填写共用系统名称');account.groups.forEach(other=>{if(other.share_group===g.share_group)delete other.primary;});}
 if(!g.share_group)delete g.primary;
 if(index<0)account.groups.push(g);else account.groups[index]=g;
 filterVisibleCheckedGroups();
 markDirty();closeModal();render();notify('规则已加入草稿，请保存配置后执行');
}

function chooserAccountName(){
 if(state.chooserTarget==='messager')return state.messagerDraft?.account||'';
 const account=state.draft.accounts[state.accountIndex],original=state.origins.get(account);
 if(!original||original!==account.name)throw new Error('请先保存账号及名称修改，再读取会话列表');
 return original;
}
async function openChooser(refresh=false){
 const original=chooserAccountName();
 if(!original)throw new Error('请先选择账号，再读取会话列表');
 const cc=state.chooser;
 if(cc.loading)return;
 if(cc.loadedFolder!==cc.folder){cc.dialogs=[];cc.updated=null;cc.cached=false;cc.checked.clear();}
 const seq=++chooserReqSeq;
 cc.loading=true;cc.error='';state.chooserMode='dialogs';drawChooser();if(!chooser.open)chooser.showModal();
 try{
  const data=await api('/api/dialogs?'+new URLSearchParams({account:original,folder:cc.folder,...(refresh?{refresh:'1'}:{})}),undefined,{timeoutMs:310000});
  if(seq!==chooserReqSeq||state.chooser!==cc||state.chooserMode!=='dialogs')return;
  cc.dialogs=data.dialogs;cc.folders=data.folders||[];cc.updated=data.updated;cc.cached=data.cached;cc.loadedFolder=cc.folder;cc.checked.clear();
 }catch(error){if(seq===chooserReqSeq&&state.chooser===cc&&state.chooserMode==='dialogs'){cc.error=error.message;cc.cached=cc.dialogs.length>0;}}
 finally{if(seq===chooserReqSeq&&state.chooser===cc){cc.loading=false;if(state.chooserMode==='dialogs'&&chooser.open)drawChooser();}}
}
function drawChooser(){
 const prevScroll=chooser.querySelector('.chooser-list')?.scrollTop||0;
 const ae=document.activeElement;
 const activeId=ae&&chooser.contains(ae)?ae.id:'';
 const activeCheck=ae&&chooser.contains(ae)?ae.dataset?.chooseCheck:undefined;
 const selStart=ae?.selectionStart;
 const cc=state.chooser,list=cc.dialogs.filter(d=>(d.title+' '+d.id).toLowerCase().includes(cc.query.toLowerCase()));
 const forMessager=state.chooserTarget==='messager';
 const count=cc.loading?'正在连接 Telegram 并读取会话…':forMessager?`${list.length} 个会话${cc.updated?' · '+(cc.cached?'缓存于 ':'更新于 ')+esc(cc.updated):''}`:`${list.length} 个会话 · 已选 ${cc.checked.size} 个${cc.updated?' · '+(cc.cached?'缓存于 ':'更新于 ')+esc(cc.updated):''}`;
 const rows=list.map(d=>`<div class="chooser-row">${forMessager?'':`<input type="checkbox" data-choose-check="${esc(d.id)}" aria-label="勾选 ${esc(d.title||d.id)}" ${cc.loading||d.is_forum?'disabled':''} ${d.is_forum?'title="论坛群请单独选择话题"':''} ${cc.checked.has(String(d.id))?'checked':''}>`}<div class="identity">${esc(d.title||d.id)}<small>${esc(d.id)} · ${esc(d.type||'')}</small></div>${button('choose-one',d.is_forum?'选择话题':'选用',{kind:'small',disabled:cc.loading,extra:`data-id="${esc(d.id)}"`})}</div>`).join('');
 const emptyText=cc.loading?'读取中…':cc.error?'读取未完成，可刷新列表或返回填写会话 ID。':cc.query?'没有匹配的会话':'当前列表没有会话';
 const closeLabel=forMessager?'返回群聊发言':state.editor?.standaloneBatch?'关闭':'返回规则编辑';
 const batchNote=forMessager?'点击对应群聊右侧按钮即可填入发言目标；若为论坛群，将自动识别并供你选择话题。':state.editor?.standaloneBatch?'批量添加将使用默认「文字签到（签到）」，加入草稿后可逐群编辑。':'批量添加将复用当前编辑窗口中的签到动作。';
 chooser.innerHTML=`<div class="dialog-heading"><h2>从 Telegram 会话中选择</h2>${button('close-chooser',closeLabel,{kind:'dialog-close',iconName:'close'})}</div>
 <div class="toolbar"><div class="search-group"><select data-control="chooser-folder" aria-label="Telegram 文件夹" ${cc.loading?'disabled':''}>${option('','全部会话',cc.folder)}${cc.folders.map(f=>option(f,f,cc.folder)).join('')}</select><input id="chooser-search" data-control="chooser-search" aria-label="搜索会话" placeholder="搜索会话" value="${esc(cc.query)}"></div>${button('refresh-chooser','刷新列表',{iconName:'refresh',disabled:cc.loading})}</div>
 <p class="small-note" role="status">${cc.error&&!cc.dialogs.length?'会话列表读取失败':count}</p>${cc.error?`<div class="dialog-error" role="alert">${esc(cc.error)}</div>`:''}
 <div class="chooser-list" aria-busy="${cc.loading}">${rows||`<div class="empty-state">${emptyText}</div>`}</div>
 <p class="small-note">${batchNote}${forMessager?'':'普通会话可批量添加；论坛群请单独选择话题。已有会话自动跳过。'}</p>
 <div class="dialog-actions">${button('close-chooser','返回')}${forMessager?'':button('choose-batch',`添加选中的 ${cc.checked.size} 个会话`,{primary:true,disabled:!cc.checked.size||cc.loading})}</div>`;
 const nl=chooser.querySelector('.chooser-list');
 if(nl&&prevScroll)nl.scrollTop=prevScroll;
 if(activeId){
  const next=chooser.querySelector('#'+CSS.escape(activeId));
  if(next){next.focus();if(typeof selStart==='number'&&next.setSelectionRange){try{next.setSelectionRange(selStart,selStart);}catch{}}}
 }else if(activeCheck!==undefined){
  chooser.querySelector(`[data-choose-check="${CSS.escape(activeCheck)}"]`)?.focus();
 }
}

function planProbe(){
 if(state.status?.busy)throw new Error('当前任务正在运行，请等待结束或取消任务');
 const rows=flatten(state.status).filter(r=>!state.accountFilter||r.account===state.accountFilter);
 const accs=(state.status?.accounts||[]).filter(a=>!state.accountFilter||a.name===state.accountFilter);
 if(!rows.length&&!accs.length){notify('没有可体检的账号或会话');return;}
 const scopeText=rows.length
  ?(state.accountFilter?`账号「${state.accountFilter}」下的 ${rows.length} 个会话`:`全部账号共 ${rows.length} 个会话`)
  :(state.accountFilter?`账号「${state.accountFilter}」的登录状态`:`全部 ${accs.length} 个账号的登录状态`);
 const detailText=rows.length
  ?`将逐一打开${esc(scopeText)}，核对会话标题、话题与输入框可用性，<strong>不会发送任何消息</strong>。`
  :`当前范围暂未配置会话，将只读检查${esc(scopeText)}，<strong>不会发送任何消息</strong>。`;
 showModal(`<h2>确认只读体检</h2><p class="muted">${detailText}</p><div class="evidence-block draft-warning"><div class="eyebrow">注意未读标记</div><p class="small-note">打开会话时，Telegram 会将这些会话的未读消息标为已读。</p></div><div class="dialog-actions">${button('close-modal','取消')}${button('confirm-probe','开始只读体检',{primary:true,iconName:'shield'})}</div>`,'确认只读体检');
}

function buildChatsByAccount(targetRows){
 const out={};
 for(const r of targetRows){
  if(!r?.account||!r?.chat)continue;
  if(!out[r.account])out[r.account]=[];
  const cid=String(r.chat);
  if(!out[r.account].includes(cid))out[r.account].push(cid);
 }
 return out;
}

function plan({row=null,rows=null,account=null}={}){
 if(state.status?.busy)throw new Error('当前任务正在运行，请等待结束或取消任务');
 if(account!==null&&!(state.status?.accounts||[]).some(a=>a.name===account))throw new Error('请选择有效账号');
 const allRows=flatten(state.status);
 const isMultiSelect=Array.isArray(rows);
 const targets=isMultiSelect?rows:(row?[row]:allRows.filter(r=>(account===null||r.account===account)&&isRunnableTodo(r,allRows)));
 if(!targets.length){notify(isMultiSelect?'请先勾选至少 1 个需要补签的会话。':account!==null?'此账号今天没有待签到会话；需要再次发送时请选择单群重签。':'今天没有待执行的会话；需要重签时请在会话详情或多选框中单独选择。');return;}
 if(isMultiSelect){
  state.pendingPlan={chats_by_account:buildChatsByAccount(targets),fromSelection:true};
 }else{
  state.pendingPlan=row?{account:row.account,chats:[row.chat]}:account!==null?{account}:{};
 }
 const byAccount=Map.groupBy?Map.groupBy(targets,r=>r.account):targets.reduce((map,r)=>(map.set(r.account,[...(map.get(r.account)||[]),r]),map),new Map());
 const visible=state.status?.browser?.visible_available!==false;
 const notifyNote=row?'单群手动执行或重签不会触发微信结果推送，避免消耗每日推送额度。':isMultiSelect?'多选补签默认不消耗微信推送额度（可在下方按需勾选推送）。':'';
 const involvedAccs=new Set(targets.map(r=>r.account));
 const linkedTodos=(!row&&!isMultiSelect)?(state.status?.messager?.tasks_summary||[]).filter(t=>t.join_checkin&&!t.reservation?.enabled&&!(t.has_reservation&&t.next_reservation&&!t.next_reservation.active_now)&&(account===null||t.account===account)&&(Number(t.total_count||0)-Number(t.today_sent||0))>0)
  :(isMultiSelect&&targets.length>1?(state.status?.messager?.tasks_summary||[]).filter(t=>t.join_checkin&&!t.reservation?.enabled&&!(t.has_reservation&&t.next_reservation&&!t.next_reservation.active_now)&&involvedAccs.has(t.account)&&(Number(t.total_count||0)-Number(t.today_sent||0))>0):[]);
 const linkedCheckHtml=linkedTodos.length?`<label class="check-label"><input type="checkbox" id="run-linked-messager" ${isMultiSelect?'':'checked'}>签到完成后接续执行即时关联发言任务（${linkedTodos.length} 个预设；带预约时间的方案将按预约时间执行）</label>`:'';
 const batchNotifyHtml=(isMultiSelect&&(state.status?.automation?.notifications_enabled??state.cfg?.notifications?.enabled))?`<label class="check-label"><input type="checkbox" id="run-batch-notify">本轮批量补签完成后推送微信汇总通知</label>`:'';
 const recheckableInTargets=isMultiSelect?targets.filter(r=>r.confirm!=='success'&&r.can_recheck):[];
 const recheckShortcutBtn=recheckableInTargets.length?button('recheck-from-plan',`仅只读补查待核对项（${recheckableInTargets.length}）`,{iconName:'search'}):'';
 const titleText=isMultiSelect?`确认批量补签（已选 ${targets.length} 个会话）`:(row?.confirm?'核对后再次发送':row?'确认单群签到':account!==null?'确认单账号签到':'确认本轮签到');
 showModal(`<h2>${esc(titleText)}</h2><p class="muted">本操作会按已保存的规则向所选目标发送消息。共用系统签中一个后，其余成员共享结果。${notifyNote?esc(notifyNote):''}</p>${state.dirty?'<div class="dialog-error">你有未保存的配置，本轮将使用磁盘上已保存的规则。</div>':''}<div class="plan-list">${[...byAccount].map(([name,accRows])=>`<p><strong>${esc(name)}</strong> · ${accRows.length} 个目标<br>${accRows.map(r=>esc(r.name)).join('、')}</p>`).join('')}</div>${targets.some(r=>r.confirm)?'<p class="small-note">⚠ 部分所选目标今日已有执行记录。已发未确认的会话建议优先点击「只读补查」，避免重复发信。</p>':''}<label class="check-label"><input type="checkbox" id="show-run-browser" ${visible?'checked':'disabled'}>显示签到过程（打开 Telegram 浏览器窗口）</label>${visible?'':'<p class="small-note">当前服务器没有可视桌面，本轮使用后台浏览器。</p>'}${batchNotifyHtml}${linkedCheckHtml}<div class="dialog-actions">${button('close-modal','返回检查')}${recheckShortcutBtn}${button('confirm-run','确认发送',{primary:true,iconName:'play'})}</div>`,'确认签到发送');
}

async function startJob(mode,params={}){const res=await api('/api/'+mode,params);state.lastStartedJobId=res.job_id||null;await refreshStatus();if(state.status?.busy||state.status?.job?.id!==res.job_id)notify(mode==='recheck'?'正在补查反馈，不会重新发送':mode==='probe'?'只读体检已开始（打开会话会标为已读）':'签到任务已提交');}

function showProbe(result){
 const summary=result.summary;
 showModal(`<h2>只读体检结果</h2><p class="muted">检查 ${summary.total} 个会话，可用 ${summary.ok}，不可用 ${summary.bad}；账号错误 ${summary.account_errors||0}。</p><div class="table-scroll"><table class="config-table"><thead><tr><th>账号 / 会话</th><th>结果</th><th>原因 / 耗时</th></tr></thead><tbody>${result.accounts.flatMap(a=>a.chats.length?a.chats.map(c=>`<tr><td>${esc(a.account)}<br>${esc(c.name)}</td><td>${c.ok?'可用':'不可用'}</td><td>${esc(c.error||'目标与输入框已核对')} · ${c.elapsed}s</td></tr>`):[a.error?`<tr><td>${esc(a.account)}</td><td>未完成</td><td>${esc(a.error)} · ${a.elapsed}s</td></tr>`:`<tr><td>${esc(a.account)}</td><td>登录有效</td><td>账号已登录（暂未配置会话） · ${a.elapsed}s</td></tr>`]).join('')}</tbody></table></div><div class="dialog-actions">${button('close-modal','关闭',{primary:true})}</div>`,'体检结果');
}

async function removeAccount(index){
 const account=state.draft?.accounts?.[index];
 if(!account)return;
 if(!state.origins.get(account)){
  state.pendingDelete={type:'draft-account',index,name:account.name||'未命名账号'};
  showModal(`<h2>从草稿移除新账号？</h2><p class="muted">「${esc(account.name||'未命名账号')}」尚未保存到配置文件，移除后仅从当前草稿清除，不会影响磁盘上的其他账号与会话。</p><div class="dialog-actions">${button('close-modal','保留账号')}${button('confirm-delete-draft-account','移除草稿账号',{kind:'danger'})}</div>`,'移除草稿账号');
  return;
 }
 if(state.dirty)throw new Error('请先保存其他修改，再删除账号');
 state.pendingDelete={type:'account',index,name:account.name};
 showModal(`<h2>删除账号与本地登录会话？</h2><p class="muted">将删除「${esc(account.name)}」的配置、今日状态及本地登录会话。以后使用需要重新扫码。</p><div class="dialog-actions">${button('close-modal','保留账号')}${button('confirm-delete','删除账号与会话',{kind:'danger'})}</div>`,'删除账号');
}

function messagerClockContext(){
 const zone=state.status?.automation?.settings?.timezone||'Asia/Hong_Kong';
 const nowMs=state.status?.server_time?state.status.server_time*1000+Math.max(0,Date.now()-(state.statusReceivedAt||Date.now())):Date.now();
 return {zone,nowMs};
}
async function saveCurrentMessagerPreset({asNew=false}={}){
 const draft=state.messagerDraft,risk=evaluateMessagerRisk(draft,state.messager,state.cfg||state.draft,state.status);
 if(!risk.ok)throw new Error(risk.errors[0]);
 const item=buildMessagerPayload(draft);
 if(asNew)delete item.id;
 const list=[...(state.messager?.tasks||[])];
 const idx=(!asNew&&item.id)?list.findIndex(t=>t.id===item.id):-1;
 if(idx>=0)list[idx]=item;else list.unshift(item);
 const res=await api('/api/messager/tasks',{tasks:list});
 state.messager=res;
 const savedItem=idx>=0?res.tasks[idx]:res.tasks[0];
 if(savedItem?.id){
  state.messagerDraft=createMessagerDraft(state.cfg||state.draft,state.status,savedItem);
 }
 return {item,savedId:savedItem?.id||draft.id||''};
}

function reservePresetMetaText(target,tasks,{scheduleMode,startTime,endTime,stopTime='',weekdays,useDraft=null}={}){
 const draftEditing=state.messagerDraft?.id===target.id&&isMessagerDraftDirty(state.messagerDraft,tasks);
 const shouldUseDraft=useDraft===null?draftEditing:Boolean(useDraft);
 const src=shouldUseDraft?state.messagerDraft:target;
 const winEnabled=src.windows_enabled!==undefined?Boolean(src.windows_enabled):(src.mode==='window');
 const wins=winEnabled&&Array.isArray(src.windows)?src.windows:[];
 const totalCount=Number(src.total_count||target.total_count||30);
 const batch=Number(src.batch_size||target.batch_size||10);
 const iMin=Number(src.interval_min_seconds??target.interval_min_seconds??5);
 const iMax=Number(src.interval_max_seconds??target.interval_max_seconds??15);
 const {zone,nowMs}=messagerClockContext();
 const resOverride=scheduleMode?{
  enabled:scheduleMode!=='manual',
  schedule_mode:scheduleMode,
  start_time:startTime||'20:00',
  end_time:endTime||'20:30',
  stop_time:stopTime||'',
  weekdays:normalizeWeekdays(weekdays),
 }:null;
 const eta=estimateMessagerCompletion(src,{nowMs,zone,reservationOverride:resOverride});
 const winPart=wins.length
  ?`（其中特定子时段合计 ${wins.reduce((a,w)=>a+(Number(w?.count)||0),0)} 条，随整套方案一并执行）`
  :'';
 const etaText=`预计耗时约 ${formatDuration(eta.totalSeconds)}${eta.clockText?`，预计 ${eta.clockText} 完成`:''}`;
 const stopNote=/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(String(stopTime||'').trim())
  ?`；到达每日 ${String(stopTime).trim()} 后自动停止发送（不强行加速）`
  :'';
 return `将按整套方案共 ${totalCount} 条执行${winPart}（每批 ${batch} 条 · 句间 ${iMin}–${iMax} 秒）；到开始窗触发后完整跑完，${etaText}${stopNote}。`;
}

function syncMessagerDraftScheduleOnly(reservedTask,{windowId=''}={}){
 if(!state.messagerDraft||!reservedTask||state.messagerDraft.id!==reservedTask.id)return;
 const fresh=createMessagerDraft(state.cfg||state.draft,state.status,reservedTask);
 state.messagerDraft.reservation=fresh.reservation;
 if(windowId&&windowId!=='__scheme__'){
  if(windowId==='__all__'){
   state.messagerDraft.windows=fresh.windows;
  }else if(Array.isArray(state.messagerDraft.windows)){
   const matchedFresh=(fresh.windows||[]).find(w=>String(w.id||'')===String(windowId));
   const draftWin=state.messagerDraft.windows.find(w=>String(w.id||'')===String(windowId));
   if(draftWin&&matchedFresh){
    draftWin.schedule_mode=matchedFresh.schedule_mode;
    draftWin.daily_enabled=matchedFresh.daily_enabled;
    draftWin.once_enabled=matchedFresh.once_enabled;
    draftWin.once_anchor_date=matchedFresh.once_anchor_date||'';
   }
  }
  state.messagerDraft.daily_enabled=(state.messagerDraft.windows||[]).some(w=>w.daily_enabled);
  state.messagerDraft.once_enabled=(state.messagerDraft.windows||[]).some(w=>w.once_enabled);
 }
}

function updateReserveModalPreview(){
 const form=modal.querySelector('#messager-reserve-form');
 if(!form)return;
 const errBox=form.querySelector('#reserve-error');
 if(errBox){errBox.hidden=true;errBox.textContent='';}
 const tasks=state.messager?.tasks||[];
 const pid=form.querySelector('#reserve-preset-id')?.value||'';
 const target=tasks.find(t=>t.id===pid)||tasks[0];
 if(!target)return;
 const modeVal=form.querySelector('input[name="schedule_mode"]:checked')?.value||'once';
 const wkWrap=form.querySelector('#reserve-weekdays-wrap');
 if(wkWrap)wkWrap.hidden=modeVal!=='weekly';
 const weekdays=[...form.querySelectorAll('input[name="weekdays"]:checked')].map(el=>Number(el.value));
 const st=form.querySelector('#reserve-start-time')?.value||'20:00';
 const et=form.querySelector('#reserve-end-time')?.value||'20:30';
 const saveBefore=Boolean(form.querySelector('#reserve-save-before-submit')?.checked);
 const draftMatch=Boolean(saveBefore&&state.messagerDraft?.id===target.id&&isMessagerDraftDirty(state.messagerDraft,tasks));
 const stopVal=draftMatch?(state.messagerDraft.stop_time_enabled===false?'':String(state.messagerDraft.stop_time||'').trim()):String(target.stop_time||target.reservation?.stop_time||'').trim();
 const stopInfo=form.querySelector('#reserve-stop-info');
 if(stopInfo){
  stopInfo.innerHTML=stopVal
   ?`<div class="eyebrow">方案最晚停止时间（只读）</div><p class="small-note">${draftMatch?'按待保存表单修改，最晚停止时间将设为':'该方案已设定最晚停止时间为'} <strong class="mono">${esc(stopVal)}</strong>（如需调整或取消，请前往方案配置区「设定任务最晚停止时间」处修改）。</p>`
   :'<div class="eyebrow">方案最晚停止时间（只读）</div><p class="small-note">当前方案未设置最晚停止时间（如需到点自动停发，请在方案配置区开启）。</p>';
 }
 const meta=form.querySelector('#reserve-preset-meta');
 if(meta)meta.textContent=reservePresetMetaText(target,tasks,{scheduleMode:modeVal,startTime:st,endTime:et,stopTime:stopVal,weekdays,useDraft:draftMatch});
}

function messagerReserveModalHtml(tasks,selectedId){
 const target=(tasks||[]).find(t=>t.id===selectedId)||tasks?.[0];
 if(!target)return '<h2>预约发言任务</h2><p class="muted">请先填写并保存一个常用发言方案。</p><div class="dialog-actions"><button type="button" data-action="close-modal">关闭</button></div>';
 const resCfg=normalizeSchemeReservation(target.reservation);
 const startVal=resCfg.start_time||'20:00';
 const endVal=resCfg.end_time||'20:30';
 const stopVal=String(target.stop_time||resCfg.stop_time||'').trim();
 const curMode=resCfg.enabled?resCfg.schedule_mode:'once';
 const curWeekdays=resCfg.weekdays?.length?resCfg.weekdays:[1,2,3,4,5];
 const sch=resolveCheckinSchedule(state.messager,state.cfg||state.draft,state.status);
 const schTip=sch.enabled?`<p class="small-note">已开启每日签到（${esc(sch.time)}），预约启动时间窗须避开 ${esc(sch.avoid_start)}–${esc(sch.avoid_end)}。</p>`:'';
 const draftDirty=state.messagerDraft?.id===target.id&&isMessagerDraftDirty(state.messagerDraft,tasks);
 const effStopVal=draftDirty?(state.messagerDraft.stop_time_enabled===false?'':String(state.messagerDraft.stop_time||'').trim()):stopVal;
 const dirtyHtml=draftDirty
  ?'<label class="check-label span-full"><input type="checkbox" id="reserve-save-before-submit" checked>预约前同步保存当前表单修改到该方案</label>'
  :'';
 const stopInfoHtml=effStopVal
  ?`<div id="reserve-stop-info" class="evidence-block span-full"><div class="eyebrow">方案最晚停止时间（只读）</div><p class="small-note">${draftDirty?'按待保存表单修改，最晚停止时间将设为':'该方案已设定最晚停止时间为'} <strong class="mono">${esc(effStopVal)}</strong>（如需调整或取消，请前往方案配置区「设定任务最晚停止时间」处修改）。</p></div>`
  :`<div id="reserve-stop-info" class="evidence-block span-full"><div class="eyebrow">方案最晚停止时间（只读）</div><p class="small-note">当前方案未设置最晚停止时间（如需到点自动停发，请在方案配置区开启）。</p></div>`;
 const wkSet=new Set(curWeekdays);
 const weekdaysHtml=`<div id="reserve-weekdays-wrap" class="field span-full" ${curMode==='weekly'?'':'hidden'}>
  <div class="messager-weekdays-head"><span>选择每周启动日期（可多选）</span><div class="actions">${button('reserve-weekdays-preset','工作日',{kind:'small ghost',extra:'data-days="1,2,3,4,5"'})}${button('reserve-weekdays-preset','周末',{kind:'small ghost',extra:'data-days="6,7"'})}${button('reserve-weekdays-preset','每天',{kind:'small ghost',extra:'data-days="1,2,3,4,5,6,7"'})}</div></div>
  <div class="messager-weekdays-picker">${WEEKDAY_OPTIONS.map(([d,lbl])=>`<label class="weekday-chip"><input type="checkbox" name="weekdays" value="${d}" ${wkSet.has(d)?'checked':''}><span>${lbl}</span></label>`).join('')}</div>
 </div>`;
 return `<form id="messager-reserve-form">
  <h2>预约发言方案按时段执行</h2>
  <p class="muted">设置整套发言方案的启动时间窗（如每周周几的几点到几点开始任务），到点启动后完整执行整套方案；不会改动方案内「每日 / 指定时间段定量发送」子任务。</p>
  <div id="reserve-error" class="dialog-error" role="alert" hidden></div>
  <div class="fields">
   <label class="field span-full"><span>选择已保存方案</span><select id="reserve-preset-id" name="preset_id">${tasks.map(t=>option(t.id,`${t.name||t.title||t.chat} (${t.account} → ${t.title||t.chat})`,target.id)).join('')}</select></label>
   <label class="field"><span>启动时间窗开始（HH:MM）</span><input id="reserve-start-time" name="start_time" class="mono" type="text" inputmode="numeric" maxlength="5" placeholder="20:00" value="${esc(startVal)}" required></label>
   <label class="field"><span>启动时间窗结束（HH:MM）</span><input id="reserve-end-time" name="end_time" class="mono" type="text" inputmode="numeric" maxlength="5" placeholder="20:30" value="${esc(endVal)}" required></label>
   <fieldset class="account-scope span-full"><legend>预约执行模式</legend><div class="actions"><label class="check-label"><input type="radio" name="schedule_mode" value="once" ${curMode==='once'?'checked':''}>单次预约（执行一次后自动复位）</label><label class="check-label"><input type="radio" name="schedule_mode" value="daily" ${curMode==='daily'?'checked':''}>每日预约（每天在此时间窗启动）</label><label class="check-label"><input type="radio" name="schedule_mode" value="weekly" ${curMode==='weekly'?'checked':''}>每周预约（按周几在此时间窗启动）</label></div></fieldset>
   ${weekdaysHtml}
   <label class="check-label span-full"><input type="checkbox" id="reserve-random-start" name="random_start" ${resCfg.random_start?'checked':''}>在所选启动时间窗内随机时间点开始任务（更自然拟人）</label>
   ${stopInfoHtml}
   <p id="reserve-preset-meta" class="small-note span-full">${esc(reservePresetMetaText(target,tasks,{scheduleMode:curMode,startTime:startVal,endTime:endVal,stopTime:effStopVal,weekdays:curWeekdays,useDraft:draftDirty}))}</p>
   ${dirtyHtml}
  </div>
  ${schTip}
  <div class="dialog-actions"><button type="button" data-action="close-modal">取消</button><button type="submit" class="primary">确认预约</button></div>
 </form>`;
}

function messagerRenameModalHtml(target){
 return `<form id="messager-rename-form">
  <h2>修改发言方案名称</h2>
  <p class="muted">给预设方案取一个清晰易辨的名称，方便快速切换与预约管理。</p>
  <input type="hidden" name="preset_id" value="${esc(target.id)}">
  <div class="fields"><label class="field span-full"><span>方案名称（1–80 字）</span><input id="rename-preset-input" name="name" maxlength="80" value="${esc(target.name||target.title||target.chat)}" required></label></div>
  <div class="dialog-actions"><button type="button" data-action="close-modal">取消</button><button type="submit" class="primary">保存名称</button></div>
 </form>`;
}

function resolveStartModalSource(){
 if(state.pendingStartIsPreset&&state.pendingStartPresetId&&!state.pendingStartFromDirty){
  const savedItem=(state.messager?.tasks||[]).find(t=>t.id===state.pendingStartPresetId);
  if(savedItem)return savedItem;
 }
 return state.messagerDraft||(state.messager?.tasks||[]).find(t=>t.id===state.pendingStartPresetId)||null;
}

function updateStartMessagerModal(){
 if(!modal.open||!modal.querySelector('[data-action="confirm-start-messager"]'))return;
 const saveCb=modal.querySelector('#messager-save-before-start');
 const ignoreCb=modal.querySelector('#messager-ignore-windows');
 const wasFocusSave=Boolean(saveCb&&document.activeElement===saveCb);
 const wasFocusIgnore=Boolean(ignoreCb&&document.activeElement===ignoreCb);
 const saveChecked=saveCb?Boolean(saveCb.checked):true;
 const ignoreChecked=ignoreCb?Boolean(ignoreCb.checked):null;
 const src=resolveStartModalSource();
 if(!src)return;
 modal.innerHTML=messagerStartModalHtml(src,state.pendingStartTodaySent||0,Boolean(state.pendingStartIsPreset),{
  ...messagerClockContext(),
  draftDirty:Boolean(state.pendingStartFromDirty),
  saveChecked,
  ignoreWindowsChecked:ignoreChecked,
 });
 if(wasFocusSave)modal.querySelector('#messager-save-before-start')?.focus({preventScroll:true});
 else if(wasFocusIgnore)modal.querySelector('#messager-ignore-windows')?.focus({preventScroll:true});
}

function messagerStartModalHtml(src,todaySent=0,isPreset=false,{zone='Asia/Hong_Kong',nowMs=Date.now(),draftDirty=false,saveChecked=true,ignoreWindowsChecked=null}={}){
 const batch=Number(src.batch_size||10),total=Number(src.total_count||0);
 const needRest=batch>1&&batch<total;
 const restPart=needRest?`；批间休息 ${src.rest_min_seconds}–${src.rest_max_seconds} 秒`:'';
 const wins=src.windows_enabled&&Array.isArray(src.windows)&&src.windows.length?src.windows:[];
 const winSum=wins.reduce((acc,w)=>acc+(Number(w?.count)||0),0);
 const imm=Math.max(0,total-winSum);
 const winStatus=wins.length?inspectWindowStatusForNow(wins,zone,nowMs):null;
 const ignChecked=ignoreWindowsChecked!==null?Boolean(ignoreWindowsChecked):Boolean(winStatus?.ended?.length);
 const effectiveWins=ignChecked?[]:wins;
 const winDesc=effectiveWins.length
  ?`；指定时段：${effectiveWins.map(w=>`${w.daily_enabled?'每日 ':''}${w.start_time}–${w.end_time}（${w.count} 条）`).join('、')}${imm>0?`（余 ${imm} 条立即发送）`:''}`
  :(wins.length&&ignChecked?'；本次忽略时间段限制，按分批间隔立即发送全部':'');
 const rateLimitPart=(src.max_per_minute_enabled!==undefined?src.max_per_minute_enabled:Number(src.max_per_minute||0)>0)&&Number(src.max_per_minute||0)>0
  ?`；每分钟限速 ≤${Number(src.max_per_minute)} 条/60秒`:'';
 const delDesc=src.delete_after_enabled?`；每条发出约 ${src.delete_after_seconds} 秒后核对本人消息 ID 与原文自动撤回`:'';
 const modeDesc=`按句间 ${src.interval_min_seconds}–${src.interval_max_seconds} 秒分批发送（每批 ${batch} 条）共 ${total} 条${restPart}${rateLimitPart}${winDesc}${delDesc}`;
 const cfLabel=String(src.corpus_file_name||src.corpus_file||'').trim();
 const hasCf=Boolean(String(src.corpus_file||'').trim());
 const cfEntry=hasCf?(state.messager?.corpus_files||[]).find(f=>String(f.id)===String(src.corpus_file)):null;
 const msgCount=hasCf?Number(cfEntry?.line_count??src.corpus_file_count??0):(Array.isArray(src.messages)?src.messages.length:parseMessagerMessages(src.messagesText).length);
 const poolText=hasCf?`语料 TXT「${esc(cfEntry?.name||cfLabel)}」共 ${msgCount} 条`:`共 ${msgCount} 条`;
 const heading=isPreset?`确认运行预设「${esc(src.name||src.title||src.chat)}」？`:'确认启动群聊定量发言？';
 const blockedAllEnded=Boolean(wins.length&&winStatus?.allEnded&&imm===0&&!ignChecked);
 const winBypassHtml=wins.length
  ?(winStatus.ended.length
   ?`<div class="dialog-error">提示：今日已有 ${winStatus.ended.length} 个时间段（${esc(winStatus.ended.map(w=>`${w.start_time}–${w.end_time}`).join('、'))}）已过结束时间（涉及 ${winStatus.endedCountSum} 条）${winStatus.allEnded?'，当前已无法按设定时间段启动。':'，未勾选下方选项时将跳过已过时段。'}</div><label class="check-label"><input type="checkbox" id="messager-ignore-windows" ${ignChecked?'checked':''}>忽略今日已过时间段限制，按分批间隔立即发送全部 ${total} 条（不改动预设的每日定时配置）</label>`
   :`<label class="check-label"><input type="checkbox" id="messager-ignore-windows" ${ignChecked?'checked':''}>跳过时间段等待，本次按分批间隔立即发送全部 ${total} 条</label>`)
  :'';
 const dirtySaveHtml=draftDirty
  ?`<label class="check-label"><input type="checkbox" id="messager-save-before-start" ${saveChecked?'checked':''}>启动前同步保存当前修改到预设（取消勾选则不保存，仅按当前表单临时运行）</label>`
  :'';
 const etaSrc=ignChecked?{...src,windows_enabled:false,windows:[]}:src;
 const etaNow=estimateMessagerCompletion(etaSrc,{nowMs,zone,startMsOverride:nowMs});
 const etaDesc=`预计总耗时约 ${formatDuration(etaNow.totalSeconds)}${etaNow.clockText?`（若现在启动预计 ${etaNow.clockText} 完成）`:''}`;
 const stopTimeVal=src.stop_time_enabled===false?'':String(src.stop_time||src.reservation?.stop_time||'').trim();
 const stopRow=stopTimeVal?`<p><strong>最晚停止</strong>：<span class="mono">${esc(stopTimeVal)}</span>（到达后自动停止发送，已发消息仍按设置撤回）</p>`:'';
 const startErrHtml=blockedAllEnded
  ?'<div id="messager-start-modal-err" class="dialog-error" role="alert">今日设定的全部时间段均已结束，请勾选上方「忽略今日已过时间段限制」后再启动，或返回调整时间段。</div>'
  :'<div id="messager-start-modal-err" class="dialog-error" role="alert" hidden></div>';
 return `<h2>${heading}</h2><p class="muted">本任务将按预设分批节奏向群聊发送自定义内容。</p><div class="plan-list"><p><strong>发送账号</strong>：${esc(src.account)}</p><p><strong>目标群聊</strong>：${esc(src.title||src.chat)}${src.topic?` · 话题「${esc(src.topic)}」`:''}</p><p><strong>发送计划</strong>：${esc(modeDesc)}</p>${stopRow}<p><strong>预计完成</strong>：${esc(etaDesc)}</p><p><strong>今日已发</strong>：${todaySent} 条 · <strong>候选语料</strong>：${poolText}（${src.order==='sequential'?'按顺序循环':'随机洗牌 · 相邻不重复'}）</p></div>${winBypassHtml}${dirtySaveHtml}${startErrHtml}<div class="evidence-block draft-warning"><div class="eyebrow">Telegram 官方风控与慢速适配</div><p class="small-note">句间基础间隔 ≥3 秒；发送前后自动备份并无损恢复原会话草稿；遇群聊慢速模式会自动等待冷却后继续，遇每日签到自动避让或续接，若触发 Telegram 官方 FROZEN / PEER_FLOOD / 连续或长时 FLOOD_WAIT / 禁言则安全熔断。</p></div><div class="dialog-actions">${button('close-modal','返回检查')}${button('confirm-start-messager','确认启动',{primary:true,iconName:'play',disabled:blockedAllEnded})}</div>`;
}

function isSafeHttpUrl(raw){
 try{
  const u=new URL(String(raw||'').trim());
  return u.protocol==='http:'||u.protocol==='https:';
 }catch{return false;}
}

function buildRemoteMobileUrl(rawUrl,includeToken,token){
 const clean=String(rawUrl||'').trim().split('#')[0];
 if(!isSafeHttpUrl(clean))return '';
 if(includeToken&&token)return `${clean}#token=${encodeURIComponent(token)}`;
 return clean;
}

function isLoopbackUrlOrOrigin(raw){
 return /^https?:\/\/(127\.0\.0\.1|localhost|\[::1\])([:/]|$)/i.test(String(raw||'').trim());
}

function remotePreviewHref(baseUrl,includeTok,token){
 const safeBase=isSafeHttpUrl(baseUrl)?String(baseUrl).trim().split('#')[0]:'';
 if(!safeBase)return '';
 try{
  const parsed=new URL(safeBase);
  if(includeTok&&token&&parsed.origin!==location.origin){
   return buildRemoteMobileUrl(safeBase,true,token)||safeBase;
  }
 }catch{}
 return safeBase;
}

function remoteMobileModalHtml(info){
 const rawUrls=Array.isArray(info?.suggested_urls)?info.suggested_urls:[];
 const urls=[...rawUrls];
 if(!isLoopbackUrlOrOrigin(location.origin)){
  const extSelf=`${location.origin}/m`;
  if(!urls.includes(extSelf))urls.unshift(extSelf);
 }
 const pNum=Number(info?.port||8577);
 const nativeUrlSet=new Set([`http://127.0.0.1:${pNum}/m`,`http://[::1]:${pNum}/m`,`${location.origin}/m`]);
 (Array.isArray(info?.lan_ips)?info.lan_ips:[]).forEach(ip=>{
  const h=String(ip).includes(':')?`[${ip}]`:String(ip);
  nativeUrlSet.add(`http://${h}:${pNum}/m`);
 });
 if(info?.public_url){
  const existingIdx=urls.indexOf(info.public_url);
  if(existingIdx>0)urls.splice(existingIdx,1);
  if(!urls.includes(info.public_url))urls.unshift(info.public_url);
 }
 if(!urls.length)urls.push(`${location.origin}/m`);
 const preferred=urls.find(u=>!isLoopbackUrlOrOrigin(u))||urls[0];
 const savedTok=getSavedToken();
 const canAttachToken=Boolean(savedTok);
 const includeToken=canAttachToken;
 const initUrl=buildRemoteMobileUrl(preferred,includeToken,savedTok);
 const initPreviewHref=remotePreviewHref(preferred,includeToken,savedTok);
 const accessedExternally=Boolean(info?.via_external_host||!isLoopbackUrlOrOrigin(location.origin));
 const showLoopbackSetup=Boolean(info?.is_loopback&&!accessedExternally);
 const systemdCmd='编辑 /etc/telegram-checkin.env 设置 CHECKIN_GUI_HOST=0.0.0.0 与 CHECKIN_GUI_TOKEN 后执行：sudo systemctl restart telegram-checkin';
 const portNum=esc(info?.port||8577);
 const loopbackWarn=showLoopbackSetup
  ?`<div class="evidence-block draft-warning"><div class="eyebrow">仅监听本机提示</div><p class="small-note">当前 Web 控制台仅监听本机 <code>${esc(info.host||'127.0.0.1')}:${portNum}</code>，手机直接扫码会触发 <code>net::ERR_CONNECTION_REFUSED</code>（无法连接）。</p>${info?.env_locked_host
   ?(info?.is_systemd
    ?`<p class="small-note">${esc(systemdCmd)}</p><div class="actions"><button type="button" class="small" data-action="copy-text" data-copy="sudo systemctl restart telegram-checkin">${icon('copy')}<span>复制重启命令</span></button></div>`
    :`<p class="small-note">当前由启动环境变量 <code>CHECKIN_GUI_HOST</code> 锁定本机监听，请在启动脚本或系统环境变量中改为 <code>0.0.0.0</code> 并设置 <code>CHECKIN_GUI_TOKEN</code> 后重启。</p>`)
   :`<form id="remote-access-enable-form" style="display:grid;gap:8px;margin-top:8px">
    <div style="display:flex;gap:8px;flex-wrap:wrap">
     <label class="field" style="flex:1 1 130px;margin:0"><span>监听地址</span><input name="host" class="mono" value="0.0.0.0" placeholder="0.0.0.0"></label>
     <label class="field" style="flex:2 1 190px;margin:0"><span>访问令牌 gui_token（${info?.token_required?'留空保留现有令牌':'留空自动生成并保存'}）</span><input name="token" class="mono" type="password" autocomplete="new-password" placeholder="${info?.token_required?'已配置，留空保持不变':'推荐留空自动生成随机安全令牌'}"></label>
    </div>
    <div id="remote-access-err" class="dialog-error" role="alert" hidden></div>
    <div class="actions"><button type="submit" class="primary small">${icon('globe')}<span>一键开启局域网访问并重启</span></button></div>
   </form>`}</div>`
  :`<div class="evidence-block"><div class="eyebrow">安卓端 / 云服务器无法访问（ERR_CONNECTION_REFUSED）排查清单</div><p class="small-note">1. <strong>云服务器（腾讯云 / 阿里云等）必看</strong>：云主机网卡通常只展示 <code>10.x / 172.x</code> VPC 内网 IP，外网手机扫码必须改为<strong>公网 IP 或域名</strong>（可点击下方「探测公网 IP」一键填入并保存为默认地址），并在云控制台安全组 / 防火墙放行 <code>${portNum}/tcp</code>。<br>2. 检查服务器系统防火墙（Windows 防火墙 / Linux <code>ufw</code> / <code>firewalld</code>）放行端口 <code>${portNum}</code>；若云端开启 Clash 等代理，请使用「系统代理」而非 TUN 全局路由以免劫持入站回包。<br>3. 若手机开启 Clash/VPN 等代理，请关闭代理或将目标 IP 加入绕过列表。</p></div>`;
 const tokMissingTip=(info?.token_required&&!savedTok)
  ?'<p class="small-note">服务端已开启访问令牌校验，请先在右上角锁图标校验令牌后，即可勾选免密二维码扫码登录。</p>'
  :'';
 return `<h2>手机遥控 · 移动端控制台</h2>
  <p class="muted">手机浏览器打开下方链接即可远程控制签到与群聊发言（无需安装 App，支持日/夜主题同步）。</p>
  ${loopbackWarn}
  <div class="remote-qr-box">
   <div id="remote-qr-frame" class="qr-frame">${qrSvgMarkup(initUrl)}</div>
   <div class="remote-qr-info">
    ${urls.length>1?`<label class="field"><span>快速选择本机地址</span><select id="remote-url-select">${urls.map(u=>`<option value="${esc(u)}"${u===preferred?' selected':''}${info?.public_url&&u===info.public_url&&!nativeUrlSet.has(u)?' data-custom="1"':''}>${esc(u)}</option>`).join('')}</select></label>`:''}
    <label class="field"><span>手机访问地址（云服务器请填公网 IP 或域名）</span><input id="remote-url-input" class="mono" type="url" value="${esc(preferred)}"></label>
    <div class="actions">
     ${button('detect-remote-public-ip','探测公网 IP',{kind:'small',iconName:'globe'})}
     ${button('save-remote-public-url','保存为默认地址',{kind:'small'})}
    </div>
    ${(info?.token_required||canAttachToken)?`<label class="check-label"><input id="remote-include-token" type="checkbox" ${includeToken?'checked':''} ${canAttachToken?'':'disabled'}>二维码附带当前访问令牌（使用 <code>#token=</code> 本地片段，扫码免手输）</label>`:''}
    ${tokMissingTip}
    <p class="small-note">实际编码地址：<code id="remote-final-url" class="mono">${esc(initUrl)}</code></p>
   </div>
  </div>
  <div class="dialog-actions">
   <button type="button" id="remote-copy-btn" data-action="copy-text" data-copy="${esc(initUrl)}" ${initUrl?'':'disabled'}>${icon('copy')}<span>复制完整链接</span></button>
   <a id="remote-open-link" class="btn-link" href="${esc(initPreviewHref||'#')}" target="_blank" rel="noopener noreferrer" ${initPreviewHref?'':'aria-disabled="true"'}>在当前设备预览 /m</a>
   <button type="button" class="primary" data-action="close-modal">关闭</button>
  </div>`;
}

function updateRemoteMobileModal(){
 const frame=modal.querySelector('#remote-qr-frame');
 if(!frame)return;
 const baseUrl=modal.querySelector('#remote-url-input')?.value||'';
 const includeTok=Boolean(modal.querySelector('#remote-include-token')?.checked);
 const tok=getSavedToken();
 const finalUrl=buildRemoteMobileUrl(baseUrl,includeTok,tok);
 frame.innerHTML=finalUrl?qrSvgMarkup(finalUrl):'<div class="qr-placeholder">请输入以 http:// 或 https:// 开头的有效访问地址以生成二维码。</div>';
 const codeEl=modal.querySelector('#remote-final-url');
 if(codeEl)codeEl.textContent=finalUrl||'—';
 const copyBtn=modal.querySelector('#remote-copy-btn');
 if(copyBtn){copyBtn.dataset.copy=finalUrl;copyBtn.disabled=!finalUrl;}
 const openLink=modal.querySelector('#remote-open-link');
 if(openLink){
  const href=remotePreviewHref(baseUrl,includeTok,tok);
  openLink.href=href||'#';
  if(href)openLink.removeAttribute('aria-disabled');else openLink.setAttribute('aria-disabled','true');
 }
}

async function onAction(el){
 if(el.dataset.action==='set-theme'){
  const nextTheme=el.dataset.themeValue==='dark'?'dark':'light';
  setTheme(nextTheme);
  return;
 }
 if(el.dataset.action==='open-remote-mobile'){
  const ep=authEpoch;
  const info=await api('/api/remote-info');
  if(ep!==authEpoch||state.authBlockedMsg)return;
  showModal(remoteMobileModalHtml(info),'手机遥控');
  return;
 }
 if(el.dataset.action==='detect-remote-public-ip'){
  const origHtml=el.innerHTML;
  el.disabled=true;
  el.textContent='探测中…';
  try{
   const res=await api('/api/remote-info/public-ip');
   const inp=modal.querySelector('#remote-url-input');
   if(inp&&res.mobile_url){
    inp.value=res.mobile_url;
    updateRemoteMobileModal();
   }
   notify(`已填入公网访问地址：${res.mobile_url}（可点击「保存为默认地址」持久化）`);
  }catch(err){
   notify(err.message,true);
  }finally{
   if(el.isConnected){el.disabled=false;el.innerHTML=origHtml;}
  }
  return;
 }
 if(el.dataset.action==='save-remote-public-url'){
  const inp=modal.querySelector('#remote-url-input');
  let rawUrl=String(inp?.value||'').trim();
  if(rawUrl&&!isSafeHttpUrl(rawUrl)){
   notify('请先输入以 http:// 或 https:// 开头的有效访问地址',true);
   return;
  }
  if(rawUrl){
   try{
    const parsed=new URL(rawUrl);
    parsed.hash='';
    parsed.search='';
    rawUrl=parsed.toString().replace(/\/+$/,'');
   }catch{}
  }
  const origHtml=el.innerHTML;
  el.disabled=true;
  el.textContent='保存中…';
  try{
   const res=await api('/api/remote-access',{public_url:rawUrl,generate_token:false,restart:false});
   if(res.revision){
    state.revision=res.revision;
    if(state.automation)state.automation.revision=res.revision;
   }
   for(const targetCfg of [state.cfg,state.draft]){
    if(!targetCfg)continue;
    if(res.gui_public_url)targetCfg.gui_public_url=res.gui_public_url;
    else delete targetCfg.gui_public_url;
    if(res.gui_port)targetCfg.gui_port=res.gui_port;
   }
   if(inp){
    const nextUrl=res.gui_public_url||rawUrl;
    inp.value=nextUrl;
    const sel=modal.querySelector('#remote-url-select');
    if(sel){
     const prevCustom=[...sel.options].filter(o=>o.dataset.custom==='1');
     prevCustom.forEach(o=>o.remove());
     if(nextUrl){
      let match=[...sel.options].find(o=>o.value===nextUrl);
      if(!match){
       match=document.createElement('option');
       match.value=nextUrl;match.textContent=nextUrl;match.dataset.custom='1';
       sel.appendChild(match);
      }
      sel.value=nextUrl;
     }else if(sel.options.length){
      sel.selectedIndex=0;
      inp.value=sel.value;
     }
    }
    if(!inp.value&&!sel){
     inp.value=`${location.origin}/m`;
    }
    updateRemoteMobileModal();
   }
   notify(rawUrl?'已保存为默认手机访问地址':'已清除默认手机访问地址');
  }catch(err){
   notify(err.message,true);
  }finally{
   if(el.isConnected){el.disabled=false;el.innerHTML=origHtml;}
  }
  return;
 }
 if(el.dataset.action==='copy-text'){
  const text=String(el.dataset.copy||'');
  if(!text)return;
  const ok=await copyToClipboard(text);
  const hasSecret=/[#?&]token=/i.test(text);
  notify(ok?(hasSecret?'已复制含访问令牌的遥控链接到剪贴板':`已复制到剪贴板：${text}`):(hasSecret?'自动复制失败，请从文本框手动复制链接':`请手动复制：${text}`),!ok);
  return;
 }
 if(el.dataset.action==='go-dirty'){
  const target=state.dirty?'accounts':state.automationDirty?'automation':isMessagerDirty()?'messager':'overview';
  await navigate(target);
  main.querySelector(target==='messager'?'[data-action="save-messager-preset"], .page-heading':'.save-bar, .page-heading')?.scrollIntoView({behavior:'auto',block:'nearest'});
  return;
 }
 if(el.dataset.action==='go-logs')return navigate('logs');
 if(el.dataset.action==='go-messager'){
  if(el.dataset.id)state.pendingMessagerPresetId=el.dataset.id;
  if(state.page==='messager'){await loadMessager(false);render();return;}
  return navigate('messager');
 }
 if(el.dataset.action==='dismiss-messager-banner'){const issueKey=el.dataset.issueKey||'';const m=state.status?.messager;state.dismissedJobKey=issueKey||(m?`messager-issue:${m.status}:${m.run_id||''}`:'');banner();return;}
 if(el.dataset.action==='dismiss-banner'){state.dismissedJobKey=bannerKeyOf(state.status);banner();return;}
 if(el.dataset.action==='go-automation')return navigate('automation');
 if(el.dataset.action==='messager-open-auth-modal'){
  const hadAuth=Boolean(state.messager?.auth);
  if(!hadAuth)await loadMessager(false);
  state.messagerAuthOpen=true;
  state.messagerAuthErr='';
  const busy=Boolean(state.status?.busy&&!state.status?.scanning);
  const modalHtml=messagerAuthModalHtml(state.messager,{closeAction:'close-modal',busy,syncing:Boolean(state.messagerAuthSyncing),detectingAcc:state.messagerAuthDetecting||''});
  state._lastAuthModalHtml=modalHtml;
  showModal(modalHtml,'自动发言账号授权管理',{keepAuth:true});
  if(hadAuth){
   loadMessager(false).then(()=>{if(modal.open&&state.messagerAuthOpen)renderMessagerAuthBarOnly();}).catch(()=>{});
  }
  return;
 }
 if(el.dataset.action==='messager-copy-uid'){
  const uid=String(el.dataset.uid||'').trim();
  if(!uid)return;
  const ok=await copyToClipboard(uid);
  notify(ok?`已复制 Telegram UID：${uid}`:`无法写入剪贴板，请手动复制 UID：${uid}`,!ok);
  return;
 }
 if(el.dataset.action==='messager-detect-uid'){
  const acc=String(el.dataset.account||state.messagerDraft?.account||'').trim();
  if(!acc)throw new Error('请先选择要识别 UID 的账号');
  if(state.messagerAuthDetecting)throw new Error(`正在识别账号「${state.messagerAuthDetecting}」的 UID，请稍候`);
  const ep=authEpoch;
  state.messagerAuthDetecting=acc;
  state.messagerAuthErr='';
  renderMessagerAuthBarOnly();
  try{
   const res=await api('/api/messager/auth/detect_uid',{account:acc}, {timeoutMs:75000});
   if(ep!==authEpoch||state.authBlockedMsg)return;
   ++reqSeq.messager;
   if(res.auth){if(!state.messager)state.messager={};state.messager.auth=res.auth;}
   notify(`已识别账号「${acc}」真实 UID：${res.uid}`);
  }catch(err){
   if(ep!==authEpoch||state.authBlockedMsg)return;
   state.messagerAuthErr=err.message;
   if(!modal.open)notify(err.message,true);
  }finally{
   if(state.messagerAuthDetecting===acc)state.messagerAuthDetecting='';
   if(ep===authEpoch&&!state.authBlockedMsg){
    renderMessagerAuthBarOnly();
    if(state.page==='messager'&&!modal.open){
     const aeNow=document.activeElement;
     if(!(aeNow&&main.contains(aeNow)&&aeNow.matches('input,textarea,select')))render();
    }
   }
  }
  return;
 }
 if(el.dataset.action==='messager-sync-auth'){
  state.messagerAuthSyncing=true;
  state.messagerAuthErr='';
  renderMessagerAuthBarOnly();
  try{
   const res=await api('/api/messager/auth/sync',{});
   ++reqSeq.messager;
   if(res.auth){if(!state.messager)state.messager={};state.messager.auth=res.auth;}
   const sr=res.sync||{};
   if(sr.ok)notify(sr.updated?`已同步最新吊销清单（seq ${sr.seq}）`:`离线吊销清单已是最新（seq ${sr.seq}）`);
   else notify(`在线同步未成功，已保留本地缓存：${sr.error||'网络暂不可用'}`,true);
  }catch(err){
   state.messagerAuthErr=err.message;
   if(!modal.open)notify(err.message,true);
  }finally{
   state.messagerAuthSyncing=false;
   renderMessagerAuthBarOnly();
  }
  return;
 }
 if(el.dataset.action==='messager-remove-auth'){
  const jti=String(el.dataset.jti||'').trim();
  if(!jti)return;
  try{
   const res=await api('/api/messager/auth/remove',{jti});
   ++reqSeq.messager;
   if(res.auth){if(!state.messager)state.messager={};state.messager.auth=res.auth;}
   state.messagerAuthErr='';
   renderMessagerAuthBarOnly();
   if(state.page==='messager'&&!modal.open)render();
   notify(`已移除授权码 ${jti}`);
  }catch(err){
   state.messagerAuthErr=err.message;
   renderMessagerAuthBarOnly();
   if(!modal.open)notify(err.message,true);
  }
  return;
 }
 if(el.dataset.action==='messager-load-topics'){await loadMessagerTopics(true);return;}
 if(el.dataset.action==='messager-probe-target'){
  const draft=state.messagerDraft;
  if(!draft?.account||!String(draft.chat||'').trim())throw new Error('请先选择账号并填写目标群聊 ID 或 @用户名');
  const ep=authEpoch;
  const probeReq=++state.messagerProbeReq;
  const probeAcc=draft.account,probeChat=String(draft.chat).trim().replace(/^#/,'');
  state.messagerProbe={loading:true,result:null,error:''};
  renderMessagerProbeOnly();syncMessagerPrecheck();
  try{
   const result=await api('/api/messager/probe',{account:probeAcc,chat:probeChat,title:draft.title||'',folder:draft.folder||'',is_forum:Boolean(draft.is_forum),topic:draft.topic||'',topic_id:draft.topic_id||''},{allowSoftFail:true,timeoutMs:100000});
   if(ep!==authEpoch||state.authBlockedMsg||probeReq!==state.messagerProbeReq||state.messagerDraft?.account!==probeAcc||String(state.messagerDraft?.chat||'').trim().replace(/^#/,'')!==probeChat)return;
   state.messagerProbe={loading:false,result,error:''};
   if(result?.uid||result?.auth){loadMessager(false).then(()=>{if(ep===authEpoch&&state.page==='messager')renderMessagerAuthBarOnly();}).catch(()=>{});}
  }catch(err){
   if(ep!==authEpoch||state.authBlockedMsg||probeReq!==state.messagerProbeReq)return;
   state.messagerProbe={loading:false,result:null,error:err.message};
  }finally{
   if(ep===authEpoch&&!state.authBlockedMsg&&probeReq===state.messagerProbeReq){renderMessagerProbeOnly();syncMessagerPrecheck();}
  }
  return;
 }
 if(el.dataset.action==='messager-auto-name'){
  const draft=state.messagerDraft;if(!draft)return;
  const nextName=suggestMessagerName(draft);
  draft.name=nextName;
  const input=main.querySelector('#messager-name');
  if(input)input.value=nextName;
  syncMessagerPrecheck();
  notify(`已生成方案名称：${nextName}`);
  return;
 }
 if(el.dataset.action==='messager-generate-corpus'||el.dataset.action==='messager-refresh-corpus'||el.dataset.action==='messager-expand-to-total'){
  const draft=state.messagerDraft;if(!draft)return;
  if(!hasAvailableLocalCorpus(state.messager)){
   notify('当前未配置本地私有语料库（data/local-corpus.json），请手动输入或导入 .txt',true);
   return;
  }
  const isRefresh=el.dataset.action==='messager-refresh-corpus';
  const isExpand=el.dataset.action==='messager-expand-to-total';
  const catEl=main.querySelector('#messager-corpus-category');
  const category=catEl?catEl.value:(draft.corpusCategory||'all');
  draft.corpusCategory=category;
  const maxPool=Number(state.messager?.guardrails?.max_messages_pool)||MESSAGER_MAX_POOL;
  const beforeCount=parseMessagerMessages(draft.messagesText).length;
  const target=isRefresh
   ?Math.max(60,Math.min(maxPool,Math.max(beforeCount,Number(draft.total_count)||60)))
   :Math.max(60,Math.min(maxPool,Number(draft.total_count)||60));
  const res=generateMessagerCorpus(draft.messagesText,target,{category,replaceExisting:isRefresh,maxPool,categorizedBlocks:state.messager.local_corpus.categories});
  draft.messagesText=res.text;
  if(res.multiLineBlocks){
   draft.order='sequential';
   main.querySelectorAll('input[name="messager-order"]').forEach(r=>{r.checked=r.value==='sequential';});
  }
  const ta=main.querySelector('#messager-messages');
  if(ta)ta.value=res.text;
  syncMessagerPrecheck();
  if(isRefresh){
   notify(`已换一批 ${res.count} 条不重复短句语料`);
  }else if(isExpand){
   notify(`已补齐并去重至 ${res.count} 条短句语料`);
  }else{
   const added=res.replacedPlaceholder||res.replacedLegacy?res.count:Math.max(0,res.count-beforeCount);
   notify(res.replacedPlaceholder?`已替换占位内容并生成 ${res.count} 条分类短句语料`:added>0?`已新增 ${added} 条分类短句语料，当前共 ${res.count} 条`:`语料池已包含全部 ${res.count} 条所选语料`);
  }
  return;
 }
 if(el.dataset.action==='messager-split-coherent'){
  const draft=state.messagerDraft;if(!draft)return;
  const maxPool=Number(state.messager?.guardrails?.max_messages_pool)||MESSAGER_MAX_POOL;
  const hardMax=Number(state.messager?.guardrails?.max_message_length)||MESSAGER_MAX_MSG_LEN;
  const res=splitCoherentText(draft.messagesText,{hardMax,maxLines:maxPool});
  if(!res.count){notify('请先在文本框中粘贴或输入一段文字，再点击长文拆句',true);return;}
  draft.messagesText=res.text;
  draft.order='sequential';
  const ta=main.querySelector('#messager-messages');
  if(ta)ta.value=res.text;
  main.querySelectorAll('input[name="messager-order"]').forEach(r=>{r.checked=r.value==='sequential';});
  syncMessagerPrecheck();
  notify(`已按连贯语义拆分为 ${res.count} 条短句，并切换为按列表顺序发送${res.truncated?`（超出 ${maxPool} 条部分已截断）`:''}`);
  return;
 }
 if(el.dataset.action==='messager-clean-corpus'){
  const draft=state.messagerDraft;if(!draft)return;
  const cleaned=cleanMessagerMessages(draft.messagesText);
  draft.messagesText=cleaned.text;
  const ta=main.querySelector('#messager-messages');
  if(ta)ta.value=cleaned.text;
  syncMessagerPrecheck();
  notify(cleaned.removedCount>0?`已移除 ${cleaned.removedCount} 条重复或空行，保留 ${cleaned.afterCount} 条唯一语料`:`当前 ${cleaned.afterCount} 条语料无重复`);
  return;
 }
 if(el.dataset.action==='messager-clear-corpus'){
  const draft=state.messagerDraft;if(!draft)return;
  draft.messagesText='';
  const ta=main.querySelector('#messager-messages');
  if(ta)ta.value='';
  syncMessagerPrecheck();
  notify('已清空发言内容池');
  return;
 }
 if(el.dataset.action==='messager-upload-corpus-files'){main.querySelector('#messager-corpus-files-input')?.click();return;}
 if(el.dataset.action==='messager-corpus-file-manual'&&state.messagerDraft){
  state.messagerDraft.corpus_file='';
  state.messagerDraft.corpus_file_name='';
  state.messagerDraft.corpus_file_count=0;
  render();notify('已切换为手动编写/粘贴发言内容');return;
 }
 if(el.dataset.action==='messager-corpus-file-rename'){
  const fid=String(el.dataset.fileId||state.messagerDraft?.corpus_file||'').trim();
  const entry=(state.messager?.corpus_files||[]).find(f=>String(f.id)===fid);
  if(!entry)throw new Error('找不到该语料 TXT 文件');
  showModal(`<form id="messager-corpus-rename-form">
   <div class="dialog-heading"><h2>重命名语料 TXT</h2>${button('close-modal','关闭',{kind:'dialog-close',iconName:'close'})}</div>
   <p class="muted">修改显示名称，已绑定此语料 TXT 的预设方案将自动同步名称。</p>
   <input type="hidden" name="file_id" value="${esc(entry.id)}">
   <div class="fields"><label class="field span-full"><span>语料名称（1–60 字）</span><input id="rename-corpus-input" name="name" maxlength="60" value="${esc(entry.name||entry.id)}" required></label></div>
   <div class="dialog-actions"><button type="button" data-action="close-modal">取消</button><button type="submit" class="primary">保存名称</button></div>
  </form>`,'重命名语料 TXT');
  return;
 }
 if(el.dataset.action==='messager-corpus-file-delete'){
  const fid=String(el.dataset.fileId||state.messagerDraft?.corpus_file||'').trim();
  const entry=(state.messager?.corpus_files||[]).find(f=>String(f.id)===fid);
  if(!entry)throw new Error('找不到该语料 TXT 文件');
  state.pendingDelete={type:'corpus-file',id:entry.id,name:entry.name||entry.id};
  showModal(`<h2>删除本地语料 TXT？</h2><p class="muted">将从本机移除语料文件「${esc(entry.name||entry.id)}」（${Number(entry.line_count||0)} 条）。若仍有预设或运行任务引用该文件，系统会阻止删除。</p><div class="dialog-actions">${button('close-modal','取消保留')}${button('confirm-delete-corpus-file','确认删除',{kind:'danger'})}</div>`,'删除语料 TXT');
  return;
 }
 if(el.dataset.action==='confirm-delete-corpus-file'){
  const fid=state.pendingDelete?.type==='corpus-file'?state.pendingDelete.id:'';
  if(!fid)throw new Error('删除目标已失效，请重试');
  const res=await api('/api/messager/corpus_files/delete',{id:fid});
  if(state.messager)state.messager.corpus_files=res.corpus_files||[];
  if(state.messagerDraft?.corpus_file===fid){
   state.messagerDraft.corpus_file='';
   state.messagerDraft.corpus_file_name='';
   state.messagerDraft.corpus_file_count=0;
  }
  closeModal();
  await refreshStatus();
  if(state.page==='messager')render();
  notify('已删除本地语料 TXT 文件');
  return;
 }
 if(el.dataset.action==='messager-adjust-step'){
  const slotKey=el.dataset.adjustSlot||'';
  const delta=Number(el.dataset.delta||0);
  const ctx=findAdjustContext(slotKey);
  if(!ctx||!Number.isFinite(delta))return;
  const {runtime,draft}=ctx;
  const sent=Math.max(0,Number(runtime.sent_count||0));
  const maxTotal=Number(state.messager?.guardrails?.max_total_count)||MESSAGER_MAX_TOTAL;
  const maxRem=Math.max(1,maxTotal-sent);
  const cur=Number(draft.remaining_count);
  const baseVal=Number.isInteger(cur)&&cur>=1?cur:Math.max(1,Number(runtime.adjustable_remaining||1));
  const next=Math.max(1,Math.min(maxRem,baseVal+delta));
  draft.remaining_count=next;
  draft.dirty=true;
  const box=el.closest('.messager-adjust-box');
  const inp=box?.querySelector('[data-adjust-field="remaining_count"]');
  if(inp)inp.value=String(next);
  syncMessagerAdjustBoxDom(box,draft,runtime);
  return;
 }
 if(el.dataset.action==='reset-messager-adjust'){
  const slotKey=el.dataset.adjustSlot||'';
  if(slotKey)delete state.messagerAdjustDrafts[slotKey];
  renderMessagerRuntimeCard();
  notify('已重置为当前任务参数');
  return;
 }
 if(el.dataset.action==='apply-messager-adjust'||el.dataset.action==='apply-resume-messager-adjust'){
  const resumeAfter=el.dataset.action==='apply-resume-messager-adjust';
  const slotKey=el.dataset.adjustSlot||'';
  const ctx=findAdjustContext(slotKey);
  if(!ctx)throw new Error('找不到目标发言任务槽，可能已结束或被停止');
  const {runtime,draft}=ctx;
  const maxTotal=Number(state.messager?.guardrails?.max_total_count)||MESSAGER_MAX_TOTAL;
  const check=validateMessagerAdjustDraft(draft,runtime,maxTotal);
  if(!check.ok)throw new Error(check.error);
  const body={
   ...messagerReqScope(el),
   remaining_count:Number(draft.remaining_count),
   batch_size:Number(draft.batch_size),
   interval_min_seconds:Number(draft.interval_min_seconds),
   interval_max_seconds:Number(draft.interval_max_seconds),
   rest_min_seconds:Number(draft.rest_min_seconds),
   rest_max_seconds:Number(draft.rest_max_seconds),
   delete_after_enabled:Boolean(draft.delete_after_enabled),
   ...(draft.delete_after_enabled?{delete_after_seconds:Number(draft.delete_after_seconds)}:{}),
   max_per_minute:draft.max_per_minute_enabled?Math.floor(Number(draft.max_per_minute)||0):0,
   stop_time:normalizeHmTime(draft.stop_time||''),
   show_browser:Boolean(draft.show_browser),
   resume:resumeAfter,
  };
  const origCf=String(runtime.corpus_file??runtime.task?.corpus_file??'').trim();
  const reqCf=String(draft.corpus_file||'').trim();
  if(reqCf!==origCf)body.corpus_file=reqCf;
  await api('/api/messager/adjust',body);
  delete state.messagerAdjustDrafts[slotKey];
  await Promise.all([refreshStatus(),loadMessager(false)]);
  if(state.page==='messager')render();
  else if(state.page==='overview')syncOverviewMessager();
  notify(resumeAfter?'已保存调整并继续发言任务':'已更新暂停任务的剩余发送参数');
  return;
 }
 if(el.dataset.action==='dismiss-messager-run'){
  const scope=messagerReqScope(el);
  await api('/api/messager/dismiss',scope);
  await Promise.all([refreshStatus(),...(state.page==='messager'?[loadMessager(false)]:[])]);
  if(state.page==='messager')render();
  else if(state.page==='overview')syncOverviewMessager();
  notify(Object.keys(scope).length?'已关闭该任务执行状态卡':'已清除所有已结束发言记录');
  return;
 }
 if(el.dataset.action==='messager-import-txt'){main.querySelector('#messager-txt-file')?.click();return;}
 if(el.dataset.action==='messager-add-window'){
  const draft=state.messagerDraft;if(!draft)return;
  draft.windows??=[];
  const maxWin=Number(state.messager?.guardrails?.max_windows)||MESSAGER_MAX_WINDOWS;
  if(draft.windows.length>=maxWin)throw new Error(`最多允许配置 ${maxWin} 个时间段`);
  const sch=resolveCheckinSchedule(state.messager,state.cfg||state.draft,state.status);
  draft.windows.push(nextWindowSuggestion(draft.windows,draft.total_count,sch));
  state.openPicker=null;
  renderMessagerWindowsOnly();
  return;
 }
 if(el.dataset.action==='messager-remove-window'){
  const draft=state.messagerDraft;if(!draft||!Array.isArray(draft.windows)||draft.windows.length<=1)return;
  const idx=Number(el.dataset.winIndex);
  if(Number.isInteger(idx)&&idx>=0&&idx<draft.windows.length){
   draft.windows.splice(idx,1);
   state.openPicker=null;
   renderMessagerWindowsOnly();
  }
  return;
 }
 if(el.dataset.action==='messager-sync-total'){
  const draft=state.messagerDraft;if(!draft)return;
  const risk=evaluateMessagerRisk(draft,state.messager,state.cfg||state.draft,state.status);
  if(risk.windowSum>=1&&risk.windowSum<=risk.maxTotal){
   draft.total_count=risk.windowSum;
   const totalEl=main.querySelector('#messager-total');
   if(totalEl)totalEl.value=String(risk.windowSum);
   syncMessagerPrecheck();
   notify(`已将计划总发送条数同步为 ${risk.windowSum} 条`);
  }
  return;
 }
 if(el.dataset.action==='messager-interval-preset'){
  const lo=Number(el.dataset.lo),hi=Number(el.dataset.hi);
  state.messagerDraft.interval_min_seconds=lo;state.messagerDraft.interval_max_seconds=hi;
  const loInput=main.querySelector('#messager-interval-min'),hiInput=main.querySelector('#messager-interval-max');
  if(loInput)loInput.value=String(lo);
  if(hiInput)hiInput.value=String(hi);
  syncMessagerPrecheck();
  return;
 }
 if(el.dataset.action==='messager-rest-preset'){
  const lo=Number(el.dataset.lo),hi=Number(el.dataset.hi);
  state.messagerDraft.rest_min_seconds=lo;state.messagerDraft.rest_max_seconds=hi;
  const rLo=main.querySelector('#messager-rest-min'),rHi=main.querySelector('#messager-rest-max');
  if(rLo)rLo.value=String(lo);
  if(rHi)rHi.value=String(hi);
  syncMessagerPrecheck();
  return;
 }
 if(el.dataset.action==='messager-delete-preset'){
  const sec=Number(el.dataset.sec);
  state.messagerDraft.delete_after_seconds=sec;
  const input=main.querySelector('#messager-delete-seconds');
  if(input)input.value=String(sec);
  syncMessagerPrecheck();
  return;
 }
 if(el.dataset.action==='messager-stop-preset'){
  const val=String(el.dataset.time||'23:00');
  state.messagerDraft.stop_time=val;
  const input=main.querySelector('#messager-stop-time');
  if(input)input.value=val;
  if(state.openPicker==='messager-stop')syncTimePickerDom(val,'messager-stop');
  syncMessagerPrecheck();
  return;
 }
 if(el.dataset.action==='messager-mpm-preset'&&state.messagerDraft){
  const val=Math.max(MESSAGER_MIN_MAX_PER_MINUTE,Math.min(MESSAGER_MAX_PER_MINUTE,Number(el.dataset.mpm||1)));
  state.messagerDraft.max_per_minute_enabled=true;
  state.messagerDraft.max_per_minute=val;
  const cb=main.querySelector('#messager-rate-limit-enabled');if(cb)cb.checked=true;
  const body=main.querySelector('[data-messager-rate-limit-body]');if(body)body.hidden=false;
  const inp=main.querySelector('#messager-max-per-minute');if(inp){inp.disabled=false;inp.value=String(val);}
  syncMessagerPrecheck();
  return;
 }
 if(el.dataset.action==='new-messager-draft'){
  const applyNewDraft=()=>{
   const draftNew=createMessagerDraft(state.cfg||state.draft,state.status,null);
   const actSet=new Set((state.status?.messager?.active_accounts||[]).filter(Boolean));
   const allAccs=(state.cfg?.accounts?.length?state.cfg.accounts:state.status?.accounts)||[];
   if(actSet.size&&draftNew.account&&actSet.has(draftNew.account)){
    const idleAcc=allAccs.find(a=>a?.name&&!actSet.has(a.name));
    if(idleAcc){draftNew.account=idleAcc.name;draftNew.chat='';draftNew.title='';draftNew.folder='';draftNew.is_forum=false;draftNew.topic='';draftNew.topic_id='';}
   }
   state.messagerDraft=draftNew;
   resetMessagerTransientContext();
   state.openPicker=null;
   render();notify('已新建空白发言草稿');
  };
  if(isMessagerDirty()){
   state.pendingMessagerSwitch={type:'new'};
   showModal(`<h2>放弃未保存的发言草稿？</h2><p class="muted">当前群聊发言表单存在尚未保存的修改。新建空白草稿将清空当前未保存内容。</p><div class="dialog-actions">${button('close-modal','返回继续编辑')}${button('confirm-messager-switch','放弃修改并新建',{kind:'danger'})}</div>`,'确认放弃草稿');
   return;
  }
  applyNewDraft();
  return;
 }
 if(el.dataset.action==='save-messager-preset'){
  const {item}=await saveCurrentMessagerPreset();
  await refreshStatus();
  if(state.page==='messager')render();
  notify(item.daily_enabled?'已保存并开启每日定时发言方案':item.once_enabled?'已保存并开启单次预约发言方案':'已保存为常用发言预设');
  return;
 }
 if(el.dataset.action==='messager-save-new-preset'){
  await saveCurrentMessagerPreset({asNew:true});
  await refreshStatus();
  if(state.page==='messager')render();
  notify('已另存为新的常用发言方案');
  return;
 }
 if(el.dataset.action==='messager-open-reserve'||el.dataset.action==='messager-preset-reserve'){
  if(!state.messager?.tasks)await loadMessager(false);
  let tasks=[...(state.messager?.tasks||[])];
  let targetId=el.dataset.id||'';
  let autoSavedPreset=false;
  if(!targetId){
   const draft=state.messagerDraft;
   const risk=draft?evaluateMessagerRisk(draft,state.messager,state.cfg||state.draft,state.status):null;
   if(draft?.id&&tasks.some(t=>t.id===draft.id)){
    targetId=draft.id;
   }else if(draft&&risk?.ok){
    const saved=await saveCurrentMessagerPreset();
    targetId=saved.savedId;
    tasks=[...(state.messager?.tasks||[])];
    autoSavedPreset=true;
   }else if(tasks.length){
    targetId=tasks[0].id;
   }else{
    throw new Error('请先填写有效目标群聊与语料，或先保存一个常用发言方案后再预约');
   }
  }
  if(autoSavedPreset){await refreshStatus().catch(()=>{});if(state.page==='messager')render();}
  showModal(messagerReserveModalHtml(tasks,targetId),'预约发言任务');
  return;
 }
 if(el.dataset.action==='reserve-weekdays-preset'){
  const form=modal.querySelector('#messager-reserve-form');
  if(!form)return;
  const daySet=new Set(String(el.dataset.days||'').split(',').filter(Boolean));
  form.querySelectorAll('input[name="weekdays"]').forEach(cb=>{cb.checked=daySet.has(cb.value);});
  updateReserveModalPreview();
  return;
 }
 if(el.dataset.action==='messager-preset-cancel-reserve'){
  const prevTasks=copy(state.messager?.tasks||[]);
  const wasDirty=state.messagerDraft?.id===el.dataset.id&&isMessagerDraftDirty(state.messagerDraft,prevTasks);
  const res=await api('/api/messager/reserve',{preset_id:el.dataset.id,action:'cancel',...(el.dataset.winId?{window_id:el.dataset.winId}:{})});
  state.messager=res;
  if(state.messagerDraft?.id===el.dataset.id&&res.reserved_task){
   if(wasDirty)syncMessagerDraftScheduleOnly(res.reserved_task,{windowId:el.dataset.winId||''});
   else state.messagerDraft=createMessagerDraft(state.cfg||state.draft,state.status,res.reserved_task);
  }
  await refreshStatus();
  if(state.page==='messager')render();
  notify('已取消该方案的定时预约');
  return;
 }
 if(el.dataset.action==='messager-preset-rename'){
  const item=(state.messager?.tasks||[]).find(t=>t.id===el.dataset.id);
  if(!item)throw new Error('找不到该预设');
  showModal(messagerRenameModalHtml(item),'重命名发言方案');
  return;
 }
 if(el.dataset.action==='toggle-messager-checkin'){
  const list=copy(state.messager?.tasks||[]);
  const target=list.find(t=>t.id===el.dataset.id);
  if(!target)throw new Error('找不到该预设');
  target.join_checkin=!target.join_checkin;
  const res=await api('/api/messager/tasks',{tasks:list});
  state.messager=res;
  if(state.messagerDraft?.id===target.id)state.messagerDraft.join_checkin=target.join_checkin;
  await refreshStatus();
  render();
  notify(target.join_checkin?'已加入签到任务（将在签到工作台显示并随签到自动接续）':'已移出签到任务');
  return;
 }
 if(el.dataset.action==='toggle-messager-daily'){
  const list=copy(state.messager?.tasks||[]);
  const target=list.find(t=>t.id===el.dataset.id);
  if(!target)throw new Error('找不到该预设');
  const wins=Array.isArray(target.windows)&&target.windows.length?target.windows:null;
  const isCurrentlyDaily=wins?wins.some(w=>w.schedule_mode==='daily'||w.daily_enabled):Boolean(target.daily_enabled);
  const nextDaily=!isCurrentlyDaily;
  if(wins)wins.forEach(w=>{
   w.daily_enabled=nextDaily;
   w.once_enabled=false;
   w.schedule_mode=nextDaily?'daily':'manual';
   delete w.once_anchor_date;
  });
  target.daily_enabled=nextDaily;
  target.once_enabled=false;
  const res=await api('/api/messager/tasks',{tasks:list});
  state.messager=res;
  if(state.messagerDraft?.id===target.id){
   state.messagerDraft.daily_enabled=nextDaily;
   state.messagerDraft.once_enabled=false;
   if(Array.isArray(state.messagerDraft.windows))state.messagerDraft.windows.forEach(w=>{w.daily_enabled=nextDaily;w.once_enabled=false;w.schedule_mode=nextDaily?'daily':'manual';w.once_anchor_date='';});
  }
  await refreshStatus();
  if(state.page==='messager')render();
  notify(nextDaily?'已开启此方案每日定时时间段自动发送':'已关闭此方案每日定时自动发送');
  return;
 }
 if(el.dataset.action==='load-messager-preset'){
  const item=(state.messager?.tasks||[]).find(t=>t.id===el.dataset.id);
  if(!item)throw new Error('找不到该预设');
  if(isMessagerDirty()){
   state.pendingMessagerSwitch={type:'load',id:item.id};
   showModal(`<h2>放弃未保存修改并载入预设？</h2><p class="muted">当前表单有未保存的编辑。切换载入「${esc(item.name||item.title||item.chat)}」将丢弃当前未保存内容。</p><div class="dialog-actions">${button('close-modal','返回继续编辑')}${button('confirm-messager-switch','放弃修改并载入',{kind:'danger'})}</div>`,'确认切换预设');
   return;
  }
  state.messagerDraft=createMessagerDraft(state.cfg||state.draft,state.status,item);
  resetMessagerTransientContext();state.openPicker=null;
  render();notify('已载入发言预设');
  if(state.messagerDraft.is_forum&&String(state.messagerDraft.chat||'').startsWith('-')&&!state.messagerDraft.topic_id){
   loadMessagerTopics(false).catch(()=>{});
  }
  return;
 }
 if(el.dataset.action==='duplicate-messager-preset'){
  const item=(state.messager?.tasks||[]).find(t=>t.id===el.dataset.id);
  if(!item)throw new Error('找不到该预设');
  if(isMessagerDirty()){
   state.pendingMessagerSwitch={type:'duplicate',id:item.id};
   showModal(`<h2>放弃未保存修改并复制预设？</h2><p class="muted">复制「${esc(item.name||item.title||item.chat)}」后会自动切换载入新副本，当前未保存的表单修改将被丢弃。</p><div class="dialog-actions">${button('close-modal','返回继续编辑')}${button('confirm-messager-switch','放弃修改并复制',{kind:'danger'})}</div>`,'确认复制预设');
   return;
  }
  const dup=copy(item);delete dup.id;
  dup.name=((dup.name||dup.title||dup.chat||'预设').slice(0,74))+'（副本）';
  dup.daily_enabled=false;
  dup.once_enabled=false;
  dup.join_checkin=false;
  if(dup.reservation&&typeof dup.reservation==='object'){
   dup.reservation={...dup.reservation,enabled:false,schedule_mode:'manual'};
  }
  if(Array.isArray(dup.windows)){
   dup.windows=dup.windows.map(w=>{
    const nw={...w,schedule_mode:'manual',daily_enabled:false,once_enabled:false};
    delete nw.once_anchor_date;
    return nw;
   });
  }
  const res=await api('/api/messager/tasks',{tasks:[dup,...(state.messager?.tasks||[])]});
  state.messager=res;
  const created=res.tasks?.[0];
  if(created)state.messagerDraft=createMessagerDraft(state.cfg||state.draft,state.status,created);
  resetMessagerTransientContext();
  await refreshStatus();
  if(state.page==='messager')render();
  notify('已复制发言预设');
  return;
 }
 if(el.dataset.action==='confirm-messager-switch'){
  const sw=state.pendingMessagerSwitch;
  state.pendingMessagerSwitch=null;
  closeModal();
  if(!sw)return;
  if(sw.type==='new'){
   const draftNew=createMessagerDraft(state.cfg||state.draft,state.status,null);
   const actSet=new Set((state.status?.messager?.active_accounts||[]).filter(Boolean));
   const allAccs=(state.cfg?.accounts?.length?state.cfg.accounts:state.status?.accounts)||[];
   if(actSet.size&&draftNew.account&&actSet.has(draftNew.account)){
    const idleAcc=allAccs.find(a=>a?.name&&!actSet.has(a.name));
    if(idleAcc){draftNew.account=idleAcc.name;draftNew.chat='';draftNew.title='';draftNew.folder='';draftNew.is_forum=false;draftNew.topic='';draftNew.topic_id='';}
   }
   state.messagerDraft=draftNew;
   resetMessagerTransientContext();
   state.openPicker=null;
   render();notify('已新建空白发言草稿');
   return;
  }
  const item=(state.messager?.tasks||[]).find(t=>t.id===sw.id);
  if(!item)throw new Error('找不到该预设');
  if(sw.type==='load'){
   state.messagerDraft=createMessagerDraft(state.cfg||state.draft,state.status,item);
   resetMessagerTransientContext();state.openPicker=null;
   render();notify('已载入发言预设');
   if(state.messagerDraft.is_forum&&String(state.messagerDraft.chat||'').startsWith('-')&&!state.messagerDraft.topic_id){
    loadMessagerTopics(false).catch(()=>{});
   }
   return;
  }
  if(sw.type==='duplicate'){
   const dup=copy(item);delete dup.id;
   dup.name=((dup.name||dup.title||dup.chat||'预设').slice(0,74))+'（副本）';
   dup.daily_enabled=false;dup.once_enabled=false;dup.join_checkin=false;
   if(dup.reservation&&typeof dup.reservation==='object')dup.reservation={...dup.reservation,enabled:false,schedule_mode:'manual'};
   if(Array.isArray(dup.windows))dup.windows=dup.windows.map(w=>{const nw={...w,schedule_mode:'manual',daily_enabled:false,once_enabled:false};delete nw.once_anchor_date;return nw;});
   const res=await api('/api/messager/tasks',{tasks:[dup,...(state.messager?.tasks||[])]});
   state.messager=res;
   const created=res.tasks?.[0];
   if(created)state.messagerDraft=createMessagerDraft(state.cfg||state.draft,state.status,created);
   resetMessagerTransientContext();
   await refreshStatus();
   if(state.page==='messager')render();
   notify('已复制发言预设');
   return;
  }
  return;
 }
 if(el.dataset.action==='delete-messager-preset'){
  const item=(state.messager?.tasks||[]).find(t=>t.id===el.dataset.id);
  if(!item)throw new Error('找不到该预设');
  const label=item.name||item.title||item.chat||item.id;
  state.pendingDelete={type:'messager-preset',id:item.id,name:label};
  showModal(`<h2>删除发言方案？</h2><p class="muted">将从常用发言方案中删除「${esc(label)}」。此操作不会影响今日已发送计数。</p><div class="dialog-actions">${button('close-modal','取消保留')}${button('confirm-delete-messager-preset','确认删除',{kind:'danger'})}</div>`,'删除发言方案');
  return;
 }
 if(el.dataset.action==='confirm-delete-messager-preset'){
  const targetId=state.pendingDelete?.type==='messager-preset'?state.pendingDelete.id:'';
  if(!targetId)throw new Error('删除目标已失效，请重试');
  const next=(state.messager?.tasks||[]).filter(t=>t.id!==targetId);
  const res=await api('/api/messager/tasks',{tasks:next});
  state.messager=res;
  if(state.messagerDraft?.id===targetId)state.messagerDraft.id='';
  closeModal();
  await refreshStatus();
  if(state.page==='messager')render();
  else if(state.page==='overview')syncOverviewMessager();
  notify('已删除预设');
  return;
 }
 if(el.dataset.action==='run-messager-preset'){
  if(state.page!=='messager'||!state.messager?.tasks?.some(t=>t.id===el.dataset.id))await loadMessager(false);
  const item=(state.messager?.tasks||[]).find(t=>t.id===el.dataset.id);
  if(!item)throw new Error('找不到该预设');
  if(isMessagerBlockedByJob(item.account||''))throw new Error('当前正在执行签到或扫描任务，请等待结束');
  const summaryItem=(state.status?.messager?.tasks_summary||[]).find(x=>x.id===item.id);
  const sentToday=Number((state.messager?.today_task_counts||{})[item.id]??summaryItem?.today_sent??0);
  const editingDirty=Boolean(state.page==='messager'&&state.messagerDraft?.id===item.id&&isMessagerDraftDirty(state.messagerDraft,state.messager?.tasks||[]));
  const clockCtx=messagerClockContext();
  if(editingDirty){
   const dRisk=evaluateMessagerRisk(state.messagerDraft,state.messager,state.cfg||state.draft,state.status,clockCtx.nowMs);
   if(!dRisk.ok)throw new Error(dRisk.errors[0]);
  }
  state.pendingStartPresetId=item.id;
  state.pendingStartFromDirty=editingDirty;
  state.pendingStartIsPreset=true;
  state.pendingStartTodaySent=sentToday;
  showModal(messagerStartModalHtml(editingDirty?state.messagerDraft:item,sentToday,true,{...clockCtx,draftDirty:editingDirty,saveChecked:true}),'确认启动预设发言');
  return;
 }
 if(el.dataset.action==='start-messager'){
  const draft=state.messagerDraft;
  if(isMessagerBlockedByJob(draft?.account||''))throw new Error('当前正在执行签到或扫描任务，请等待结束');
  const clockCtx=messagerClockContext();
  const risk=evaluateMessagerRisk(draft,state.messager,state.cfg||state.draft,state.status,clockCtx.nowMs);
  if(!risk.ok)throw new Error(risk.errors[0]);
  const hasSavedPreset=Boolean(draft?.id);
  const draftDirty=hasSavedPreset&&isMessagerDraftDirty(draft,state.messager?.tasks||[]);
  state.pendingStartPresetId=hasSavedPreset&&!draftDirty?draft.id:null;
  state.pendingStartFromDirty=draftDirty;
  state.pendingStartIsPreset=false;
  state.pendingStartTodaySent=risk.todaySent;
  showModal(messagerStartModalHtml(draft,risk.todaySent,false,{...clockCtx,draftDirty,saveChecked:true}),'确认启动群聊发言');
  return;
 }
 if(el.dataset.action==='confirm-start-messager'){
  let presetId=state.pendingStartPresetId;
  const ignoreWindows=Boolean(document.querySelector('#messager-ignore-windows')?.checked);
  const saveBeforeStart=Boolean(document.querySelector('#messager-save-before-start')?.checked);
  let savedPresetNow=false;
  if(saveBeforeStart&&state.messagerDraft){
   const {savedId}=await saveCurrentMessagerPreset();
   if(savedId)presetId=savedId;
   savedPresetNow=true;
  }
  const useSavedPreset=Boolean(presetId&&(saveBeforeStart||!state.pendingStartFromDirty));
  const payload=useSavedPreset
   ?{preset_id:presetId,...(ignoreWindows?{ignore_windows:true}:{})}
   :{...buildMessagerPayload(state.messagerDraft),...(ignoreWindows?{ignore_windows:true}:{})};
  try{
   await api('/api/messager/start',payload);
  }catch(err){
   if(savedPresetNow){
    state.pendingStartPresetId=presetId;
    state.pendingStartFromDirty=false;
    modal.querySelector('#messager-save-before-start')?.closest('label')?.remove();
    if(state.page==='messager')render();
   }
   throw err;
  }
  state.pendingStartPresetId=null;
  state.pendingStartFromDirty=false;
  state.pendingStartIsPreset=false;
  state.pendingStartTodaySent=0;
  closeModal();
  await Promise.all([refreshStatus(),loadMessager(false)]);
  render();notify('群聊发言任务已启动');
  return;
 }
 if(el.dataset.action==='continue-messager'){
  const scope=messagerReqScope(el);
  if(isMessagerBlockedByJob(scope.account||''))throw new Error('当前正在执行签到或扫描任务，请等待结束');
  const visibleOk=state.status?.browser?.visible_available!==false;
  const matchDraftAcc=!scope.account||(state.messagerDraft&&scope.account===state.messagerDraft.account);
  const contBody={...scope,...((state.page==='messager'&&visibleOk&&state.messagerDraft&&matchDraftAcc)?{show_browser:Boolean(state.messagerDraft.show_browser)}:{})};
  await api('/api/messager/continue',contBody);
  await Promise.all([refreshStatus(),loadMessager(false)]);
  render();notify('已从断点接续发送剩余消息');
  return;
 }
 if(el.dataset.action==='run-checkin-messager'){
  if(isMessagerBlockedByJob(state.accountFilter||''))throw new Error('当前正在执行签到或扫描任务，请等待结束');
  const res=await api('/api/messager/run_checkin_linked',state.accountFilter?{account:state.accountFilter}:{});
  await Promise.all([refreshStatus(),...(state.page==='messager'?[loadMessager(false)]:[])]);
  render();
  notify(`已启动关联发言队列（共 ${Number(res?.queued||0)} 个预设）`);
  return;
 }
 if(el.dataset.action==='pause-messager'){
  const res=await api('/api/messager/pause',messagerReqScope(el));
  await Promise.all([refreshStatus(),...(state.page==='messager'?[loadMessager(false)]:[])]);
  if(state.page==='messager')render();
  else if(state.page==='overview')syncOverviewMessager();
  notify(res?.paused?'已暂停群聊发言任务':'已请求暂停，当前消息处理完毕后立即暂停');
  return;
 }
 if(el.dataset.action==='resume-messager'){
  const scope=messagerReqScope(el);
  await api('/api/messager/resume',scope);
  if(!scope.account||scope.account==='__all__')state.messagerAdjustDrafts={};
  else{
   const prefix=scope.account+'::';
   Object.keys(state.messagerAdjustDrafts||{}).forEach(k=>{if(k===scope.account||k.startsWith(prefix))delete state.messagerAdjustDrafts[k];});
  }
  await Promise.all([refreshStatus(),...(state.page==='messager'?[loadMessager(false)]:[])]);
  if(state.page==='messager')render();
  else if(state.page==='overview')syncOverviewMessager();
  notify('已恢复群聊发言任务');
  return;
 }
 if(el.dataset.action==='stop-messager'){
  const scope=messagerReqScope(el);
  await api('/api/messager/stop',scope);
  if(!scope.account||scope.account==='__all__')state.messagerAdjustDrafts={};
  else{
   const prefix=scope.account+'::';
   Object.keys(state.messagerAdjustDrafts||{}).forEach(k=>{if(k===scope.account||k.startsWith(prefix))delete state.messagerAdjustDrafts[k];});
  }
  await Promise.all([refreshStatus(),...(state.page==='messager'?[loadMessager(false)]:[])]);
  if(state.page==='messager')render();
  else if(state.page==='overview')syncOverviewMessager();
  notify('已请求停止群聊发言任务');
  return;
 }
 if(el.dataset.action==='check-update'){
  state.checkingUpdate=true;
  if(state.page==='automation')syncAutomationRuntime();
  try{
   const res=await api('/api/update/check',{},{allowSoftFail:true});
   state.updateStatus=res;
   if(state.automation)state.automation.update_status=res;
   notify(res.update_available?`发现新版本 v${res.latest_version}`:(res.last_error||`当前已是最新版本 v${res.current_version||''}`),Boolean(res.last_error||res.ok===false));
  }finally{
   state.checkingUpdate=false;
   if(state.page==='automation'){
    if(isEditingFormInMain())syncAutomationRuntime();
    else render();
   }
  }
  return;
 }
 if(el.dataset.action==='cancel-update'){
  const res=await api('/api/update/cancel',{},{allowSoftFail:true});
  if(res.progress){
   state.updateStatus={...(state.updateStatus||{}),progress:res.progress};
   state.updateLiveSig='';
  }
  await refreshStatus().catch(()=>{});
  if(state.page==='automation')syncAutomationRuntime();else banner();
  const ignoreNoOp=['no_active_update','not_running'].includes(String(res.reason||res.code||''));
  notify(res.message||res.error||(ignoreNoOp?'当前没有进行中的更新下载':'已请求取消更新下载'),res.ok===false&&!ignoreNoOp);
  return;
 }
 if(el.dataset.action==='reopen-token-dialog'){
  const errEl=document.querySelector('#token-error');if(errEl){errEl.hidden=true;errEl.textContent='';}
  const dlg=document.querySelector('#token-dialog');if(dlg&&!dlg.open)dlg.showModal();
  return;
 }
 if(el.dataset.action==='logout-token'){
  clearSavedToken();syncLockButton();
  lockWorkspaceDom('已清除本地访问令牌，如需鉴权请点击「输入令牌」重新验证');
  const errEl=document.querySelector('#token-error');if(errEl){errEl.hidden=true;errEl.textContent='';}
  const inp=document.querySelector('#token-input');if(inp)inp.value='';
  const dlg=document.querySelector('#token-dialog');if(dlg&&!dlg.open)dlg.showModal();
  notify('已清除本地访问令牌，请重新验证');
  return;
 }
 if(el.dataset.action==='apply-update'){
  state.applyingUpdate=true;state.applyReqInFlight=true;state.maxUpdatePct=5;state.updateLiveSig='';
  state.reconnectingStartErr=String(state.updateStatus?.last_error||'');
  if(state.page==='automation')syncAutomationRuntime();else render();
  try{
   const res=await api('/api/update/apply',{async:true,auto_restart:true});
   if(res.started||res.already_running){
    state.applyingUpdate=true;
    state.reconnectingTargetVer=String(res.target_version||state.updateStatus?.latest_version||'');
    state.updateStatus={...(state.updateStatus||{}),progress:res.progress||{in_progress:true,phase:'downloading',phase_text:'正在后台下载并校验更新包…',percent:5}};
    schedulePoll(800);
    notify('已开始后台下载并校验新版本，完成后将自动平滑重启生效');
    if(state.page==='automation')syncAutomationRuntime();
    return;
   }
   state.applyingUpdate=false;state.maxUpdatePct=0;
   state.updateStatus={...(state.updateStatus||{}),...res};
   if(state.automation)state.automation.update_status=state.updateStatus;
   if(res.updated&&(res.restart_required||res.deferred_swap)){
    state.reconnectingDeadline=Date.now()+180000;
    state.reconnectingUntil=state.reconnectingDeadline;
    state.reconnectingTargetVer=String(res.applied_version||'');
    schedulePoll(900);
   }
   await refreshStatus().catch(()=>{});
   notify(res.updated?(res.deferred_swap?`已准备就绪并启动无锁替换器更新至 v${res.applied_version}，正在重启服务`:`已更新至 v${res.applied_version}，服务即将平滑重启并自动重连`):'当前已是最新版本');
   if(state.page==='automation')render();
  }catch(err){
   state.applyingUpdate=false;state.maxUpdatePct=0;state.updateLiveSig='';
   if(state.page==='automation')render();
   throw err;
  }finally{
   state.applyReqInFlight=false;
  }
  return;
 }
 if(el.dataset.action==='restart-service'){
  const res=await api('/api/update/restart',{});
  state.reconnectingDeadline=Date.now()+180000;
  state.reconnectingUntil=state.reconnectingDeadline;
  state.reconnectingStartErr=String(state.updateStatus?.last_error||'');
  state.reconnectingTargetVer=String(res.target_version||state.updateStatus?.applied_version||'');
  state.updateLiveSig='';
  schedulePoll(800);
  if(state.page==='automation')syncAutomationRuntime();
  notify(res.deferred_swap?`已交由外部无锁替换器启用 v${res.target_version||''}，正在重启重连`:`正在平滑重启服务以启用 v${res.target_version||''}，稍后将自动重连并刷新界面`);
  return;
 }
 if(el.dataset.action==='cloud-diagnose'){
  const ep=authEpoch;
  state.cloudDiagnosing=true;
  const startBtn=main.querySelector('[data-action="cloud-diagnose"]');
  if(startBtn){startBtn.disabled=true;startBtn.innerHTML=`${icon('shield')}正在自检…`;}
  try{
   const res=await api('/api/cloud/diagnose',{},{allowSoftFail:true,timeoutMs:90000});
   if(ep!==authEpoch||state.authBlockedMsg)return;
   state.cloudDiagnose=res;
   notify(res.ok?'环境与 Telegram 网络自检全部通过':'环境自检发现异常项，请查看诊断详情',!res.ok);
  }finally{
   state.cloudDiagnosing=false;
   if(ep===authEpoch&&!state.authBlockedMsg&&state.page==='automation'){
    const diagHost=main.querySelector('#cloud-diagnose-result');
    const curBtn=main.querySelector('[data-action="cloud-diagnose"]');
    if(diagHost)diagHost.innerHTML=cloudDiagnoseHtml(state);
    if(curBtn){curBtn.disabled=Boolean(state.status?.busy);curBtn.innerHTML=`${icon('shield')}环境与网络自检`;}
    else if(!isEditingFormInMain())render();
   }
  }
  return;
 }
 if(el.dataset.action==='test-proxy'||el.dataset.action==='test-proxy-cloud'){
  const fromDraft=el.dataset.action==='test-proxy';
  const seqKey=fromDraft?'proxyDraft':'proxyCloud';
  const seq=++reqSeq[seqKey];
  const payload=fromDraft?{web_proxy:state.draft?.web_proxy??'',web_proxy_host:state.draft?.web_proxy_host??'',include_github:true}:{include_github:true};
  if(fromDraft)state.testingProxyDraft=true;
  else state.testingProxyCloud=true;
  const startBtn=main.querySelector(`[data-action="${fromDraft?'test-proxy':'test-proxy-cloud'}"]`);
  if(startBtn){startBtn.disabled=true;startBtn.innerHTML=fromDraft?`${icon('shield')}正在检测…`:`${icon('globe')}正在测通…`;}
  else render();
  try{
   const res=await api('/api/network/check',payload,{allowSoftFail:true});
   if(seq!==reqSeq[seqKey])return;
   if(fromDraft)state.draftProxyCheckResult=res;
   else state.cloudProxyCheckResult=res;
   const tlsWarn=String(res.tls_warning||res.telegram?.tls_warning||'').trim();
   if(!res.ok){
    notify(res.error||'代理连通性检测未通过',true);
   }else if(tlsWarn){
    notify(`代理通道可达，${tlsWarn}`,'warn');
   }else if(res.fallback_from_direct||res.telegram?.fallback_from_direct){
    notify('直连不通，已自动兜底检测到本机活跃代理可通行（建议清空代理字段）','warn');
   }else if(res.github&&!res.github.ok){
    notify('Telegram 畅通，但 GitHub 更新通道异常：'+(res.github.error||'无法连接'),'warn');
   }else{
    notify('代理通道畅通，可正常连接 Telegram 与 GitHub');
   }
  }catch(err){
   if(seq===reqSeq[seqKey]){
    if(fromDraft)state.draftProxyCheckResult=null;
    else state.cloudProxyCheckResult=null;
   }
   throw err;
  }finally{
   if(seq===reqSeq[seqKey]){
    if(fromDraft)state.testingProxyDraft=false;
    else state.testingProxyCloud=false;
   }
   if(fromDraft&&state.page==='accounts'){
    const prBox=main.querySelector('#proxy-check-result');
    const prBtn=main.querySelector('[data-action="test-proxy"]');
    if(prBox){prBox.innerHTML=proxyCheckResultHtml(state.draftProxyCheckResult);if(prBtn){prBtn.disabled=Boolean(state.status?.busy||state.testingProxyDraft);prBtn.innerHTML=`${icon('shield')}测试代理连通性`;}}
    else render();
   }else if(!fromDraft&&state.page==='automation'){
    const crBox=main.querySelector('#cloud-proxy-check-result');
    const crBtn=main.querySelector('[data-action="test-proxy-cloud"]');
    if(crBox){crBox.innerHTML=proxyCheckResultHtml(state.cloudProxyCheckResult);if(crBtn){crBtn.disabled=Boolean(state.status?.busy||state.testingProxyCloud);crBtn.innerHTML=`${icon('globe')}测通 Telegram / GitHub 代理`;}}
    else render();
   }
  }
  return;
 }
 if(el.dataset.action==='import-cloud-bundle'){
  if(state.dirty||state.automationDirty||isMessagerDirty()){
   throw new Error('当前页面存在未保存草稿，请先保存或放弃修改后再导入云端迁移包');
  }
  document.querySelector('#cloud-bundle-file')?.click();
  return;
 }
 if(el.dataset.action==='export-cloud-bundle'){
  const ep=authEpoch;
  state.exportingCloud=true;
  const startBtn=main.querySelector('[data-action="export-cloud-bundle"]');
  if(startBtn){startBtn.disabled=true;startBtn.innerHTML=`${icon('download')}正在导出…`;}
  try{
   const ver=state.updateStatus?.current_version||state.status?.version||'latest';
   const incMsg=state.cloudExportIncludeMessager?'1':'0';
   const incHist=state.cloudExportIncludeHistory!==false?'1':'0';
   await download(`/api/cloud/export?include_messager=${incMsg}&include_history=${incHist}`,`telegram-checkin-cloud-bundle-${ver}.zip`);
   if(ep!==authEpoch||state.authBlockedMsg)return;
   const parts=['账号会话与配置'];
   if(state.cloudExportIncludeMessager)parts.push('发言预设');
   if(state.cloudExportIncludeHistory!==false)parts.push('历史记录');
   notify(`云端迁移数据包已导出（含${parts.join('、')}${state.cloudExportIncludeMessager?'':'，未包含发言语料'}）`);
  }finally{
   state.exportingCloud=false;
   if(ep===authEpoch&&!state.authBlockedMsg&&state.page==='automation'){
    const curBtn=main.querySelector('[data-action="export-cloud-bundle"]');
    if(curBtn){curBtn.disabled=Boolean(state.status?.busy);curBtn.innerHTML=`${icon('download')}导出云端迁移数据包`;}
    else if(!isEditingFormInMain())render();
   }
  }
  return;
 }
 if(el.dataset.action==='cleanup-messager-deletes'){
  await api('/api/messager/cleanup',{});
  await Promise.all([refreshStatus(),loadMessager(false)]);
  if(state.page==='messager')render();
  notify('已启动待删消息安全清理任务');
  return;
 }
 if(el.dataset.action==='clear-messager-deletes'){
  const res=await api('/api/messager/clear_deletes',{});
  state.messager=res;
  await refreshStatus();
  if(state.page==='messager')render();
  notify('已忽略并清空待删消息记录');
  return;
 }
 if(el.dataset.action==='apply-cloud-lite-preset'){
  if(!state.automationDraft)return;
  state.automationDraft.schedule.headless=true;
  state.automationDraft.schedule.catch_up=true;
  state.automationExtra={
   ...(state.automationExtra||{}),
   auto_retry_failed:true,
   auto_recheck:true,
   auto_resume_messager:true,
  };
  state.lowResourceMode=true;
  state.messagerMaxConcurrency=1;
  state.openPicker=null;
  markAutomationDirty();
  render();
  notify('已套用低配云主机省资源与全链路容错策略，点击「保存设置」即可生效');
  return;
 }
 if(el.dataset.action==='save-automation'){state.openPicker=null;return saveAutomation();}
 if(el.dataset.action==='reload-automation'){state.openPicker=null;await loadAutomation(true);render();return;}
 if(el.dataset.action==='clear-sendkey'){state.openPicker=null;state.prevNotifyEnabled=Boolean(state.automationDraft.notifications.enabled);state.automationClearKey=true;state.automationKey='';state.automationDraft.notifications.enabled=false;syncAutomationDirty();render();return;}
 if(el.dataset.action==='undo-clear-sendkey'){state.openPicker=null;state.automationClearKey=false;if(state.prevNotifyEnabled)state.automationDraft.notifications.enabled=true;state.prevNotifyEnabled=false;syncAutomationDirty();render();return;}
 if(el.dataset.action==='toggle-time-picker'){togglePicker('time');return;}
 if(el.dataset.action==='toggle-messager-picker'){togglePicker(el.dataset.pickerTarget||'messager-start');return;}
 if(el.dataset.action==='toggle-tz-picker'){togglePicker('timezone');return;}
 if(el.dataset.action==='close-picker'){closePickerDom();return;}
 if(el.dataset.action==='pick-time'){
  const pickerKind=el.closest('.picker-wrap')?.dataset.picker||state.openPicker||'time';
  const winSpec=parseMessagerWinPicker(pickerKind);
  if(winSpec){
   const win=(state.messagerDraft?.windows||[])[winSpec.index];
   if(win)win[winSpec.field]=el.dataset.time;
   syncTimePickerDom(el.dataset.time,pickerKind);closePickerDom();syncMessagerPrecheck();return;
  }
  if(pickerKind==='messager-start'||pickerKind==='messager-end'||pickerKind==='messager-stop'){
   if(pickerKind==='messager-start')state.messagerDraft.start_time=el.dataset.time;
   else if(pickerKind==='messager-end')state.messagerDraft.end_time=el.dataset.time;
   else state.messagerDraft.stop_time=el.dataset.time;
   syncTimePickerDom(el.dataset.time,pickerKind);closePickerDom();syncMessagerPrecheck();return;
  }
  state.automationDraft.schedule.time=el.dataset.time;
  markAutomationDirty();state.openPicker=null;render();return;
 }
 if(el.dataset.action==='pick-hour'||el.dataset.action==='pick-minute'){
  const pickerKind=el.closest('.picker-wrap')?.dataset.picker||state.openPicker||'time';
  const winSpec=parseMessagerWinPicker(pickerKind);
  if(winSpec){
   const win=(state.messagerDraft?.windows||[])[winSpec.index];
   if(win){
    const parts=parseTimeParts(win[winSpec.field]);
    const next=el.dataset.action==='pick-hour'?`${el.dataset.hour}:${parts.minute}`:`${parts.hour}:${el.dataset.minute}`;
    win[winSpec.field]=next;
    syncTimePickerDom(next,pickerKind);syncMessagerPrecheck();
   }
   return;
  }
  if(pickerKind==='messager-start'||pickerKind==='messager-end'||pickerKind==='messager-stop'){
   const cur=pickerKind==='messager-start'?state.messagerDraft.start_time:pickerKind==='messager-end'?state.messagerDraft.end_time:(state.messagerDraft.stop_time||'23:00');
   const parts=parseTimeParts(cur);
   const next=el.dataset.action==='pick-hour'?`${el.dataset.hour}:${parts.minute}`:`${parts.hour}:${el.dataset.minute}`;
   if(pickerKind==='messager-start')state.messagerDraft.start_time=next;
   else if(pickerKind==='messager-end')state.messagerDraft.end_time=next;
   else state.messagerDraft.stop_time=next;
   syncTimePickerDom(next,pickerKind);syncMessagerPrecheck();return;
  }
  const parts=parseTimeParts(state.automationDraft.schedule.time);
  const next=el.dataset.action==='pick-hour'?`${el.dataset.hour}:${parts.minute}`:`${parts.hour}:${el.dataset.minute}`;
  state.automationDraft.schedule.time=next;
  markAutomationDirty();syncTimePickerDom(next,'time');syncScheduleConflictDom();syncAutomationPreviewDom();return;
 }
 if(el.dataset.action==='pick-timezone'){
  state.automationDraft.schedule.timezone=el.dataset.tz;
  markAutomationDirty();state.openPicker=null;state.tzQuery='';state.tzShowAll=false;render();return;
 }
 if(el.dataset.action==='tz-show-all'){
  state.tzShowAll=true;
  const list=main.querySelector('.tz-list');
  if(list)list.innerHTML=renderTimezoneList(state.automationDraft.schedule.timezone,state.tzQuery,true);
  return;
 }
 if(el.dataset.action==='test-notification'){
  state.testingNotification=true;el.disabled=true;
  try{const result=await api('/api/notifications/test',{});notify(result.message);}
  finally{state.testingNotification=false;await refreshStatus();if(state.page==='automation'){syncAutomationRuntime();syncAutomationDirty();}}
  return;
 }
 const action=el.dataset.action,index=Number(el.dataset.index),account=state.draft?.accounts[state.accountIndex];
 if(action==='go-accounts')return navigate('accounts');
 if(action==='toggle-focus'){state.focus=!state.focus;render();}
 if(action==='toggle-catalog'){state.catalogOpen=!state.catalogOpen;render();}
 if(action==='clear-filter'&&['query','kindFilter','methodFilter','structureFilter','systemFilter'].includes(el.dataset.field)){state[el.dataset.field]='';render();}
 if(action==='reset-filters'){Object.assign(state,{query:'',filter:'all',accountFilter:'',kindFilter:'',methodFilter:'',structureFilter:'',systemFilter:''});render();}
 if(action==='reset-classification'){Object.assign(state,{kindFilter:'',methodFilter:'',structureFilter:'',systemFilter:''});render();}
 if(action==='show-issues'){Object.assign(state,{accountFilter:'',query:'',filter:'attention',kindFilter:'',methodFilter:'',structureFilter:'',systemFilter:''});await navigate('overview');}
 if(action==='follow-active'){
  const row=activeConversation();if(!row)return;
  Object.assign(state,{accountFilter:row.account,query:'',filter:'all',kindFilter:'',methodFilter:'',structureFilter:'',systemFilter:'',selected:keyOf(row)});
  await navigate('overview');
  const target=matchMedia('(max-width:1100px)').matches?main.querySelector('.inspector'):[...main.querySelectorAll('[data-row-key]')].find(el=>el.dataset.rowKey===keyOf(row));
  target?.scrollIntoView({behavior:'auto',block:'center'});
 }
 if(action==='inspect'){if(hasSelectionIn(el))return;selectOverviewRow(el.dataset.key);if(matchMedia('(max-width:1100px)').matches)main.querySelector('.inspector')?.scrollIntoView({behavior:'auto',block:'start'});}
 if(action==='back-to-task'){const row=[...main.querySelectorAll('[data-row-key]')].find(el=>el.dataset.rowKey===state.selected);row?.scrollIntoView({behavior:'auto',block:'center'});}
 if(action==='run')plan();
 if(action==='run-account-filter')plan({account:state.accountFilter});
 if(action==='run-account')plan({account:el.dataset.account||''});
 if(action==='run-chat'){const row=selectedRow(el.dataset.key);if(!row)throw new Error('此会话尚未保存或已移除，请保存配置并刷新后再执行');plan({row});}
 if(action==='select-unfinished-chats'){
  const allRows=flatten(state.status);
  const visibleKeys=new Set([...main.querySelectorAll('[data-overview-check]')].map(x=>x.dataset.overviewCheck));
  let added=0;
  allRows.forEach(r=>{const k=keyOf(r);if(visibleKeys.has(k)&&r.enabled!==false&&r.account_enabled!==false&&r.confirm!=='success'&&!state.checkedOverview.has(k)){state.checkedOverview.add(k);added++;}});
  syncOverviewSelectionDom();
  if(!added)notify('当前列表中的未完成会话已全部勾选');
 }
 if(action==='clear-selected-chats'){state.checkedOverview.clear();syncOverviewSelectionDom();}
 if(action==='run-selected-chats'){
  const allRows=flatten(state.status);
  const visibleKeys=new Set([...main.querySelectorAll('[data-overview-check]')].map(x=>x.dataset.overviewCheck));
  const picked=allRows.filter(r=>{const k=keyOf(r);return state.checkedOverview.has(k)&&visibleKeys.has(k);});
  plan({rows:picked});
 }
 if(action==='recheck-selected-chats'){
  const allRows=flatten(state.status);
  const visibleKeys=new Set([...main.querySelectorAll('[data-overview-check]')].map(x=>x.dataset.overviewCheck));
  const picked=allRows.filter(r=>{const k=keyOf(r);return state.checkedOverview.has(k)&&visibleKeys.has(k)&&r.confirm!=='success'&&r.can_recheck;});
  if(!picked.length)throw new Error('当前所选群聊中没有可安全只读补查的待核对会话');
  const cba=buildChatsByAccount(picked);
  await startJob('recheck',{chats_by_account:cba});
  state.checkedOverview.clear();
  render();
 }
 if(action==='recheck-from-plan'){
  const allRows=flatten(state.status);
  const planMap=state.pendingPlan?.chats_by_account;
  let picked=[];
  if(planMap&&typeof planMap==='object'){
   picked=allRows.filter(r=>Array.isArray(planMap[r.account])&&planMap[r.account].includes(String(r.chat))&&r.confirm!=='success'&&r.can_recheck);
  }else{
   const visibleKeys=new Set([...main.querySelectorAll('[data-overview-check]')].map(x=>x.dataset.overviewCheck));
   picked=allRows.filter(r=>{const k=keyOf(r);return state.checkedOverview.has(k)&&(!visibleKeys.size||visibleKeys.has(k))&&r.confirm!=='success'&&r.can_recheck;});
  }
  if(!picked.length)throw new Error('没有可只读补查的待核对项');
  const cba=buildChatsByAccount(picked);
  await startJob('recheck',{chats_by_account:cba});
  state.checkedOverview.clear();
  closeModal();
  if(state.page==='overview')syncOverviewSelectionDom();
 }
 if(action==='confirm-run'){
  if(!state.pendingPlan)throw new Error('执行预览已失效，请重新选择签到目标');
  const linkedBox=document.querySelector('#run-linked-messager');
  const batchNotifyBox=document.querySelector('#run-batch-notify');
  const {fromSelection,...planPayload}=state.pendingPlan;
  const params={...planPayload,show_browser:document.querySelector('#show-run-browser').checked,...(linkedBox?{run_messager:linkedBox.checked}:{}),...(batchNotifyBox?{notify:batchNotifyBox.checked}:{})};
  await startJob('checkin_now',params);
  if(fromSelection)state.checkedOverview.clear();
  closeModal();
  if(fromSelection&&state.page==='overview')syncOverviewSelectionDom();
 }
 if(action==='cancel'){await api('/api/cancel',{});await refreshStatus();}
 if(action==='probe')planProbe();
 if(action==='confirm-probe'){closeModal();await startJob('probe',state.accountFilter?{account:state.accountFilter}:{});}
 if(action==='probe-chat'){const row=selectedRow(el.dataset.key);if(!row)throw new Error('目标会话已改变，请刷新后重试');await startJob('probe',{account:row.account,chats:[row.chat]});}
 if(action==='recheck'){const row=selectedRow(el.dataset.key);if(!row)throw new Error('目标会话已改变，请刷新后重试');await startJob('recheck',{account:row.account,chats:[row.chat]});}
 if(action==='recheck-all'){await startJob('recheck',state.accountFilter?{account:state.accountFilter}:{});}
 if(action==='edit-selected'){
  const row=selectedRow(el.dataset.key);if(!row)throw new Error('目标会话已改变，请重新选择');await loadConfig();
  const normChat=v=>String(v||'').trim().replace(/^#/,'').toLowerCase();
  const mappedIndex=state.draft.accounts.findIndex(a=>state.origins.get(a)===row.account);
  const accountIndex=mappedIndex>=0?mappedIndex:state.draft.accounts.findIndex(a=>a.name===row.account);
  const groupIndex=accountIndex<0?-1:state.draft.accounts[accountIndex].groups.findIndex(g=>normChat(g.chat)===normChat(row.chat));
  if(groupIndex<0)throw new Error('当前配置草稿已修改或移除此会话，请先核对草稿');
  selectAccount(accountIndex);await navigate('accounts');openEditor(groupIndex,{advancedOpen:true});
 }
 if(action==='save-config')await saveConfig();
 if(action==='discard-config'){
  if(!state.dirty){state.groupQuery='';await loadConfig(true);render();notify('已重新载入最新配置');return;}
  showModal(`<h2>重新载入已保存的配置？</h2><p class="muted">当前尚未保存的草稿修改将被放弃。</p><div class="dialog-actions">${button('close-modal','保留草稿')}${button('confirm-discard','放弃草稿并载入')}</div>`,'重新载入配置');
 }
 if(action==='confirm-discard'){state.groupQuery='';await loadConfig(true);closeModal();render();notify('已重新载入保存的配置');}
 if(action==='add-account')showModal(`<form id="account-form"><h2>添加账号</h2><p class="muted">只需一个名称，不需要 API 凭据。保存后扫码登录。</p><label class="field">账号名称<input name="name" required placeholder="例如：备用账号"></label><div class="dialog-actions">${button('close-modal','取消')}<button type="submit" class="primary">添加到草稿</button></div></form>`,'添加账号');
 if(action==='move-account-up'||action==='move-account-down'){
  const other=index+(action==='move-account-up'?-1:1);
  const list=state.draft?.accounts||[];
  if(other<0||other>=list.length)return;
  [list[index],list[other]]=[list[other],list[index]];
  if(state.accountIndex===index)state.accountIndex=other;
  else if(state.accountIndex===other)state.accountIndex=index;
  markDirty();render();return;
 }
 if(action==='manage-account'){state.accountIndex=index;state.checkedGroups.clear();state.groupQuery='';render();}
 if(action==='login'){const a=state.draft.accounts[index];if(state.dirty)throw new Error('请先保存账号配置，再扫码登录');await startQrLogin(a.name);return;}
 if(action==='close-qr-modal'){await closeQrLoginModal();return;}
 if(action==='retry-qr-login'){const acc=el.dataset.account||state.qrLogin?.account||'';if(acc)await startQrLogin(acc);return;}
 if(action==='switch-window-login'){
  const acc=el.dataset.account||state.qrLogin?.account||'';
  stopQrPoll();state.qrLogin=null;closeModal();
  notify('正在释放无头登录会话并切换桌面浏览器窗口…');
  await api('/api/cancel',{}).catch(()=>{});
  for(let i=0;i<30;i++){
   await refreshStatus().catch(()=>{});
   if(!state.status?.busy)break;
   await new Promise(r=>setTimeout(r,350));
  }
  if(state.status?.busy)throw new Error('无头登录会话尚未完全关闭，请稍等片刻后重试');
  await api('/api/web_login',{account:acc,mode:'window'});
  await refreshStatus();
  notify('已切换为独立浏览器窗口扫码，登录完成后自动关闭');
  return;
 }
 if(action==='clear-session'){
  if(state.dirty)throw new Error('请先保存配置草稿，再清除登录会话');
  const acc=state.draft.accounts[index],targetName=state.origins.get(acc)||acc.name;
  state.pendingDelete={type:'session',index,name:targetName};
  showModal(`<h2>清除本地登录会话？</h2><p class="muted">将退出「${esc(targetName)}」在本地保存的浏览器登录资料，<strong>账号配置、全部群规则与历史记录将完整保留</strong>。后续执行前需重新扫码。</p><div class="dialog-actions">${button('close-modal','取消')}${button('confirm-clear-session','确认清除会话',{kind:'danger'})}</div>`,'清除登录会话');
 }
 if(action==='confirm-clear-session'){await api('/api/delete_session',{account:state.pendingDelete.name});closeModal();await refreshStatus();render();notify('已清除本地登录会话，群规则已保留');}
 if(action==='delete-account')await removeAccount(index);
 if(action==='confirm-delete-draft-account'){
  const idx=state.pendingDelete?.type==='draft-account'?state.pendingDelete.index:-1;
  const target=state.draft?.accounts?.[idx];
  if(target&&!state.origins.get(target)){
   state.draft.accounts.splice(idx,1);
   state.accountIndex=Math.max(0,Math.min(state.accountIndex,state.draft.accounts.length-1));
   state.checkedGroups.clear();
   state.groupQuery='';
   closeModal();
   syncConfigDirty();
   render();
   notify('已从草稿移除新账号');
  }else{
   closeModal();
  }
  return;
 }
 if(action==='confirm-delete'){
  const deletedAcc=state.pendingDelete.name;
  const result=await api('/api/delete_account',{account:deletedAcc,revision:state.revision});
  if(state.accountFilter===deletedAcc)state.accountFilter='';
  state.groupQuery='';
  state.checkedGroups.clear();
  for(const k of [...state.checkedOverview]){try{if(JSON.parse(k)[0]===deletedAcc)state.checkedOverview.delete(k);}catch{}}
  if(state.selected){try{if(JSON.parse(state.selected)[0]===deletedAcc)state.selected=null;}catch{}}
  if(state.messagerDraft?.account===deletedAcc)state.messagerDraft=null;
  closeModal();await loadConfig(true);await refreshStatus();
  if(state.automation){
   if(state.automationDirty){
    state.automation.revision=result.revision;
    if(Array.isArray(state.automation.settings?.accounts)){
     state.automation.settings.accounts=state.automation.settings.accounts.filter(n=>n!==deletedAcc);
    }
    if(state.cfg?.schedule&&state.cfg.schedule.enabled===false&&state.automation.settings){
     state.automation.settings.enabled=false;
    }
    if(Array.isArray(state.automationDraft?.schedule?.accounts)){
     state.automationDraft.schedule.accounts=state.automationDraft.schedule.accounts.filter(n=>n!==deletedAcc);
    }
    syncAutomationDirty();
   }else{
    state.automation=null;state.automationDraft=null;
   }
  }
  if(state.messager||state.messagerDraft||state.page==='messager')await loadMessager(false);
  render();notify('账号已移除');for(const warning of result.warnings||[])notify(warning,'warn');
 }
 if(action==='add-group')openEditor(-1);
 if(action==='batch-add-groups'){
  const prevTarget=state.chooserTarget;
  state.chooserTarget='accounts';
  try{
   chooserAccountName();
   state.editor={index:-1,standaloneBatch:true,group:{chat:'',method:'text',message:'签到',reply_mode:state.draft.reply_mode||'reply_only'},actions:[{method:'text',message:'签到'}]};
   state.chooser={dialogs:[],folders:[],checked:new Set(),query:'',folder:'',loading:false,error:''};
   await openChooser();
  }catch(err){
   if(state.editor?.standaloneBatch)state.editor=null;
   state.chooserTarget=prevTarget;
   throw err;
  }
 }
 if(action==='messager-open-chooser'){state.chooserTarget='messager';state.chooser={dialogs:[],folders:[],checked:new Set(),query:'',folder:'',loading:false,error:''};await openChooser();}
 if(action==='edit-group')openEditor(index);
 if(action==='move-group-up'||action==='move-group-down'){
  const other=index+(action==='move-group-up'?-1:1);
  if(other<0||other>=account.groups.length)return;
  [account.groups[index],account.groups[other]]=[account.groups[other],account.groups[index]];
  state.checkedGroups.clear();markDirty();render();
 }
 if(action==='toggle-group-enabled'){
  const g=account?.groups?.[index];if(!g)return;
  if(g.enabled===false)delete g.enabled;else g.enabled=false;
  markDirty();render();return;
 }
 if(action==='copy-group'){
  const src=account?.groups?.[index];if(!src)return;
  const accounts=state.draft?.accounts||[];
  if(accounts.length<=1){
   openEditor(-1,{groupTemplate:cloneGroupRule(src,{clearTarget:true})});
   return;
  }
  const normChat=String(src.chat||'').trim().replace(/^#/,'').toLowerCase();
  const otherChoices=accounts.filter((_,i)=>i!==state.accountIndex).map(other=>{
   const conflict=(other.groups||[]).some(g=>String(g.chat||'').trim().replace(/^#/,'').toLowerCase()===normChat);
   return {name:other.name,conflict};
  });
  const availCount=otherChoices.filter(x=>!x.conflict).length;
  state.pendingCopy={group:copy(src)};
  showModal(`<form id="copy-group-form"><div class="dialog-heading"><h2>复制签到规则</h2>${button('close-modal','关闭',{kind:'dialog-close',iconName:'close'})}</div><p class="muted">来源：账号「${esc(account.name)}」 · ${esc(src.title||src.chat)}</p><label class="check-label"><input type="checkbox" name="as_template" ${availCount===0?'checked':''}>作为新群模板打开规则编辑（需填写新群聊 ID）</label><fieldset class="account-scope section-gap"><legend>或直接复制到以下账号（保留群聊与动作规则，不复制主群标记）</legend><div class="schedule-accounts">${otherChoices.map(c=>`<label class="check-label"><input type="checkbox" name="target_accounts" value="${esc(c.name)}" ${c.conflict?'disabled':availCount===1?'checked':''}>${esc(c.name)}${c.conflict?' <span class="tag tag-muted">已存在同会话</span>':''}</label>`).join('')}</div></fieldset><div class="dialog-actions">${button('close-modal','取消')}<button type="submit" class="primary">确认复制</button></div></form>`,'复制签到规则');
  return;
 }
 if(action==='enable-groups'||action==='disable-groups'){
  if(!account||!state.checkedGroups.size)return;
  const on=action==='enable-groups';
  state.checkedGroups.forEach(i=>{const g=account.groups[i];if(g){if(on)delete g.enabled;else g.enabled=false;}});
  markDirty();render();notify(on?`已启用 ${state.checkedGroups.size} 个会话`:`已停用 ${state.checkedGroups.size} 个会话`);return;
 }
 if(action==='copy-groups-to-account'){
  const targetName=main.querySelector('#bulk-copy-target')?.value;
  const targetAcc=(state.draft?.accounts||[]).find(a=>a.name===targetName);
  if(!account||!targetAcc||!state.checkedGroups.size)return;
  const existing=new Set((targetAcc.groups||[]).map(g=>String(g.chat||'').trim().replace(/^#/,'').toLowerCase()));
  let added=0,skipped=0;
  for(const i of [...state.checkedGroups].sort((a,b)=>a-b)){
   const src=account.groups[i];if(!src)continue;
   const ck=String(src.chat||'').trim().replace(/^#/,'').toLowerCase();
   if(existing.has(ck)){skipped++;continue;}
   targetAcc.groups.push(cloneGroupRule(src));
   existing.add(ck);added++;
  }
  state.checkedGroups.clear();
  if(added>0)markDirty();
  render();
  notify(`已复制 ${added} 个规则到账号「${targetAcc.name}」${skipped?`（跳过 ${skipped} 个已存在会话）`:''}`,added===0?'warn':false);
  return;
 }
 if(action==='delete-group'){
  const g=account.groups[index];
  state.pendingDelete={type:'group',index,name:g.title||g.chat};
  showModal(`<h2>删除会话规则？</h2><p class="muted">将从账号「${esc(account.name)}」草稿中移除「${esc(g.title||g.chat)}」。保存配置后生效。</p><div class="dialog-actions">${button('close-modal','保留')}${button('confirm-delete-group','移除此会话',{kind:'danger'})}</div>`,'删除会话规则');
 }
 if(action==='confirm-delete-group'){account.groups.splice(state.pendingDelete.index,1);state.checkedGroups.clear();markDirty();closeModal();render();}
 if(action==='delete-groups'){
  const count=state.checkedGroups.size;if(!count)return;
  state.pendingDelete={type:'groups',count};
  showModal(`<h2>批量删除会话规则？</h2><p class="muted">将从账号「${esc(account.name)}」草稿中移除选中的 ${count} 个会话。保存配置后生效。</p><div class="dialog-actions">${button('close-modal','保留')}${button('confirm-delete-groups',`移除 ${count} 个会话`,{kind:'danger'})}</div>`,'批量删除会话');
 }
 if(action==='confirm-delete-groups'){account.groups=account.groups.filter((g,i)=>!state.checkedGroups.has(i));state.checkedGroups.clear();markDirty();closeModal();render();}
 if(action==='assign-system'||action==='clear-system'){
  const sysInput=document.querySelector('#bulk-system');
  const system=action==='clear-system'?'':String(sysInput?.value||'').trim();
  if(action==='assign-system'&&!system)throw new Error('请输入共用系统名称');
  const account=state.draft.accounts[state.accountIndex];
  const valid=[...state.checkedGroups].filter(i=>Number.isInteger(i)&&i>=0&&i<(account?.groups?.length||0));
  if(valid.length!==state.checkedGroups.size){state.checkedGroups=new Set(valid);}
  valid.forEach(i=>{
   if(action==='clear-system')delete account.groups[i].share_group;
   else account.groups[i].share_group=system;
   delete account.groups[i].primary;
  });
  if(action==='clear-system'&&sysInput)sysInput.value='';
  filterVisibleCheckedGroups();
  markDirty();render();
 }
 if(action==='close-modal')closeModal();
 if(action==='open-chooser'){if(state.editor)state.editor.lastError='';state.chooserTarget='accounts';state.chooser={dialogs:[],folders:[],checked:new Set(),query:'',folder:'',loading:false,error:''};await openChooser();}
 if(action==='load-topics'){if(state.editor)state.editor.lastError='';await loadEditorTopics(true);}
 if(action==='refresh-chooser')await openChooser(true);
 if(action==='close-chooser'){const wasAcc=state.chooserTarget==='accounts';chooser.close();if(wasAcc&&state.editor?.standaloneBatch)state.editor=null;state.chooserTarget='accounts';}
 if(action==='choose-one'){
  if(state.chooserTarget==='messager'){
   const dialog=state.chooser.dialogs.find(d=>String(d.id)===el.dataset.id),d=state.messagerDraft;
   if(!dialog||!d)return;
   d.chat=String(dialog.id);d.title=dialog.title||'';d.folder=state.chooser.folder||'';
   d.is_forum=Boolean(dialog.is_forum);d.topic='';d.topic_id='';
   resetMessagerTransientContext();
   state.chooserMode='';state.chooser.loading=false;
   state.chooserTarget='accounts';chooser.close();
   render();
   if(d.chat.startsWith('-'))await loadMessagerTopics(false);
   return;
  }
  if(state.editor)state.editor.lastError='';
  const dialog=state.chooser.dialogs.find(d=>String(d.id)===el.dataset.id),g=state.editor.group;
  if(String(g.chat)!==String(dialog.id)){delete g.topic;delete g.topic_id;delete g.is_forum;}
  g.chat=String(dialog.id);g.title=dialog.title;g.folder=state.chooser.folder||'';
  state.editor.topics=null;state.editor.topicsError='';state.editor.standaloneBatch=false;
  state.chooserMode='';state.chooser.loading=false;
  chooser.close();
  if(!String(dialog.id).startsWith('-')){g.is_forum=false;delete g.topic;delete g.topic_id;state.editor.topics={is_forum:false,topics:[]};drawEditor();}
  else{drawEditor();await loadEditorTopics();}
 }
 if(action==='choose-batch'){
  const chooserState=state.chooser,editor=state.editor;
  if(chooserState.loading)return;
  const selected=state.chooser.dialogs.filter(d=>state.chooser.checked.has(String(d.id)));
  if(selected.some(d=>d.is_forum||String(d.id).startsWith('-')&&d.is_forum===undefined))throw new Error('论坛群需要逐个选择话题；请刷新列表后单独选用这些群。');
  const normChat=v=>String(v||'').trim().replace(/^#/,'').toLowerCase();
  const existingPre=new Set(account.groups.map(g=>normChat(g.chat)));
  // 在扫描远端话题前先本地预校验所有候选动作，避免耗时扫描后才发现规则填写不全
  for(const id of state.chooser.checked){
   if(existingPre.has(normChat(id)))continue;
   normalizeActions(state.editor.actions,id);
  }
  chooserState.loading=true;chooserState.error='';drawChooser();
  try{
   for(const dialog of selected.filter(d=>String(d.id).startsWith('-'))){
    const info=await api('/api/topics?'+new URLSearchParams({account:state.origins.get(account),chat:String(dialog.id),title:dialog.title||'',folder:state.chooser.folder||''}),undefined,{timeoutMs:310000});
    if(!chooser.open||state.chooser!==chooserState||state.editor!==editor)return;
    if(info.is_forum){dialog.is_forum=true;state.chooser.checked.delete(String(dialog.id));throw new Error('「'+dialog.title+'」是论坛群，请单独选择话题后添加。');}
   }
   const existing=new Set(account.groups.map(g=>normChat(g.chat)));
   const toAdd=[];
   for(const id of state.chooser.checked){
    const normId=normChat(id);
    if(existing.has(normId))continue;
    const dialog=state.chooser.dialogs.find(d=>String(d.id)===id);
    if(!dialog)continue;
    const normalized=normalizeActions(state.editor.actions,id);
    const g=copy(state.editor.group);
    g.chat=id;g.title=dialog.title;g.folder=state.chooser.folder||'';g.is_forum=false;
    for(const k of ['method','message','image','click_button','button_message','actions','primary','topic','topic_id'])delete g[k];
    if(normalized.length===1)Object.assign(g,normalized[0]);else g.actions=normalized;
    toAdd.push(g);existing.add(normId);
   }
   account.groups.push(...toAdd);
   const added=toAdd.length;
   chooser.close();closeModal();if(added>0)markDirty();render();
   notify(added>0?`已加入 ${added} 个会话到草稿，请保存配置`:'所选会话均已存在，未新增规则',added>0?false:'warn');
  }catch(error){
   if(!chooser.open||state.chooser!==chooserState||state.editor!==editor)return;
   chooserState.error=error.message;
   throw error;
  }finally{
   chooserState.loading=false;
   if(state.chooser===chooserState&&chooser.open)drawChooser();
  }
 }
 if(action==='add-action'){if(state.editor)state.editor.lastError='';state.editor.actions.push({method:'text',message:'签到'});drawEditor();}
 if(action==='remove-action'){if(state.editor.actions.length<=1)return;if(state.editor)state.editor.lastError='';state.editor.actions.splice(index,1);drawEditor();}
 if(action==='upload-action-image'){const fileInput=modal.querySelector(`input[data-action-image-file="${index}"]`);fileInput?.click();return;}
 if(action==='remove-action-image'){
  const act=state.editor?.actions?.[index];
  const imgIdx=Number(el.dataset.imageIndex);
  if(!act||!Number.isFinite(imgIdx))return;
  if(state.editor)state.editor.lastError='';
  const list=words(lines(act.image||''));
  list.splice(imgIdx,1);
  act.image=list.length===1?list[0]:list.length>1?list:'';
  drawEditor();return;
 }
 if(action==='move-action-up'||action==='move-action-down'){const other=index+(action==='move-action-up'?-1:1);if(other<0||other>=state.editor.actions.length)return;if(state.editor)state.editor.lastError='';[state.editor.actions[index],state.editor.actions[other]]=[state.editor.actions[other],state.editor.actions[index]];drawEditor();}
 if(action==='inherit-keywords'){
  if(state.editor)state.editor.lastError='';
  const normChat=v=>String(v||'').trim().replace(/^#/,'').toLowerCase();
  const g=state.editor.group,chatKey=normChat(g.chat),topicKey=String(g.topic||'').trim();
  const pool=state.draft.accounts.filter((_,i)=>i!==state.accountIndex).flatMap(a=>a.groups).filter(x=>normChat(x.chat)===chatKey&&(x.success_keywords?.length||x.fail_keywords?.length));
  const other=(topicKey&&pool.find(x=>String(x.topic||'').trim()===topicKey))||pool[0];
  if(!other)throw new Error('其他账号还没有为此会话设置专属判定词');
  if(other.success_keywords?.length)g.success_keywords=copy(other.success_keywords);else delete g.success_keywords;
  if(other.fail_keywords?.length)g.fail_keywords=copy(other.fail_keywords);else delete g.fail_keywords;
  drawEditor();notify('已继承同会话的专属判定词');
 }
 if(action==='test-rule'){
  const group=state.editor?copy(state.editor.group):{};state.judgeGroup=group;
  state.chooserMode='judge';
  // Keep the rule editor alive beneath its own independent chooser dialog.
  chooser.innerHTML=`<form id="judge-form"><div class="dialog-heading"><h2>判定词沙盒</h2>${button('close-chooser','返回规则编辑',{kind:'ghost'})}</div><p class="muted">粘贴机器人反馈，检查话术匹配。不会发送消息，也不代表消息已归属本账号。</p><label class="field">反馈原文<textarea name="text" rows="5" required></textarea></label><div id="judge-result" class="evidence-block" hidden></div><div class="dialog-actions"><button class="primary" type="submit">测试匹配</button></div></form>`;chooser.showModal();
 }
 if(action==='retry-connect'){
  state.statusError='';state.configError='';state.messagerError='';
  await Promise.allSettled([loadConfig(true),refreshStatus()]);
  if(!state.authBlockedMsg){
   if(state.page==='messager')await loadMessager(true).catch(()=>{});
   if(state.page==='history')await loadHistory().catch(()=>{});
   if(state.page==='stats')await loadStats().catch(()=>{});
   if(state.page==='logs')await loadLogs().catch(()=>{});
   if(state.page==='automation')await loadAutomation(true).catch(()=>{});
   render();
  }
  return;
 }
 if(action==='history-prev'||action==='history-next'){
  const prevPage=state.historyPage,prevFilter=copy(state.historyFilter);
  const beforeFilterJson=JSON.stringify(prevFilter);
  readHistoryForm();
  const filterChanged=JSON.stringify(state.historyFilter)!==beforeFilterJson;
  state.historyPage=filterChanged?1:Math.max(1,prevPage+(action==='history-prev'?-1:1));
  try{await loadHistory();}catch(error){state.historyPage=prevPage;state.historyFilter=prevFilter;if(state.page==='history'&&state.history)render();throw error;}
 }
 if(action==='history-reset'){
  const prevPage=state.historyPage,prevFilter=copy(state.historyFilter);
  state.historyFilter={q:'',account:'',status:'',from:'',to:''};state.historyPage=1;
  try{await loadHistory();}catch(error){state.historyPage=prevPage;state.historyFilter=prevFilter;if(state.page==='history'&&state.history)render();throw error;}
 }
 if(action==='reload-history'){state.historyError='';await loadHistory();}
 if(action==='reload-stats'){state.statsError='';await loadStats();}
 if(action==='history-range'){
  const prevPage=state.historyPage,prevFilter=copy(state.historyFilter);
  readHistoryForm();
  const days=Number(el.dataset.days||1);
  const end=state.status?.today||new Date().toISOString().slice(0,10);
  state.historyFilter={...state.historyFilter,from:shiftDay(end,-(days-1)),to:end};
  state.historyPage=1;
  try{await loadHistory();}catch(error){state.historyPage=prevPage;state.historyFilter=prevFilter;if(state.page==='history'&&state.history)render();throw error;}
 }
 if(action==='export-history'){
  const form=main.querySelector('#history-filters');
  const exportFilter=form?Object.fromEntries(new FormData(form)):{...state.historyFilter};
  if(exportFilter.from&&exportFilter.to&&exportFilter.from>exportFilter.to){[exportFilter.from,exportFilter.to]=[exportFilter.to,exportFilter.from];}
  const q=new URLSearchParams({...exportFilter,page:1,limit:100});
  await download('/api/history/download?'+q,'checkin-history.csv');
 }
 if(action==='stats-drill'){
  if(hasSelectionIn(el))return;
  const date=el.dataset.date||'',acc=el.dataset.account||'';
  const end=state.status?.today||new Date().toISOString().slice(0,10);
  const from=date||(acc?shiftDay(end,-(state.statsDays-1)):'');
  const to=date||(acc?end:'');
  state.history=null;state.historyError='';state.historyFilter={q:'',account:acc,status:'',from,to};
  state.historyPage=1;await navigate('history');
 }
 if(action==='download-logs')await download('/api/logs/download','checkin.log');
 if(action==='refresh-logs'){readLogForm();await loadLogs();}
 if(action==='log-reset'){state.logLevel='';state.logQuery='';await loadLogs();}
 if(action==='export-config'){
  const exported=copy(state.draft);
  const renames={};
  for(const a of state.draft.accounts){const old=state.origins.get(a);if(old&&old!==a.name)renames[old]=a.name;}
  if(exported.schedule&&Array.isArray(exported.schedule.accounts)){
   const validNames=new Set((exported.accounts||[]).map(a=>a.name));
   const had=exported.schedule.accounts.length>0;
   exported.schedule.accounts=[...new Set(exported.schedule.accounts.map(n=>renames[n]||n).filter(n=>validNames.has(n)))];
   if((had&&!exported.schedule.accounts.length)||!exported.accounts.some(a=>(a.groups||[]).length&&(!exported.schedule.accounts.length||exported.schedule.accounts.includes(a.name)))){
    exported.schedule.enabled=false;
   }
  }
  const url=URL.createObjectURL(new Blob([JSON.stringify(exported,null,2)],{type:'application/json'}));const link=document.createElement('a');link.href=url;link.download='checkin-config.json';link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
 }
 if(action==='import-config')document.querySelector('#config-file').click();
}

const updateOnlyActions=new Set(['check-update','apply-update','restart-service']);
const inFlightActions=new Set(['retry-connect','open-remote-mobile','detect-remote-public-ip','save-remote-public-url','recheck','probe-chat','save-config','save-automation','reload-automation','reload-history','reload-stats','confirm-run','confirm-probe','recheck-all','recheck-selected-chats','recheck-from-plan','confirm-delete','confirm-clear-session','confirm-delete-messager-preset','confirm-delete-corpus-file','cancel','login','retry-qr-login','switch-window-login','history-prev','history-next','history-reset','history-range','export-history','download-logs','refresh-logs','log-reset','choose-one','choose-batch','refresh-chooser','save-messager-preset','messager-save-new-preset','messager-open-reserve','messager-preset-reserve','messager-preset-cancel-reserve','duplicate-messager-preset','toggle-messager-daily','toggle-messager-checkin','run-messager-preset','run-checkin-messager','confirm-start-messager','continue-messager','pause-messager','resume-messager','stop-messager','apply-messager-adjust','apply-resume-messager-adjust','dismiss-messager-run','cleanup-messager-deletes','clear-messager-deletes','messager-probe-target','messager-open-auth-modal','messager-sync-auth','messager-detect-uid','messager-remove-auth','check-update','cancel-update','apply-update','restart-service','export-cloud-bundle','cloud-diagnose','test-proxy','test-proxy-cloud','import-cloud-bundle']);
const busyAllowedActions=new Set(['retry-connect','open-remote-mobile','detect-remote-public-ip','save-remote-public-url','cancel','cancel-update','refresh-chooser','history-prev','history-next','history-reset','history-range','reload-history','reload-stats','export-history','download-logs','refresh-logs','log-reset','pause-messager','resume-messager','stop-messager','apply-messager-adjust','apply-resume-messager-adjust','dismiss-messager-run','messager-open-auth-modal','messager-sync-auth','messager-detect-uid','messager-remove-auth','messager-probe-target']);
document.addEventListener('pointerdown',ev=>{isPointerDown=true;lastPointerDownEl=ev.target instanceof Element?ev.target:null;},true);
const endPointer=()=>{
 isPointerDown=false;
 // 延后到宏任务再补绘待更新 DOM，避免 pointerup 与 click 之间重建按钮吞掉点击事件
 setTimeout(()=>{
  lastPointerDownEl=null;
  if(isPointerDown)return;
  flushDeferredUiUpdates();
  if(pendingEditorRedraw&&modal.open&&state.editor){pendingEditorRedraw=false;drawEditor();}
 },0);
};
document.addEventListener('pointerup',endPointer,true);
document.addEventListener('pointercancel',endPointer,true);
window.addEventListener('blur',endPointer);
document.addEventListener('selectionchange',()=>{if(!isPointerDown)flushDeferredUiUpdates();});
main.addEventListener('focusout',()=>{setTimeout(()=>{if(!isPointerDown)flushDeferredUiUpdates();},0);});
document.addEventListener('click',event=>{
 if(state.openPicker&&!event.target.closest('.picker-wrap'))closePickerDom();
 if(event.target.id==='schedule-time'&&state.openPicker!=='time'){openPickerDom('time',false);return;}
 if(event.target.id==='schedule-timezone'&&state.openPicker!=='timezone'){openPickerDom('timezone',false);return;}
 if(event.target.id==='messager-stop-time'&&!event.target.disabled&&state.openPicker!=='messager-stop'){openPickerDom('messager-stop',false);return;}
 const winSpecFocus=parseMessagerWinPicker(event.target.id);
 if(winSpecFocus&&!event.target.disabled&&state.openPicker!==event.target.id){openPickerDom(event.target.id,false);return;}
 const el=event.target.closest('button');
 if(!el){
  const taskTr=event.target.closest?.('.task-table tbody tr[data-row-key]');
  if(taskTr&&!event.target.closest?.('input, a, label, select, textarea, summary, button')&&!hasSelectionIn(taskTr)){
   selectOverviewRow(taskTr.dataset.rowKey);
   if(matchMedia('(max-width:1100px)').matches)main.querySelector('.inspector')?.scrollIntoView({behavior:'auto',block:'start'});
  }
  return;
 }
 if(el.disabled)return;
 if(el.dataset.page){
  if(event.ctrlKey||event.metaKey){window.open('#'+el.dataset.page,'_blank');return;}
  navigate(el.dataset.page).catch(e=>notify(e.message,true));return;
 }
 if(el.dataset.filter){
  state.filter=el.classList.contains('metric-card')&&state.filter===el.dataset.filter?'all':el.dataset.filter;
  render();return;
 }
 if(el.dataset.action){
  const actKey=el.dataset.action;
  const lockKey=actionLockKey(el);
  const lockBtn=inFlightActions.has(actKey);
  if(lockBtn&&activeActionLocks.has(lockKey))return;
  const wasDisabled=el.disabled;
  let actionFailed=false;
  if(lockBtn){activeActionLocks.add(lockKey);el.disabled=true;el.dataset.lgLoading='1';}
  onAction(el).catch(error=>{
   actionFailed=true;
   if(chooser.open){
    if(state.chooser&&chooser.querySelector('.chooser-list')){state.chooser.error=error.message;drawChooser();}
    else notify(error.message,true);
    return;
   }
   const box=document.querySelector('#editor-error')||document.querySelector('#messager-start-modal-err');
   if(modal.open&&box){if(state.editor&&box.id==='editor-error')state.editor.lastError=error.message;box.textContent=error.message;box.hidden=false;box.scrollIntoView({block:'nearest'});}
   else notify(error.message,true);
  }).finally(()=>{
   if(lockBtn){
    activeActionLocks.delete(lockKey);
    if(el.isConnected)delete el.dataset.lgLoading;
    const upd=state.updateStatus||state.status?.update_status||state.automation?.update_status||{};
    const isUpdateBusy=Boolean(state.checkingUpdate||state.applyingUpdate||state.reconnectingUntil>Date.now()||upd.progress?.in_progress);
    const serverBusy=Boolean(state.status?.busy);
    const isMessagerAct=/messager/i.test(actKey);
    const stateDrivenCtrl=new Set(['stop-messager','pause-messager','resume-messager','cancel-update']);
    if(el.isConnected){
     if(stateDrivenCtrl.has(actKey)){
      if(actionFailed)el.disabled=wasDisabled;
     }else if(busyAllowedActions.has(actKey))el.disabled=wasDisabled;
     else if(updateOnlyActions.has(actKey))el.disabled=isUpdateBusy||serverBusy||wasDisabled;
     else if(isMessagerAct){
      const actAcc=el.dataset.account||(el.dataset.id?(state.messager?.tasks||[]).find(t=>t.id===el.dataset.id)?.account:'')||state.messagerDraft?.account||'';
      const accRunning=Boolean(actAcc&&activeMessagerAccountsSet().has(actAcc));
      const lockOnActive=new Set(['run-messager-preset','save-messager-preset','toggle-messager-daily','toggle-messager-checkin','messager-preset-reserve','messager-preset-cancel-reserve']);
      el.disabled=isMessagerBlockedByJob(actAcc)||(lockOnActive.has(actKey)&&accRunning)||wasDisabled;
     }
     else el.disabled=serverBusy||wasDisabled;
    }
    syncExecutionButtons();syncAccountsRuntime();
    if(state.page==='overview')syncOverviewMessager();
    if(state.page==='messager'){
     syncMessagerPrecheck();
     if(actionFailed&&stateDrivenCtrl.has(actKey))renderMessagerRuntimeCard();
     const adjBox=el.closest?.('.messager-adjust-box');
     if(adjBox){
      const adjCtx=findAdjustContext(adjBox.dataset.adjustSlot||'');
      if(adjCtx)syncMessagerAdjustBoxDom(adjBox,adjCtx.draft,adjCtx.runtime);
     }
     if(el.closest?.('#messager-presets'))renderMessagerAuthBarOnly();
    }
    if(state.page==='automation'){
     if(actionFailed&&actKey==='cancel-update')state.updateLiveSig='';
     syncAutomationRuntime();
    }
    banner();
   }
  });
 }
});
document.addEventListener('auxclick',event=>{
 if(event.button!==1)return;
 const el=event.target.closest('button[data-page]');
 if(el){event.preventDefault();window.open('#'+el.dataset.page,'_blank');}
});

document.addEventListener('keydown',event=>{
 if((event.ctrlKey||event.metaKey)&&!event.altKey&&event.key.toLowerCase()==='s'&&!chooser.open){
  if(modal.open){
   const gForm=modal.querySelector('#group-form');
   if(gForm){event.preventDefault();gForm.requestSubmit();}
   return;
  }
  if(['accounts','automation','messager'].includes(state.page)){
   event.preventDefault();
   const selMap={accounts:'[data-action="save-config"]',automation:'[data-action="save-automation"]',messager:'[data-action="save-messager-preset"]'};
   const btn=main.querySelector(selMap[state.page]);
   if(btn&&!btn.disabled)btn.click();
   else if(btn&&btn.disabled)notify('当前状态不可保存或尚无待保存修改');
  }
  return;
 }
 const el=event.target;
 if(event.key==='Enter'&&!event.isComposing&&el?.dataset?.editor==='chat'&&state.editor){
  state.editor._enterSubmitAt=Date.now();
 }
 if(event.key==='Escape'&&el?.matches?.('input[data-control="search"],input[data-control="group-search"],input[data-control="chooser-search"],input[data-control="tz-search"]')){
  if(el.value){
   event.preventDefault();
   el.value='';
   el.dispatchEvent(new Event('input',{bubbles:true}));
   return;
  }
 }
 if(event.key==='Escape'&&state.openPicker){closePickerDom();return;}
 if(el?.classList?.contains('time-cell')&&['ArrowDown','ArrowUp','Home','End'].includes(event.key)){
  event.preventDefault();
  const list=el.closest('.time-col-list');
  const items=list?[...list.querySelectorAll('.time-cell')]:[];
  const idx=items.indexOf(el);
  if(idx<0)return;
  const nextIdx=event.key==='Home'?0:event.key==='End'?items.length-1:(idx+(event.key==='ArrowDown'?1:-1)+items.length)%items.length;
  const target=items[nextIdx];
  items.forEach(item=>item.setAttribute('tabindex',item===target?'0':'-1'));
  target.focus();target.click();target.scrollIntoView({block:'nearest'});
 }
 if((el?.id==='tz-search'||el?.classList?.contains('tz-option'))&&['ArrowDown','ArrowUp'].includes(event.key)){
  const list=main.querySelector('.tz-list');
  const items=list?[...list.querySelectorAll('.tz-option')]:[];
  if(!items.length)return;
  event.preventDefault();
  const idx=items.indexOf(el);
  const nextIdx=idx<0?(event.key==='ArrowDown'?0:items.length-1):(idx+(event.key==='ArrowDown'?1:-1)+items.length)%items.length;
  items[nextIdx].focus();items[nextIdx].scrollIntoView({block:'nearest'});
 }
});
document.addEventListener('focusout',event=>{
 composing=false;
 const el=event.target;
 const isAdjustStop=el?.dataset?.adjustField==='stop_time';
 if(el?.id==='schedule-time'||el?.id==='reserve-start-time'||el?.id==='reserve-end-time'||el?.id==='messager-stop-time'||isAdjustStop||parseMessagerWinPicker(el?.id)){
  const pad=normalizeHmTime(el.value);
  if(/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(pad)&&pad!==el.value){
   el.value=pad;
   const winSpec=parseMessagerWinPicker(el.id);
   if(winSpec){
    const win=(state.messagerDraft?.windows||[])[winSpec.index];
    if(win)win[winSpec.field]=pad;
    syncTimePickerDom(pad,el.id);syncMessagerPrecheck();
   }else if(el.id==='schedule-time'){state.automationDraft.schedule.time=pad;syncTimePickerDom(pad,'time');syncScheduleConflictDom();syncAutomationPreviewDom();markAutomationDirty();}
   else if(el.id==='reserve-start-time'||el.id==='reserve-end-time'){updateReserveModalPreview();}
   else if(el.id==='messager-stop-time'){if(state.messagerDraft)state.messagerDraft.stop_time=pad;syncTimePickerDom(pad,'messager-stop');syncMessagerPrecheck();}
   else if(isAdjustStop){
    const box=el.closest('.messager-adjust-box');
    const ctx=box?findAdjustContext(box.dataset.adjustSlot||''):null;
    if(ctx){ctx.draft.stop_time=pad;ctx.draft.dirty=true;syncMessagerAdjustBoxDom(box,ctx.draft,ctx.runtime);}
   }
  }
 }
});

document.addEventListener('compositionstart',()=>{composing=true;});
document.addEventListener('compositionend',event=>{
 composing=false;
 const el=event.target;
 if(el?.dataset?.control==='search'){state.query=el.value;render();}
 if(el?.dataset?.control==='group-search'){state.groupQuery=el.value;filterVisibleCheckedGroups();render();}
 if(el?.dataset?.control==='tz-search'){clearTimeout(tzSearchTimer);state.tzQuery=el.value;const list=main.querySelector('.tz-list');if(list)list.innerHTML=renderTimezoneList(state.automationDraft.schedule.timezone,state.tzQuery,state.tzShowAll);}
 if(el?.dataset?.control==='chooser-search'){state.chooser.query=el.value;const pos=el.selectionStart;drawChooser();const next=document.querySelector('#chooser-search');next?.focus();if(typeof pos==='number')next?.setSelectionRange(pos,pos);}
 flushDeferredUiUpdates();
});

function syncAutomationPreviewDom(){
 if(state.page!=='automation'||!state.automation||!state.automationDraft)return;
 const s=state.automationDraft.schedule,n=state.automationDraft.notifications;
 const extraSch=state.automationExtra||{};
 const lowRes=Boolean(state.lowResourceMode);
 const maxConc=Number(state.messagerMaxConcurrency||3);
 const steps=[
  [s.enabled?`每天 ${s.time}`:'手动触发',s.enabled],
  [extraSch.auto_retry_failed?'自动冷却补跑':'关闭',s.enabled&&extraSch.auto_retry_failed],
  [extraSch.auto_recheck?'不重发核验':'关闭',s.enabled&&extraSch.auto_recheck],
  [extraSch.auto_resume_messager?'重启自动接续':'仅当次联动',extraSch.auto_resume_messager],
  [n.enabled?(n.only_on_issues?'仅异常告警':'全量汇总'):'未启用',n.enabled],
  [lowRes?`已开启 · 并发 ${maxConc}`:`标准 · 并发 ${maxConc}`,lowRes],
 ];
 main.querySelectorAll('.pipeline-steps .pipeline-step').forEach((stepEl,idx)=>{
  const spec=steps[idx];if(!spec)return;
  stepEl.classList.toggle('is-on',Boolean(spec[1]));
  const sm=stepEl.querySelector('small');if(sm)sm.textContent=spec[0];
 });
 const advTag=main.querySelector('.automation-advanced summary .tag');
 if(advTag)advTag.textContent=[lowRes?'轻量省资源':'标准内核',extraSch.auto_retry_failed?'未发补试':'',extraSch.auto_recheck?'自动补查':'',extraSch.auto_resume_messager?'断点续发':'',`并发 ${maxConc}`].filter(Boolean).join(' · ');
 const isCloudLitePreset=Boolean(s.headless&&s.catch_up&&extraSch.auto_retry_failed&&extraSch.auto_recheck&&extraSch.auto_resume_messager&&lowRes&&maxConc===1);
 const presetBtn=main.querySelector('[data-action="apply-cloud-lite-preset"]');
 if(presetBtn){
  presetBtn.disabled=Boolean(state.status?.busy||isCloudLitePreset);
  presetBtn.innerHTML=icon('shield')+(isCloudLitePreset?'已应用低配云端省资源配置':'一键套用低配云端推荐配置');
 }
}

document.addEventListener('input',event=>{
 const el=event.target;
 if(el?.id==='qr-2fa-password'){
  const curErr=String(state.qrLogin?.password_error||'');
  if(curErr)qrDismissedPwdErr=curErr;
  if(state.qrLogin){state.qrLogin.password_error='';delete state.qrLogin._localPwdErr;}
  const errEl=modal?.querySelector('#qr-pwd-error');
  if(errEl){errEl.hidden=true;errEl.textContent='';}
  return;
 }
 if(el.dataset.schedule){
  const key=el.dataset.schedule;
  state.automationDraft.schedule[key]=el.type==='checkbox'?el.checked:el.value;
  if(key==='timezone'){
   const badge=main.querySelector('[data-tz-badge]');
   if(badge){const off=tzOffset(el.value);badge.textContent=off;badge.hidden=!off;}
  }
  if(key==='time'&&state.openPicker==='time')syncTimePickerDom(el.value);
  if(key==='time'||key==='enabled')syncScheduleConflictDom();
  markAutomationDirty();syncAutomationPreviewDom();
  if(el.type==='checkbox'&&key==='enabled')el.closest('.panel')?.classList.toggle('is-disabled-module',!el.checked);
 }
 if(el.dataset.control==='tz-search'){
  state.tzQuery=el.value;
  if(!composing){
   clearTimeout(tzSearchTimer);
   tzSearchTimer=setTimeout(()=>{
    const list=main.querySelector('.tz-list');
    if(list&&state.automationDraft)list.innerHTML=renderTimezoneList(state.automationDraft.schedule.timezone,state.tzQuery,state.tzShowAll);
   },150);
  }
 }
 if(el.dataset.scheduleScope){state.openPicker=null;state.automationScope=el.dataset.scheduleScope;state.automationDraft.schedule.accounts=state.automationScope==='all'?[]:(state.automationDraft.schedule.accounts.length?state.automationDraft.schedule.accounts:(state.status?.accounts||[]).map(a=>a.name));markAutomationDirty();render();}
 if(el.dataset.scheduleAccount){const names=new Set(state.automationDraft.schedule.accounts);el.checked?names.add(el.dataset.scheduleAccount):names.delete(el.dataset.scheduleAccount);state.automationDraft.schedule.accounts=[...names];markAutomationDirty();}
 if(el.dataset.notification){
  state.automationDraft.notifications[el.dataset.notification]=el.checked;
  markAutomationDirty();syncAutomationPreviewDom();
  if(el.dataset.notification==='enabled')el.closest('.panel')?.classList.toggle('is-disabled-module',!el.checked);
 }
 if(el.dataset.scheduleExtra&&state.automationExtra){
  state.automationExtra[el.dataset.scheduleExtra]=el.checked;
  markAutomationDirty();syncAutomationPreviewDom();
 }
 if(el.dataset.lowResource){
  state.lowResourceMode=el.checked;
  markAutomationDirty();syncAutomationPreviewDom();
 }
 if(el.dataset.notificationExtra==='messager_alerts'&&state.automationDraft){
  state.automationDraft.messagerAlerts=el.checked;
  markAutomationDirty();syncAutomationPreviewDom();
 }
 if(el.dataset.autoUpdate&&state.autoUpdate){
  const k=el.dataset.autoUpdate;
  state.autoUpdate[k]=el.type==='checkbox'?el.checked:(el.value===''?'':Number(el.value));
  if(k==='enabled'){
   const sel=main.querySelector('#auto-update-interval');
   if(sel)sel.disabled=!el.checked;
   const autoApply=main.querySelector('input[data-auto-update="apply_automatically"]');
   if(autoApply)autoApply.disabled=!el.checked;
  }
  markAutomationDirty();
 }
 if(el.dataset.maxConcurrency){
  const rawConc=el.value===''?3:Number(el.value);
  state.messagerMaxConcurrency=Number.isFinite(rawConc)?Math.max(1,Math.min(10,Math.round(rawConc))):3;
  markAutomationDirty();syncAutomationPreviewDom();
 }
 if(el.dataset.cloudIncludeMessager){
  state.cloudExportIncludeMessager=el.checked;
 }
 if(el.dataset.cloudIncludeHistory){
  state.cloudExportIncludeHistory=el.checked;
 }
 if(el.id==='serverchan-key'){
  state.automationKey=el.value.trim();
  if(state.automationKey&&state.automationClearKey){
   state.openPicker=null;
   state.automationClearKey=false;
   if(state.prevNotifyEnabled)state.automationDraft.notifications.enabled=true;
   state.prevNotifyEnabled=false;
   render();
  }
  markAutomationDirty();
 }
 if(el.dataset.control==='search'){state.query=el.value;if(!composing)render();}
 if(el.dataset.control==='group-search'){state.groupQuery=el.value;if(!composing){filterVisibleCheckedGroups();render();}}
 if(el.dataset.control==='chooser-search'){state.chooser.query=el.value;if(!composing){const pos=el.selectionStart;drawChooser();const next=document.querySelector('#chooser-search');next?.focus();if(typeof pos==='number')next?.setSelectionRange(pos,pos);}}
 if(el.dataset.accountName!==undefined){
  const idx=Number(el.dataset.accountName);
  const acc=state.draft.accounts[idx];
  if(acc){
   acc.name=el.value;
   const cardTitle=main.querySelectorAll('.account-card h3')[idx];
   if(cardTitle)cardTitle.innerHTML=`${esc(acc.name)}${acc.enabled===false?' <span class="tag tag-muted">已停用</span>':''}`;
  }
  markDirty();
 }
 if(el.dataset.accountProxy!==undefined){
  const acc=state.draft.accounts[Number(el.dataset.accountProxy)];
  if(acc){const v=el.value.trim();if(v)acc.web_proxy=v;else delete acc.web_proxy;markDirty();}
 }
 if(el.dataset.accountEnabled!==undefined){
  const acc=state.draft.accounts[Number(el.dataset.accountEnabled)];
  if(acc){if(el.checked)delete acc.enabled;else acc.enabled=false;markDirty();render();}
 }
 if(el.dataset.delay){
  const [type,side]=el.dataset.delay.split(':'),key=type+'_delay_seconds',def=type==='account'?[0,0]:[1,3];
  const row=el.closest('.actions'),inputs=row?[...row.querySelectorAll(`[data-delay^="${type}:"]`)]:[];
  if(inputs.length===2&&inputs.every(inp=>inp.value.trim()==='')){delete state.draft[key];}
  else{
   const values=range(state.draft[key],def);
   const idx=Number(side),raw=el.value.trim();
   values[idx]=raw===''?def[idx]:Number(raw);
   if(raw===''&&values[0]>values[1]){values[idx]=values[1-idx];}
   state.draft[key]=values;
  }
  markDirty();
 }
 if(el.dataset.global){
  const key=el.dataset.global;
  if(key.endsWith('_keywords')){const list=words(el.value);if(list.length)state.draft[key]=list;else delete state.draft[key];}
  else if(key==='web_proxy'||key==='web_proxy_host'||key==='web_browser_channel'){const v=el.value.trim();if(v)state.draft[key]=v;else delete state.draft[key];if(key!=='web_browser_channel'){++reqSeq.proxyDraft;state.draftProxyCheckResult=null;const resEl=document.querySelector('#proxy-check-result');if(resEl)resEl.innerHTML='';}}
  else if(key==='reply_wait_seconds'){const v=el.value.trim();if(v==='')delete state.draft.reply_wait_seconds;else state.draft[key]=Number(v);}
  else if(key==='reply_mode'){if(el.value==='reply_only'&&!state.cfg?.reply_mode)delete state.draft.reply_mode;else state.draft.reply_mode=el.value;}
  else state.draft[key]=el.type==='checkbox'?el.checked:el.type==='number'?(el.value.trim()===''?null:Number(el.value)):el.value;
  markDirty();
 }
 if(el.dataset.editor){
  const key=el.dataset.editor;
  if(state.editor.lastError){state.editor.lastError='';const errEl=modal.querySelector('#editor-error');if(errEl){errEl.hidden=true;errEl.textContent='';}}
  if(key==='enabled'){if(el.checked)delete state.editor.group.enabled;else state.editor.group.enabled=false;}
  else if(key==='reply_wait_seconds'){const v=el.value.trim();if(v==='')delete state.editor.group.reply_wait_seconds;else state.editor.group.reply_wait_seconds=v;}
  else state.editor.group[key]=el.type==='checkbox'?el.checked:key.endsWith('_keywords')?words(el.value):el.value;
  if(key==='share_group'){const box=modal.querySelector('[data-editor="primary"]');if(box){const has=!!el.value.trim();box.disabled=!has;if(!has){box.checked=false;delete state.editor.group.primary;}}}
  if(key==='topic')delete state.editor.group.topic_id;
  if(key==='chat'){
   const normChat=String(el.value||'').trim().replace(/^#/,'');
   const orig=state.editor.origTarget;
   const wasLoading=Boolean(state.editor.topicsLoading);
   if(orig&&orig.chat&&normChat===orig.chat){
    if(orig.is_forum!==undefined)state.editor.group.is_forum=orig.is_forum;else delete state.editor.group.is_forum;
    if(orig.topic!==undefined)state.editor.group.topic=orig.topic;else delete state.editor.group.topic;
    if(orig.topic_id!==undefined)state.editor.group.topic_id=orig.topic_id;else delete state.editor.group.topic_id;
    state.editor.topics=null;state.editor.topicsError='';state.editor.topicRequest=null;state.editor.topicsLoading=false;state.editor.topicsRemotePending=false;state.editor.chatChanged=false;
    const tf=modal.querySelector('.topic-field');if(tf)tf.outerHTML=topicEditor(state.editor);
   }else{
    const hadTopicUI=Boolean(state.editor.group.is_forum||state.editor.group.topic||state.editor.topics||state.editor.topicsError||wasLoading);
    const wasPrivate=Boolean(modal.querySelector('.topic-field .topic-normal')?.textContent?.includes('私聊'));
    const isNowPrivate=/^#?[1-9]\d*$/.test(normChat);
    delete state.editor.group.topic;delete state.editor.group.topic_id;delete state.editor.group.is_forum;state.editor.topics=null;state.editor.topicsError='';state.editor.topicRequest=null;state.editor.topicsLoading=false;state.editor.topicsRemotePending=false;state.editor.chatChanged=true;
    if(hadTopicUI||wasPrivate!==isNowPrivate){
     const tf=modal.querySelector('.topic-field');if(tf)tf.outerHTML=topicEditor(state.editor);
    }else{
     const loadBtn=modal.querySelector('#load-topics');
     if(loadBtn)loadBtn.disabled=Boolean(state.editor.topicsLoading||!normChat);
    }
   }
  }
 }
 if(el.dataset.actionField){
  const key=el.dataset.actionField;
  if(state.editor?.lastError){state.editor.lastError='';const errEl=modal.querySelector('#editor-error');if(errEl){errEl.hidden=true;errEl.textContent='';}}
  const action=state.editor.actions[Number(el.dataset.index)];
  action[key]=key==='button_message'||(key==='click_button'&&action.method==='button_only')?el.value:normalizeValue(el.value);
 }
 if(el.dataset.messager&&state.messagerDraft){
  const key=el.dataset.messager;
  if(el.type==='checkbox'){
   state.messagerDraft[key]=el.checked;
   if(key==='windows_enabled'){
    state.messagerDraft.mode=el.checked?'window':'interval';
    if(el.checked&&!(state.messagerDraft.windows||[]).length){
     state.messagerDraft.windows=[{id:'win-1',start_time:'20:00',end_time:'22:00',count:Number(state.messagerDraft.total_count)||30,min_count:0,schedule_mode:'manual',daily_enabled:false,once_enabled:false}];
    }
    state.openPicker=null;
    renderMessagerWindowsOnly();
    return;
   }
   if(key==='delete_after_enabled'){
    const delBody=main.querySelector('[data-messager-delete-body]');
    if(delBody)delBody.hidden=!el.checked;
    syncMessagerPrecheck();
    return;
   }
   if(key==='stop_time_enabled'){
    const stopBody=main.querySelector('[data-messager-stop-body]');
    if(stopBody)stopBody.hidden=!el.checked;
    if(!el.checked&&state.openPicker==='messager-stop')closePickerDom();
    syncMessagerPrecheck();
    return;
   }
   if(key==='max_per_minute_enabled'){
    const mpmBody=main.querySelector('[data-messager-rate-limit-body]');
    if(mpmBody)mpmBody.hidden=!el.checked;
    const mpmInp=main.querySelector('#messager-max-per-minute');
    if(mpmInp)mpmInp.disabled=!el.checked;
    if(el.checked&&(!Number.isInteger(Number(state.messagerDraft.max_per_minute))||Number(state.messagerDraft.max_per_minute)<MESSAGER_MIN_MAX_PER_MINUTE)){
     state.messagerDraft.max_per_minute=5;
     if(mpmInp)mpmInp.value='5';
    }
    syncMessagerPrecheck();
    return;
   }
  }else if(el.type==='radio'){
   if(el.checked)state.messagerDraft[key]=el.value;
  }else if(el.type==='number'){
   state.messagerDraft[key]=el.value===''?'':Number(el.value);
  }else if(key==='account'||key==='corpus_file'){
   return;
  }else{
   state.messagerDraft[key]=el.value;
   if(key==='stop_time'&&state.openPicker==='messager-stop')syncTimePickerDom(el.value,'messager-stop');
   if(key==='chat'){
    const wasRemoteScan=Boolean(state.messagerTopicsLoading&&state.status?.scanning);
    state.messagerDraft.topic='';state.messagerDraft.topic_id='';state.messagerDraft.is_forum=false;
    state.messagerTopics=null;state.messagerTopicsError='';state.messagerTopicReq=null;state.messagerTopicsLoading=false;
    if(wasRemoteScan)api('/api/cancel',{}).catch(()=>{});
    state.messagerProbe=null;renderMessagerProbeOnly();renderMessagerTopicsOnly();
   }
  }
  syncMessagerPrecheck();
 }
 if(el.dataset.messagerWin&&state.messagerDraft){
  const idx=Number(el.dataset.winIndex),key=el.dataset.messagerWin;
  const win=(state.messagerDraft.windows||[])[idx];
  if(win){
   if(el.type==='checkbox'){
    win[key]=el.checked;
    if(key==='daily_enabled'||key==='once_enabled'){
     const otherKey=key==='daily_enabled'?'once_enabled':'daily_enabled';
     if(el.checked){
      win[otherKey]=false;
      win.schedule_mode=key==='daily_enabled'?'daily':'once';
      if((state.messagerDraft.windows||[]).length===1&&(!Number.isInteger(Number(win.count))||Number(win.count)<1)){
       win.count=Number(state.messagerDraft.total_count)||30;
       const cEl=main.querySelector(`#messager-win-count-${idx}`);
       if(cEl)cEl.value=String(win.count);
      }
     }else{
      win.schedule_mode=win[otherKey]?(otherKey==='daily_enabled'?'daily':'once'):'manual';
     }
     const card=el.closest('.messager-window-card');
     const peerCb=card?.querySelector(`input[data-messager-win="${otherKey}"]`);
     if(peerCb)peerCb.checked=false;
     state.messagerDraft.daily_enabled=(state.messagerDraft.windows||[]).some(w=>w.daily_enabled);
     state.messagerDraft.once_enabled=(state.messagerDraft.windows||[]).some(w=>w.once_enabled);
    }
   }else if(el.type==='number'){
    win[key]=el.value===''?'':Number(el.value);
    if(key==='count'&&Number.isInteger(win[key])&&win[key]>=1){
     const maxTotal=Number(state.messager?.guardrails?.max_total_count)||MESSAGER_MAX_TOTAL;
     const winSum=(state.messagerDraft.windows||[]).reduce((acc,w)=>acc+(Number.isInteger(Number(w?.count))&&String(w?.count)!==''?Number(w.count):0),0);
     if(winSum>(Number(state.messagerDraft.total_count)||0)&&winSum<=maxTotal){
      state.messagerDraft.total_count=winSum;
      const totalEl=main.querySelector('#messager-total');
      if(totalEl)totalEl.value=String(winSum);
     }
    }
   }else{
    win[key]=el.value;
    if((key==='start_time'||key==='end_time')&&state.openPicker===el.id)syncTimePickerDom(el.value,el.id);
   }
  }
  syncMessagerPrecheck();
 }
 if(el.closest('#messager-reserve-form')&&['start_time','end_time','schedule_mode','weekdays','random_start'].includes(el.name)){
  updateReserveModalPreview();
 }
 if(el.closest('#messager-auth-import-form')){
  state.messagerAuthErr='';
  const authErr=modal.querySelector('#messager-auth-err');
  if(authErr){authErr.hidden=true;authErr.textContent='';}
 }
 if(el.id==='remote-url-input'){
  updateRemoteMobileModal();
 }
 if(el.dataset.adjustField){
  const slotKey=el.dataset.adjustSlot||'';
  const fieldKey=el.dataset.adjustField;
  const ctx=findAdjustContext(slotKey);
  if(ctx){
   const {runtime,draft}=ctx;
   if(el.type==='checkbox')draft[fieldKey]=el.checked;
   else if(el.type==='number')draft[fieldKey]=el.value===''?'':Number(el.value);
   else draft[fieldKey]=el.value;
   draft.dirty=true;
   syncMessagerAdjustBoxDom(el.closest('.messager-adjust-box'),draft,runtime);
  }
 }
});

document.addEventListener('change',event=>{
 const el=event.target;
 if(el.dataset.maxConcurrency!==undefined){
  el.value=String(state.messagerMaxConcurrency);
  return;
 }
 if(el.dataset.adjustField){
  const slotKey=el.dataset.adjustSlot||'';
  const fieldKey=el.dataset.adjustField;
  const ctx=findAdjustContext(slotKey);
  if(ctx){
   const {runtime,draft}=ctx;
   if(el.type==='checkbox')draft[fieldKey]=el.checked;
   else if(el.type==='number')draft[fieldKey]=el.value===''?'':Number(el.value);
   else draft[fieldKey]=el.value;
   draft.dirty=true;
   syncMessagerAdjustBoxDom(el.closest('.messager-adjust-box'),draft,runtime);
  }
  return;
 }
 if(el.dataset.messager==='corpus_file'&&state.messagerDraft){
  const fid=String(el.value||'').trim();
  const cfEntry=fid?(state.messager?.corpus_files||[]).find(f=>String(f.id)===fid):null;
  state.messagerDraft.corpus_file=fid;
  state.messagerDraft.corpus_file_name=cfEntry?.name||'';
  state.messagerDraft.corpus_file_count=Number(cfEntry?.line_count||0);
  render();return;
 }
 if(el.id==='messager-corpus-files-input'&&el.files?.length&&state.messagerDraft){
  const files=[...el.files];el.value='';
  const targetDraft=state.messagerDraft;
  const targetPresetId=targetDraft.id||'';
  if(state.uploadingCorpusFiles)return;
  state.uploadingCorpusFiles=true;
  const upBtn=main.querySelector('[data-action="messager-upload-corpus-files"]');
  const cfSel=main.querySelector('#messager-corpus-file');
  const origBtnHtml=upBtn?upBtn.innerHTML:'';
  if(upBtn){upBtn.disabled=true;upBtn.textContent='正在上传…';}
  if(cfSel)cfSel.disabled=true;
  (async()=>{
   const fd=new FormData();
   for(const f of files)fd.append('files',f,f.name);
   const tok=getSavedToken();
   const resp=await fetch('/api/messager/corpus_files/upload',{method:'POST',headers:{'X-Requested-With':'fetch','X-Token':tok},body:fd});
   if(resp.status===401){handleUnauthorized(tok);throw new Error('请输入有效访问令牌');}
   const res=await resp.json().catch(()=>({error:'上传响应异常，请查看运行日志'}));
   if(!resp.ok||res.ok===false)throw new Error(res.error||`上传失败 (${resp.status})`);
   if(state.messager)state.messager.corpus_files=res.corpus_files||[];
   const firstUploaded=Array.isArray(res.uploaded)&&res.uploaded[0];
   // 仅当用户仍停留在同一发言方案草稿时才自动绑定新上传语料，避免串改
   const sameCtx=state.messagerDraft===targetDraft&&String(state.messagerDraft?.id||'')===targetPresetId;
   if(firstUploaded?.id&&sameCtx){
    state.messagerDraft.corpus_file=firstUploaded.id;
    state.messagerDraft.corpus_file_name=firstUploaded.name||'';
    state.messagerDraft.corpus_file_count=Number(firstUploaded.line_count||0);
   }
   await refreshStatus();
   state.uploadingCorpusFiles=false;
   if(state.page==='messager')render();
   const upCnt=Array.isArray(res.uploaded)?res.uploaded.length:files.length;
   const skipLong=Number(res.skipped_too_long||0);
   const warns=Array.isArray(res.warnings)?res.warnings.filter(Boolean):[];
   const extraMsg=[skipLong>0?`已自动跳过 ${skipLong} 行超长（>500 字）内容`:'',...warns].filter(Boolean).join('；');
   notify(`已上传 ${upCnt} 份语料 TXT${firstUploaded&&sameCtx?`并切换至「${firstUploaded.name}（${firstUploaded.line_count} 条）」`:''}${extraMsg?`（${extraMsg}）`:''}`,warns.length?'warn':false);
  })().catch(e=>notify('上传语料 TXT 失败：'+e.message,true)).finally(()=>{
   state.uploadingCorpusFiles=false;
   const msgBusy=isDraftAccountActive();
   if(upBtn?.isConnected){upBtn.disabled=msgBusy;if(origBtnHtml)upBtn.innerHTML=origBtnHtml;}
   if(cfSel?.isConnected)cfSel.disabled=msgBusy;
  });
  return;
 }
 if(el.id==='messager-ignore-windows'||el.id==='messager-save-before-start'){
  updateStartMessagerModal();
  return;
 }
 if(el.id==='reserve-preset-id'){
  const tasks=state.messager?.tasks||[];
  const picked=tasks.find(t=>t.id===el.value);
  if(picked)showModal(messagerReserveModalHtml(tasks,picked.id),'预约发言任务');
  return;
 }
 if(el.closest('#messager-reserve-form')&&(['schedule_mode','weekdays','random_start','start_time','end_time'].includes(el.name)||el.id==='reserve-save-before-submit')){
  updateReserveModalPreview();
  return;
 }
 if(el.id==='remote-url-select'){
  const inp=modal.querySelector('#remote-url-input');
  if(inp)inp.value=el.value;
  updateRemoteMobileModal();
  return;
 }
 if(el.id==='remote-include-token'||el.id==='remote-url-input'){
  updateRemoteMobileModal();
  return;
 }
 if(el.dataset.messager==='account'&&state.messagerDraft){
  const prevAcc=state.messagerDraft.account||'';
  const nextAcc=el.value;
  if(nextAcc!==prevAcc){
   const prevWasActive=Boolean(prevAcc&&activeMessagerAccountsSet().has(prevAcc));
   const boundPreset=state.messagerDraft.id?(state.messager?.tasks||[]).find(t=>t.id===state.messagerDraft.id):null;
   const boundToPrevAcc=Boolean(boundPreset&&boundPreset.account===prevAcc);
   state.messagerDraft.account=nextAcc;
   if(prevWasActive||boundToPrevAcc){
    state.messagerDraft.id='';
    resetMessagerTransientContext({clearTarget:true});
    notify(`已切换为账号「${nextAcc}」的新草稿（已解绑原账号预设与目标群聊，避免误覆写）`);
   }else{
    resetMessagerTransientContext();
   }
  }
  render();return;
 }
 if(el.dataset.messager==='chat'&&state.messagerDraft){
  const v=el.value.trim().replace(/^#/,'');
  const nextBtn=lastPointerDownEl?.closest?.('button');
  const nextClickAct=nextBtn?.dataset?.action||'';
  const skipAutoTopic=['messager-open-chooser','messager-probe-target','messager-load-topics','close-modal','save-messager-preset','messager-save-new-preset','start-messager','new-messager-draft','messager-open-reserve','load-messager-preset'].includes(nextClickAct)||nextBtn?.type==='submit';
  const liveAcc=(state.status?.accounts||[]).find(a=>a.name===state.messagerDraft.account);
  const loggedIn=!liveAcc||liveAcc.status==='上次已登录';
  const isRemoteGroup=v.startsWith('-');
  if(!skipAutoTopic&&/^-?\d+$/.test(v)&&state.messagerDraft.account&&!(isRemoteGroup&&(!loggedIn||state.status?.busy))){
   loadMessagerTopics().catch(e=>notify(e.message,true));
  }else{
   renderMessagerTopicsOnly();
  }
 }
 if(el.hasAttribute('data-messager-quick')&&state.messagerDraft){
  const [chatVal,tidVal]=String(el.value||'').split('::');
  if(!chatVal)return;
  const accounts=(state.cfg?.accounts?.length?state.cfg.accounts:[])||[];
  const acc=accounts.find(a=>a.name===state.messagerDraft.account);
  const g=acc?.groups?.find(x=>String(x.chat)===chatVal&&String(x.topic_id||'')===(tidVal||''));
  if(!g)return;
  Object.assign(state.messagerDraft,{chat:String(g.chat),title:g.title||'',folder:g.folder||'',is_forum:Boolean(g.is_forum||g.topic),topic:g.topic||'',topic_id:g.topic_id||''});
  resetMessagerTransientContext();
  render();
  const liveAcc=(state.status?.accounts||[]).find(a=>a.name===state.messagerDraft.account);
  const loggedIn=!liveAcc||liveAcc.status==='上次已登录';
  if(String(g.chat).startsWith('-')&&loggedIn&&!state.status?.busy&&((state.messagerDraft.is_forum&&!state.messagerDraft.topic_id)||(g.is_forum===undefined&&!g.topic))){
   loadMessagerTopics(false).catch(e=>notify(e.message,true));
  }
  return;
 }
 if(el.hasAttribute('data-messager-topic-choice')&&state.messagerDraft){
  const t=state.messagerTopics?.topics?.find(item=>item.id===el.value);
  if(t){state.messagerDraft.topic=t.title;state.messagerDraft.topic_id=t.id;}
  else if(el.value!=='__existing'){state.messagerDraft.topic='';state.messagerDraft.topic_id='';}
  state.messagerProbe=null;renderMessagerProbeOnly();
  renderMessagerTopicsOnly();
  main.querySelector('#messager-topic-select')?.focus();
  return;
 }
 if(el.id==='messager-txt-file'&&el.files[0]&&state.messagerDraft){
  const file=el.files[0];el.value='';
  const targetDraft=state.messagerDraft;
  const targetPresetId=targetDraft.id||'';
  if(state.importingMessagerTxt)return;
  state.importingMessagerTxt=true;
  file.text().then(rawText=>{
   if(state.messagerDraft!==targetDraft||String(state.messagerDraft?.id||'')!==targetPresetId)return;
   const added=parseMessagerMessages(rawText);
   if(!added.length){notify('所选文本文件没有有效的非空发言行',true);return;}
   const maxPool=Number(state.messager?.guardrails?.max_messages_pool)||MESSAGER_MAX_POOL;
   const merged=cleanMessagerMessages([state.messagerDraft.messagesText||'',added.join('\n')].filter(Boolean).join('\n'));
   const mergedLines=parseMessagerMessages(merged.text);
   const truncated=mergedLines.length>maxPool;
   const finalText=truncated?mergedLines.slice(0,maxPool).join('\n'):merged.text;
   state.messagerDraft.messagesText=finalText;
   const ta=main.querySelector('#messager-messages');
   if(ta)ta.value=finalText;
   syncMessagerPrecheck();
   notify(truncated?`已导入并去重合并，超出 ${maxPool} 条上限部分已截取`:`已导入并去重合并，当前共 ${merged.afterCount} 条唯一语料`);
  }).catch(e=>notify('读取文本失败：'+e.message,true)).finally(()=>{state.importingMessagerTxt=false;});
  return;
 }
 if(el.dataset.actionImageFile!==undefined&&el.files[0]&&state.editor){
  const actIdx=Number(el.dataset.actionImageFile),file=el.files[0];el.value='';
  const targetEditor=state.editor;
  const act=targetEditor.actions?.[actIdx];if(!act)return;
  const upBtn=modal.querySelector(`[data-action="upload-action-image"][data-index="${actIdx}"]`);
  if(upBtn)upBtn.disabled=true;
  uploadFile('/api/images/upload',file).then(res=>{
   if(state.editor!==targetEditor||!modal.open||!targetEditor.actions?.includes(act))return;
   targetEditor.lastError='';
   const list=words(lines(act.image||''));
   if(!list.includes(res.path))list.push(res.path);
   act.image=list.length===1?list[0]:list;
   drawEditor();
   notify('图片已上传并加入动作列表');
  }).catch(err=>notify('上传图片失败：'+err.message,true)).finally(()=>{if(upBtn?.isConnected)upBtn.disabled=false;});
  return;
 }
 if(el.dataset.actionField==='image'&&state.editor){
  const actIdx=Number(el.dataset.index);
  const act=state.editor.actions?.[actIdx];
  const host=modal.querySelector(`[data-action-image-preview="${actIdx}"]`);
  if(act&&host){
   host.innerHTML=imagePreviewStripHtml(act.image,actIdx);
   hydrateAuthImages(host);
  }
  return;
 }
 if(el.dataset.editor==='chat'){
  const v=el.value.trim().replace(/^#/,'');
  const nextBtn=lastPointerDownEl?.closest?.('button');
  const nextClickAct=nextBtn?.dataset?.action||'';
  const viaEnter=Boolean(state.editor&&Date.now()-(state.editor._enterSubmitAt||0)<450);
  const skipAutoTopic=viaEnter||['close-modal','open-chooser','load-topics'].includes(nextClickAct)||nextBtn?.type==='submit';
  const curAcc=state.draft?.accounts?.[state.accountIndex];
  const origName=curAcc?state.origins.get(curAcc):'';
  const accSaved=Boolean(origName&&origName===curAcc?.name);
  const liveAcc=(state.status?.accounts||[]).find(a=>a.name===(origName||curAcc?.name));
  const loggedIn=!liveAcc||liveAcc.status==='上次已登录';
  if(/^-?\d+$/.test(v)){
   const isRemoteGroup=v.startsWith('-');
   if(skipAutoTopic||(isRemoteGroup&&(!loggedIn||!accSaved||state.status?.busy))){
    if(state.editor?.chatChanged){state.editor.chatChanged=false;patchEditorTopicField(state.editor);}
   }else{
    loadEditorTopics().catch(e=>{
     if(state.editor?.chatChanged){state.editor.chatChanged=false;patchEditorTopicField(state.editor);}
     notify(e.message,true);
    });
   }
  }else if(state.editor?.chatChanged){
   state.editor.chatChanged=false;patchEditorTopicField(state.editor);
  }
 }
 if(el.hasAttribute('data-topic-choice')){if(state.editor)state.editor.lastError='';const topic=state.editor.topics?.topics.find(item=>item.id===el.value);if(topic){state.editor.group.topic=topic.title;state.editor.group.topic_id=topic.id;}else if(el.value!=='__existing'){delete state.editor.group.topic;delete state.editor.group.topic_id;}drawEditor();document.querySelector('#editor-topic')?.focus();}
 if(['kindFilter','methodFilter','structureFilter','systemFilter'].includes(el.dataset.classification)){state[el.dataset.classification]=el.value;render();}
 if(el.dataset.control==='account-filter'){
  state.accountFilter=el.value;
  if(el.value){
   const accRows=new Set(flatten(state.status).filter(r=>r.account===el.value).map(r=>keyOf(r)));
   for(const k of [...state.checkedOverview]){if(!accRows.has(k))state.checkedOverview.delete(k);}
  }
  render();
 }
 if(el.dataset.control==='stats-days'){
  const prevDays=state.statsDays;
  state.statsDays=Number(el.value);
  loadStats().catch(e=>{state.statsDays=prevDays;if(state.page==='stats'&&state.stats)render();notify(e.message,true);});
 }
 if(el.dataset.control==='log-level'){readLogForm();state.logLevel=el.value;loadLogs().catch(e=>notify(e.message,true));}
 if(el.dataset.control==='log-follow'){state.logAutoFollow=el.checked;if(el.checked)scrollLogsBottom();}
 if(el.closest('#history-filters')&&(el.tagName==='SELECT'||el.type==='date')){
  const prevPage=state.historyPage,prevFilter=copy(state.historyFilter);
  readHistoryForm();state.historyPage=1;
  loadHistory().catch(e=>{state.historyPage=prevPage;state.historyFilter=prevFilter;if(state.page==='history'&&state.history)render();notify(e.message,true);});
 }
 if(el.dataset.control==='chooser-folder'){state.chooser.folder=el.value;openChooser().catch(e=>notify(e.message,true));}
 if(el.dataset.chooseCheck!==undefined){el.checked?state.chooser.checked.add(el.dataset.chooseCheck):state.chooser.checked.delete(el.dataset.chooseCheck);drawChooser();}
 if(el.dataset.overviewCheck!==undefined){el.checked?state.checkedOverview.add(el.dataset.overviewCheck):state.checkedOverview.delete(el.dataset.overviewCheck);syncOverviewSelectionDom();}
 if(el.dataset.control==='select-all-overview'||el.dataset.control==='select-all-overview-mobile'){const visible=[...main.querySelectorAll('[data-overview-check]:not(:disabled)')].map(x=>x.dataset.overviewCheck);visible.forEach(k=>el.checked?state.checkedOverview.add(k):state.checkedOverview.delete(k));syncOverviewSelectionDom();}
 if(el.dataset.groupCheck!==undefined){el.checked?state.checkedGroups.add(Number(el.dataset.groupCheck)):state.checkedGroups.delete(Number(el.dataset.groupCheck));syncAccountsGroupSelectionDom();}
 if(el.dataset.control==='select-all-groups'){const visible=[...main.querySelectorAll('[data-group-check]')].map(x=>Number(x.dataset.groupCheck));visible.forEach(i=>el.checked?state.checkedGroups.add(i):state.checkedGroups.delete(i));syncAccountsGroupSelectionDom();}
 if(el.dataset.systemPrimary!==undefined){state.draft.accounts[state.accountIndex].groups.filter(g=>g.share_group===el.dataset.systemPrimary).forEach(g=>{if(el.value&&String(g.chat)===el.value)g.primary=true;else delete g.primary;});markDirty();render();return;}
 if(el.dataset.actionMethod!==undefined){
  if(state.editor)state.editor.lastError='';
  const act=state.editor.actions[Number(el.dataset.actionMethod)];
  act.method=el.value;
  if(!['image_only','button_only'].includes(act.method)&&(act.message===undefined||act.message===null||(typeof act.message==='string'&&!act.message.trim()))){
   act.message='签到';
  }
  if(act.method==='button_only'&&act.click_button!==undefined){
   if(Array.isArray(act.click_button))act.click_button=String(act.click_button.find(x=>String(x||'').trim())||'').trim();
   else if(typeof act.click_button==='string'&&act.click_button.includes('\n'))act.click_button=String(act.click_button.split('\n').find(x=>x.trim())||'').trim();
  }
  drawEditor();
 }
 if(el.id==='config-file'&&el.files[0]){
  const file=el.files[0];el.value='';
  const ep=authEpoch;
  file.text().then(async text=>{
   const {cfg}=await api('/api/config/parse',{text});
   if(ep!==authEpoch||state.authBlockedMsg||!state.cfg)return;
   if(!cfg.schedule&&state.cfg?.schedule){
    const sch=copy(state.cfg.schedule);
    const validNames=new Set((cfg.accounts||[]).map(a=>a.name));
    if(Array.isArray(sch.accounts)&&sch.accounts.length){
     sch.accounts=sch.accounts.filter(n=>validNames.has(n));
     if(!sch.accounts.length)sch.enabled=false;
    }
    if(sch.enabled&&!cfg.accounts.some(a=>(a.groups||[]).length&&(!sch.accounts?.length||sch.accounts.includes(a.name))))sch.enabled=false;
    cfg.schedule=sch;
   }
   if(!cfg.notifications&&state.cfg?.notifications)cfg.notifications=copy(state.cfg.notifications);
   for(const hostKey of ['gui_host','gui_port','gui_public_url','auto_update','messager_max_concurrency']){
    if(cfg[hostKey]===undefined&&state.cfg?.[hostKey]!==undefined)cfg[hostKey]=copy(state.cfg[hostKey]);
   }
   state.draft=cfg;state.origins=new WeakMap();
   cfg.accounts.forEach(a=>{a.groups??=[];if(state.cfg?.accounts?.some(old=>old.name===a.name))state.origins.set(a,a.name);});
   state.accountIndex=0;state.checkedGroups.clear();state.groupQuery='';markDirty();render();
   notify('配置已导入草稿（已保留未包含的定时与通知设置），保存前请核对');
  }).catch(e=>{if(ep===authEpoch&&!state.authBlockedMsg)notify(e.message,true);});
 }
 if(el.id==='cloud-bundle-file'&&el.files[0]){
  const file=el.files[0];el.value='';
  if(!file.name.toLowerCase().endsWith('.zip')){notify('请选择导出的 .zip 云端迁移数据包',true);return;}
  const ep=authEpoch;
  state.importingCloud=true;render();
  (async()=>{
   try{
    const fd=new FormData();
    fd.append('file',file);
    const reqTok=getSavedToken();
    const resp=await fetch('/api/cloud/import',{method:'POST',headers:{'X-Requested-With':'fetch','X-Token':reqTok},body:fd});
    if(resp.status===401){handleUnauthorized(reqTok);throw new Error('请输入访问令牌');}
    const res=await resp.json().catch(()=>({error:'导入响应异常，请查看运行日志'}));
    if(!resp.ok||res.ok===false)throw new Error(res.error||`导入失败 (${resp.status})`);
    if(ep!==authEpoch||state.authBlockedMsg)return;
    await Promise.allSettled([loadConfig(true),loadAutomation(true),loadMessager(true),refreshStatus()]);
    if(ep!==authEpoch||state.authBlockedMsg)return;
    if(state.accountFilter&&!(state.cfg?.accounts||[]).some(a=>a.name===state.accountFilter))state.accountFilter='';
    state.groupQuery='';
    state.checkedGroups.clear();
    state.checkedOverview.clear();
    if(state.selected&&!flatten(state.status).some(r=>keyOf(r)===state.selected))state.selected=null;
    const adapts=Array.isArray(res.adaptations)?res.adaptations:[];
    const adaptHtml=adapts.length?`<div class="plan-list"><p><strong>云端自动适配记录</strong></p>${adapts.map(x=>`<p>• ${esc(x)}</p>`).join('')}</div>`:'';
    const missImgs=Array.isArray(res.missing_images)?res.missing_images:[];
    const missHtml=missImgs.length?`<div class="evidence-block draft-warning"><div class="eyebrow">部分引用图片未在迁移包内（请按需补传）</div><p class="small-note">${missImgs.map(x=>esc(x)).join('、')}</p></div>`:'';
    showModal(`<div class="dialog-heading"><h2>云端迁移数据包导入成功</h2>${button('close-modal','关闭',{kind:'dialog-close',iconName:'close'})}</div><p class="muted">已安全校验并恢复配置与账号会话（下次执行签到或体检时自动注入离线登录会话，免重新扫码）。</p><div class="plan-list"><p><strong>恢复文件</strong>：${Number(res.restored_files||0)} 个</p><p><strong>离线会话</strong>：${Number(res.sessions_staged||0)} 个（含已授权登录态 ${Number(res.sessions_with_auth||0)} 个）</p></div>${adaptHtml}${missHtml}<div class="dialog-actions">${button('close-modal','完成',{primary:true})}</div>`,'迁移包导入成功');
    notify(`迁移包已导入（已恢复 ${Number(res.sessions_with_auth||0)} 个登录会话）`);
   }catch(err){
    if(ep===authEpoch&&!state.authBlockedMsg)notify('导入迁移包失败：'+err.message,true);
   }finally{
    state.importingCloud=false;
    if(ep===authEpoch&&!state.authBlockedMsg)render();
   }
  })();
 }
});

document.addEventListener('submit',event=>{
 const form=event.target,formId=form.getAttribute('id')||'';event.preventDefault();
 if(form.dataset.submitting==='1')return;
 form.dataset.submitting='1';
 const submitBtn=form.querySelector('button[type="submit"],input[type="submit"]');
 const wasDisabled=Boolean(submitBtn?.disabled);
 if(submitBtn)submitBtn.disabled=true;
 (async()=>{
  if(formId==='qr-password-form'){
   const pwd=String(form.querySelector('#qr-2fa-password')?.value||'');
   if(!pwd)throw new Error('请输入两步验证密码');
   const sessionRef=state.qrLogin;
   const prev=state.qrLogin;
   qrDismissedPwdErr='';
   if(state.qrLogin){state.qrLogin.password_submitting=true;state.qrLogin.password_error='';delete state.qrLogin._localPwdErr;}
   renderQrModal(prev);
   const errEl=form.querySelector('#qr-pwd-error');if(errEl){errEl.hidden=true;errEl.textContent='';}
   qrStateEpoch++;
   stopQrPoll();
   qrPasswordSubmitting=true;
   try{
    const res=await api('/api/web_login/password',{password:pwd},{timeoutMs:35000});
    if(!modal.open||state.qrLogin!==sessionRef)return;
    if(res.status!=='completed')res.password_submitting=false;
    state.qrLogin=res;
    qrPasswordSubmitting=false;
    renderQrModal(prev);
    if(res.status==='completed'){
     stopQrPoll();
     await refreshStatus();
     if(state.page==='accounts')render();
     notify(`账号「${res.account||prev?.account||''}」登录成功`);
    }else if(['starting','waiting_qr','awaiting_password'].includes(res.status)){
     if(res.password_error){
      const inp=modal.querySelector('#qr-2fa-password');if(inp){inp.value='';inp.focus();}
     }
     stopQrPoll();
     qrPollTimer=setTimeout(pollQrLogin,1200);
    }
   }catch(err){
    qrPasswordSubmitting=false;
    if(!modal.open||state.qrLogin!==sessionRef)return;
    if(state.qrLogin){
     state.qrLogin.password_submitting=false;
     state.qrLogin.password_error=err.message;
     state.qrLogin._localPwdErr=err.message;
    }
    renderQrModal(prev);
    if(state.qrLogin&&['starting','waiting_qr','awaiting_password'].includes(state.qrLogin.status)){
     stopQrPoll();
     qrPollTimer=setTimeout(pollQrLogin,1200);
    }
   }finally{
    qrPasswordSubmitting=false;
   }
   return;
  }
  if(formId==='token-form'){
   const releaseSubmit=()=>{delete form.dataset.submitting;if(submitBtn&&submitBtn.isConnected)submitBtn.disabled=wasDisabled;};
   const tok=document.querySelector('#token-input').value.trim();
   const errEl=document.querySelector('#token-error');
   if(errEl){errEl.hidden=true;errEl.textContent='';}
   if(!tok){releaseSubmit();if(errEl){errEl.textContent='请输入访问令牌';errEl.hidden=false;}return;}
   try{
    await api('/api/status',undefined,{tokenOverride:tok});
   }catch(err){
    releaseSubmit();
    const errMsg=err?.status===401?'访问令牌不正确，请核对后重试':(err?.message||'访问令牌不正确或无法连接，请核对后重试');
    if(errEl){errEl.textContent=errMsg;errEl.hidden=false;}
    const inp=document.querySelector('#token-input');if(inp){inp.select();inp.focus();}
    return;
   }
   const remember=Boolean(document.querySelector('#token-remember')?.checked);
   saveToken(tok,remember);
   state.authBlockedMsg='';
   document.querySelector('#token-dialog').close();
   await Promise.allSettled([loadConfig(true),refreshStatus()]);
   const subLoad=async fn=>{try{await fn();}catch(err){if(err?.status!==401)notify(err?.message||'页面数据加载失败',true);}};
   if(state.page==='messager')await subLoad(()=>loadMessager(true));
   if(state.page==='automation')await subLoad(()=>loadAutomation(true));
   if(state.page==='history')await subLoad(()=>loadHistory());
   if(state.page==='stats')await subLoad(()=>loadStats());
   if(state.page==='logs')await subLoad(()=>loadLogs());
   render();
   return;
  }
  if(formId==='account-form'){const name=new FormData(form).get('name').trim();const profileKey=safeAccountKey(name);if(!profileKey)throw new Error('账号名不能为空、点目录、系统保留名，或以下划线开头');if(state.draft.accounts.some(a=>a.name.toLowerCase()===name.toLowerCase()||safeAccountKey(a.name).toLowerCase()===profileKey.toLowerCase()))throw new Error('已有同名或会话文件名冲突的账号');state.draft.accounts.push({name,groups:[]});selectAccount(state.draft.accounts.length-1);markDirty();closeModal();render();}
  if(formId==='copy-group-form'){
   const src=state.pendingCopy?.group;if(!src)return;
   const fd=new FormData(form);
   const asTemplate=Boolean(fd.get('as_template'));
   const targetNames=fd.getAll('target_accounts').map(String).filter(Boolean);
   if(!asTemplate&&!targetNames.length)throw new Error('请至少选择一个复制目标');
   const normChat=String(src.chat||'').trim().replace(/^#/,'').toLowerCase();
   let added=0,skipped=0;
   for(const targetName of targetNames){
    const targetAcc=(state.draft?.accounts||[]).find(a=>a.name===targetName);
    if(!targetAcc)continue;
    targetAcc.groups??=[];
    if(targetAcc.groups.some(g=>String(g.chat||'').trim().replace(/^#/,'').toLowerCase()===normChat)){skipped++;continue;}
    targetAcc.groups.push(cloneGroupRule(src));
    added++;
   }
   state.pendingCopy=null;
   if(added>0)markDirty();
   if(asTemplate){
    if(added>0)render();
    // 直接复用当前 #modal 打开规则编辑器，避免 closeModal() 异步 close 事件清空新建的 state.editor
    openEditor(-1,{groupTemplate:cloneGroupRule(src,{clearTarget:true})});
   }else{
    closeModal();
    render();
   }
   if(added>0||skipped>0)notify(`已复制规则到 ${added} 个账号${skipped?`（跳过 ${skipped} 个已存在会话）`:''}`,added===0?'warn':false);
   return;
  }
  if(formId==='group-form'){if(state.editor)state.editor.lastError='';const errEl=modal.querySelector('#editor-error');if(errEl){errEl.hidden=true;errEl.textContent='';}await saveEditor();}
  if(formId==='history-filters'){
   const prevPage=state.historyPage,prevFilter=copy(state.historyFilter);
   readHistoryForm();state.historyPage=1;
   try{await loadHistory();}catch(error){state.historyPage=prevPage;state.historyFilter=prevFilter;if(state.page==='history'&&state.history)render();throw error;}
  }
  if(formId==='log-filters'){readLogForm();await loadLogs();}
  if(formId==='messager-reserve-form'){
   const fd=new FormData(form);
   const startTime=normalizeHmTime(fd.get('start_time'));
   const endTime=normalizeHmTime(fd.get('end_time'));
   const errBox=form.querySelector('#reserve-error');
   const showErr=msg=>{if(errBox){errBox.hidden=false;errBox.textContent=msg;errBox.scrollIntoView({block:'nearest'});}else throw new Error(msg);};
   if(!/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(startTime)||!/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(endTime)){return showErr('开始时间与结束时间须为 HH:MM 格式（00:00–23:59）');}
   if(startTime===endTime){return showErr('预约开始时间与结束时间不能相同');}
   const modeVal=String(fd.get('schedule_mode')||'once');
   const weekdays=modeVal==='weekly'?[...form.querySelectorAll('input[name="weekdays"]:checked')].map(el=>Number(el.value)):[];
   if(modeVal==='weekly'&&!weekdays.length){return showErr('每周预约请至少选择一天（周一至周日）');}
   const checkinSch=resolveCheckinSchedule(state.messager,state.cfg||state.draft,state.status);
   if(checkinSch.enabled){
    const gap=windowCheckinGapMinutes(startTime,endTime,checkinSch.time);
    if(gap!==null&&gap<MESSAGER_CHECKIN_BUFFER_MINUTES){
     return showErr(`预约启动时间窗（${startTime}–${endTime}）须与每日定时签到（${checkinSch.time}）至少间隔 ${MESSAGER_CHECKIN_BUFFER_MINUTES} 分钟（当前相差 ${gap} 分钟，请避开 ${checkinSch.avoid_start}–${checkinSch.avoid_end}）`);
    }
   }
   const randomStart=Boolean(form.querySelector('#reserve-random-start')?.checked);
   const saveBefore=Boolean(form.querySelector('#reserve-save-before-submit')?.checked);
   let presetId=String(fd.get('preset_id')||'');
   const tasksList=state.messager?.tasks||[];
   const targetTask=tasksList.find(t=>t.id===presetId);
   const useDraftStop=Boolean(saveBefore&&state.messagerDraft?.id===presetId);
   const checkStop=useDraftStop?(state.messagerDraft.stop_time_enabled===false?'':normalizeHmTime(state.messagerDraft.stop_time||'')):normalizeHmTime(targetTask?.stop_time||targetTask?.reservation?.stop_time||'');
   if(/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(checkStop)){
    const toMin=hm=>Number(hm.slice(0,2))*60+Number(hm.slice(3,5));
    const sm=toMin(startTime),em=toMin(endTime),stm=toMin(checkStop);
    const span=(em>sm)?(em-sm):(em+1440-sm);
    const stopOff=(stm>=sm)?(stm-sm):(stm+1440-sm);
    if(stopOff===0||stopOff<span){
     return showErr(stopOff===0?`方案最晚停止时间（${checkStop}）不能与预约开始时间相同`:`方案最晚停止时间（${checkStop}）早于预约启动窗口结束时间（${endTime}），请先调晚方案停止时间或调整预约窗`);
    }
   }
   let savedDraftInModal=false;
   try{
    if(saveBefore&&state.messagerDraft?.id===presetId){
     const saved=await saveCurrentMessagerPreset();
     if(saved.savedId)presetId=saved.savedId;
     savedDraftInModal=true;
    }
    const prevTasks=copy(state.messager?.tasks||[]);
    const wasDirty=state.messagerDraft?.id===presetId&&isMessagerDraftDirty(state.messagerDraft,prevTasks);
    const payload={
     preset_id:presetId,
     schedule_mode:modeVal,
     start_time:startTime,
     end_time:endTime,
     weekdays,
     random_start:randomStart,
    };
    const res=await api('/api/messager/reserve',payload);
    state.messager=res;
    if(state.messagerDraft?.id===presetId&&res.reserved_task){
     if(wasDirty)syncMessagerDraftScheduleOnly(res.reserved_task);
     else state.messagerDraft=createMessagerDraft(state.cfg||state.draft,state.status,res.reserved_task);
    }
    closeModal();await refreshStatus();if(state.page==='messager')render();
    const spanTxt=`${startTime}–${endTime}`;
    const effStop=String(res.reserved_task?.stop_time||res.reserved_task?.reservation?.stop_time||'').trim();
    const stopPart=effStop?`，${effStop} 后自动停止`:'';
    const msgMap={
     once:`已设置单次方案预约（${spanTxt} 启动${stopPart}），到点执行一次后自动复位`,
     daily:`已设置每日方案预约（每天 ${spanTxt} 启动${stopPart}）`,
     weekly:`已设置每周方案预约（${formatWeekdaysLabel(weekdays)} ${spanTxt} 启动${stopPart}）`,
    };
    notify(msgMap[modeVal]||`已设置预约（${spanTxt}${stopPart}）`);
   }catch(err){
    if(savedDraftInModal){
     form.querySelector('#reserve-save-before-submit')?.closest('label')?.remove();
     if(state.page==='messager')render();
     updateReserveModalPreview();
    }
    showErr(err.message);
   }
   return;
  }
  if(formId==='messager-rename-form'){
   const fd=new FormData(form);
   const pid=String(fd.get('preset_id')||''),newName=String(fd.get('name')||'').trim();
   const res=await api('/api/messager/presets/rename',{id:pid,name:newName});
   state.messager=res;
   const updated=(res.tasks||[]).find(t=>t.id===pid);
   if(state.messagerDraft?.id===pid&&updated)state.messagerDraft.name=updated.name||'';
   closeModal();await refreshStatus();if(state.page==='messager')render();
   notify('已更新方案名称');
   return;
  }
  if(formId==='messager-corpus-rename-form'){
   const fd=new FormData(form);
   const fid=String(fd.get('file_id')||'').trim(),newName=String(fd.get('name')||'').trim();
   const res=await api('/api/messager/corpus_files/rename',{id:fid,name:newName});
   state.messager=res;
   const updated=(res.corpus_files||[]).find(f=>String(f.id)===fid);
   if(state.messagerDraft?.corpus_file===fid&&updated)state.messagerDraft.corpus_file_name=updated.name||'';
   closeModal();await refreshStatus();if(state.page==='messager')render();
   notify('已更新语料 TXT 名称');
   return;
  }
  if(formId==='remote-access-enable-form'){
   const fd=new FormData(form);
   const host=String(fd.get('host')||'0.0.0.0').trim()||'0.0.0.0';
   const token=String(fd.get('token')||'').trim();
   const errEl=form.querySelector('#remote-access-err');
   if(errEl){errEl.hidden=true;errEl.textContent='';}
   enablingRemoteAccess=true;
   clearTimeout(pollTimer);
   try{
    const reqPayload={enable_remote:true,host,token,generate_token:true,restart:true};
    if(state.revision)reqPayload.revision=state.revision;
    const res=await api('/api/remote-access',reqPayload);
    if(res.revision){
     state.revision=res.revision;
     if(state.automation)state.automation.revision=res.revision;
    }
    for(const targetCfg of [state.cfg,state.draft]){
     if(!targetCfg)continue;
     if(res.gui_host)targetCfg.gui_host=res.gui_host;
     if(res.gui_port)targetCfg.gui_port=res.gui_port;
    }
    const effectiveTok=String(res.generated_token||token||'').trim();
    if(effectiveTok){
     saveToken(effectiveTok,true);
     state.authBlockedMsg='';
     const tokDlg=document.querySelector('#token-dialog');
     if(tokDlg?.open)tokDlg.close();
    }
    const curPort=location.port?Number(location.port):(location.protocol==='https:'?443:80);
    const portChanged=Boolean(res.gui_port&&Number(res.gui_port)!==curPort);
    const refreshRemoteDialogWithNote=async(headingText,noteText)=>{
     try{
      const freshInfo=await api('/api/remote-info');
      if(modal.open&&modal.querySelector('#remote-qr-frame')){
       modal.innerHTML=remoteMobileModalHtml(freshInfo);
       const wb=modal.querySelector('#remote-access-enable-form')?.closest('.evidence-block')||modal.querySelector('.evidence-block');
       if(wb){
        wb.classList.remove('draft-warning');
        const eb=wb.querySelector('.eyebrow');if(eb)eb.textContent=headingText;
        const p=wb.querySelector('p.small-note');if(p)p.textContent=noteText;
        if(res.generated_token){
         const tokBar=document.createElement('div');
         tokBar.className='actions';
         tokBar.style.marginTop='6px';
         tokBar.innerHTML=`<span class="small-note">已自动生成并保存到本浏览器的访问令牌：</span>${button('copy-text','复制自动生成的访问令牌',{kind:'small',iconName:'copy',extra:`data-copy="${esc(res.generated_token)}"`})}`;
         wb.appendChild(tokBar);
        }
       }
       const subSpan=modal.querySelector('#remote-access-enable-form button[type="submit"] span');
       if(subSpan)subSpan.textContent='更新配置并重启';
       updateRemoteMobileModal();
      }
     }catch{
      updateRemoteMobileModal();
     }
    };
    if(res.restarting&&!portChanged){
     state.reconnectingForRemoteAccess=true;
     state.reconnectingStartErr='';
     state.reconnectingDeadline=Date.now()+30000;
     state.reconnectingUntil=state.reconnectingDeadline;
     schedulePoll(800);
     notify(res.generated_token?'已生成访问令牌并保存至本浏览器，正在重启服务应用局域网监听…':'正在重启服务并应用局域网监听，请稍候…');
    }else if(res.restarting&&portChanged){
     await refreshRemoteDialogWithNote('远程监听已切换端口 · 正在重启',`已开启远程监听并切换到端口 ${res.gui_port}，请在新端口页面重新打开。`);
     notify(`已开启远程监听并切换到端口 ${res.gui_port}，请在新端口页面重新打开`,'warn');
    }else if(res.deferred_restart){
     const noteTxt=res.message||'已保存局域网/公网监听与访问令牌；当前有任务正在运行，未自动重启，待任务空闲后可再次点击下方按钮或手动重启控制台生效。';
     await refreshRemoteDialogWithNote('远程监听配置已保存 · 待重启生效',noteTxt);
     notify(res.message||'远程监听配置与访问令牌已保存；当前有任务正在运行，未自动重启，待任务空闲或手动重启控制台后生效','warn');
    }else{
     const noteTxt='局域网/公网监听地址与访问令牌已写入配置，请手动重启本服务后生效，或在下方修改后重新提交。';
     await refreshRemoteDialogWithNote('远程监听配置已保存 · 待重启生效',noteTxt);
     notify('远程访问配置已保存，请手动重启本服务后生效','warn');
    }
   }catch(err){
    if(errEl){errEl.textContent=err.message;errEl.hidden=false;}
    else notify(err.message,true);
   }finally{
    enablingRemoteAccess=false;
    if(!state.reconnectingForRemoteAccess)schedulePoll();
   }
   return;
  }
  if(formId==='messager-auth-import-form'){
   const rawTokens=String(form.querySelector('#messager-auth-tokens-input')?.value||'').trim();
   const errEl=form.querySelector('#messager-auth-err');
   if(errEl){errEl.hidden=true;errEl.textContent='';}
   state.messagerAuthErr='';
   try{
    const res=await api('/api/messager/auth/import',{tokens:rawTokens});
    ++reqSeq.messager;
    if(res.auth){if(!state.messager)state.messager={};state.messager.auth=res.auth;}
    const inp=form.querySelector('#messager-auth-tokens-input');
    if(inp)inp.value='';
    const imp=Number(res.imported_count||0),dup=Array.isArray(res.skipped_duplicates)?res.skipped_duplicates.length:0,rej=Array.isArray(res.rejected)?res.rejected.length:0;
    const notes=[];
    if(imp>0)notes.push(`已激活 ${imp} 条新授权`);
    if(dup>0)notes.push(`跳过 ${dup} 条重复`);
    if(rej>0)notes.push(`${rej} 条无效或已过期`);
    if(rej>0&&res.rejected?.[0]?.reason)state.messagerAuthErr=`部分授权码未导入：${res.rejected[0].reason}`;
    delete form.dataset.submitting;
    renderMessagerAuthBarOnly({forceModal:true});
    notify(notes.join(' · ')||'已校验授权码');
   }catch(err){
    state.messagerAuthErr=err.message;
    if(errEl){errEl.textContent=err.message;errEl.hidden=false;}
    else notify(err.message,true);
   }
   return;
  }
  if(formId==='judge-form'){
   const result=await api('/api/judge',{text:new FormData(form).get('text'),group:state.judgeGroup,settings:{success_keywords:state.draft.success_keywords||[],fail_keywords:state.draft.fail_keywords||[]}});
   const box=document.querySelector('#judge-result');
   const sideHits=result.confirm==='success'?(result.hits?.success_keywords||[]):result.confirm==='failed'?(result.hits?.fail_keywords||[]):Object.values(result.hits||{}).flat();
   box.hidden=false;box.textContent=({success:'匹配成功话术',failed:'匹配失败话术',unconfirmed:'没有匹配到判定词'})[result.confirm]+(sideHits.length?' · 命中：'+sideHits.join('、'):' · 未命中任何成功或失败词');
  }
 })().catch(error=>{const box=document.querySelector('#editor-error')||document.querySelector('#messager-auth-err');if((formId==='group-form'||formId==='messager-auth-import-form')&&box){if(formId==='group-form'&&state.editor)state.editor.lastError=error.message;box.hidden=false;box.textContent=error.message;box.scrollIntoView({block:'nearest'});}else notify(error.message,true);}).finally(()=>{delete form.dataset.submitting;if(submitBtn&&submitBtn.isConnected)submitBtn.disabled=(formId==='qr-password-form'&&Boolean(state.qrLogin?.password_submitting))?true:wasDisabled;});
});

modal.addEventListener('click',event=>{const disLink=event.target.closest('a#remote-open-link[aria-disabled="true"]');if(disLink)event.preventDefault();});
modal.addEventListener('cancel',event=>{if(state.editor){event.preventDefault();notify('请使用保存到草稿或取消按钮关闭，避免丢失规则修改');return;}if(state.qrLogin&&['starting','waiting_qr','awaiting_password'].includes(state.qrLogin.status)){event.preventDefault();closeQrLoginModal().catch(()=>{});}});
modal.addEventListener('close',()=>{if(modal.open)return;pendingEditorRedraw=false;const activeQr=state.qrLogin&&['starting','waiting_qr','awaiting_password'].includes(state.qrLogin.status);const cancelEditorTopicScan=Boolean(state.editor?.remoteTopicInFlightCount>0);const wasAuthOpen=Boolean(state.messagerAuthOpen);qrStateEpoch++;qrPollInFlight=0;qrPasswordSubmitting=false;qrDismissedPwdErr='';stopQrPoll();state.qrLogin=null;state.editor=null;state.pendingPlan=null;state.pendingDelete=null;state.pendingCopy=null;state.pendingMessagerSwitch=null;state.pendingStartPresetId=null;state.pendingStartFromDirty=false;state.pendingStartIsPreset=false;state.pendingStartTodaySent=0;state.messagerAuthOpen=false;state.messagerAuthErr='';state._lastAuthModalHtml='';if(activeQr||cancelEditorTopicScan){api('/api/cancel',{}).catch(()=>{});}if(wasAuthOpen&&state.page==='messager')renderMessagerAuthBarOnly();if(state._pendingProbeResult){const pr=state._pendingProbeResult;state._pendingProbeResult=null;setTimeout(()=>{if(!modal.open&&!state.authBlockedMsg&&!document.querySelector('#token-dialog')?.open)showProbe(pr);},0);}});
modal.addEventListener('toggle',event=>{if(event.target.matches('.advanced-editor')&&state.editor)state.editor.advancedOpen=event.target.open;},true);
chooser.addEventListener('close',()=>{const wasDialogChooser=state.chooserMode==='dialogs';const wasScanning=wasDialogChooser&&Boolean(state.chooser?.loading);state.chooser.loading=false;state.chooserMode='';if(state.chooserTarget==='accounts'&&state.editor?.standaloneBatch)state.editor=null;state.chooserTarget='accounts';if(wasScanning)api('/api/cancel',{}).catch(()=>{});});
main.addEventListener('toggle',event=>{if(event.target.matches('.global-settings'))state.globalOpen=event.target.open;},true);
window.addEventListener('beforeunload',event=>{if(state.dirty||state.automationDirty||isMessagerDirty()){event.preventDefault();event.returnValue='';}});
initTheme();
setUnauthorizedHandler(msg=>{if(enablingRemoteAccess)return false;lockWorkspaceDom(msg);});
consumeHashToken();
syncLockButton();
const initPage=location.hash.slice(1).split(/[?&]/)[0];
state.page=pages[initPage]?initPage:'overview';
document.addEventListener('toggle',event=>{
 if(event.target?.classList?.contains('automation-advanced')){
  state.automationAdvOpen=Boolean(event.target.open);
 }
},true);
const tokDlg=document.querySelector('#token-dialog');
if(tokDlg)tokDlg.addEventListener('close',()=>{if(!getSavedToken()&&state.authBlockedMsg)banner();});
await Promise.allSettled([loadConfig(),refreshStatus()]);
const lockedOut=Boolean(state.authBlockedMsg||(document.querySelector('#token-dialog')?.open&&!getSavedToken()));
if(!lockedOut&&state.page==='messager')await loadMessager().catch(()=>{});
if(!state.authBlockedMsg)render();
try{
 const upgWarn=sessionStorage.getItem('checkin_upgraded_warn');
 if(upgWarn){
  sessionStorage.removeItem('checkin_upgraded_warn');
  const parsed=JSON.parse(upgWarn);
  notify(`已重启至 v${parsed?.ver||''}，但出现警告：${parsed?.err||'依赖同步未完成，请查看日志'}`,'warn');
 }
 const upgVer=sessionStorage.getItem('checkin_upgraded_ver');
 if(upgVer){sessionStorage.removeItem('checkin_upgraded_ver');notify(`已成功升级并启用新版本 v${upgVer}`);}
}catch{}
if(!lockedOut){
 if(state.page==='history')loadHistory().catch(e=>notify(e.message,true));
 if(state.page==='stats')loadStats().catch(e=>notify(e.message,true));
 if(state.page==='logs')loadLogs().catch(e=>notify(e.message,true));
 if(state.page==='automation')loadAutomation().then(render).catch(e=>notify(e.message,true));
}
let pollTimer=null;
function schedulePoll(delay=(state.applyingUpdate||state.status?.update_status?.progress?.in_progress||state.reconnectingUntil>Date.now())?800:(state.status?.busy||state.status?.messager?.active)?1000:4000){
 clearTimeout(pollTimer);
 if(document.hidden)return;
 pollTimer=setTimeout(poll,delay);
}
async function poll(){
 if(document.hidden||pollInFlight||enablingRemoteAccess)return;
 if(!getSavedToken()&&(document.querySelector('#token-dialog')?.open||state.authBlockedMsg)){schedulePoll();return;}
 pollInFlight=true;
 try{
  await refreshStatus();
 }finally{
  pollInFlight=false;
  schedulePoll();
 }
}
document.addEventListener('visibilitychange',()=>{if(document.hidden)clearTimeout(pollTimer);else poll();});
setInterval(()=>{
 if(!document.hidden&&state.page==='messager'){
  const {zone,nowMs}=messagerClockContext();
  const runs=extractMessagerRuns(state.messager,state.status?.messager);
  if(runs.some(r=>isMessagerSlotActive(r)||r?.next_send_at||r?.next_auto_retry_at)){
   const card=main.querySelector('#messager-runtime-card');
   if(card&&!card.hidden&&!isPointerDown&&!hasSelectionIn(card)){
    patchMessagerCountdowns(card,runs,zone,nowMs);
   }
  }
  const resBar=main.querySelector('#messager-reservations-bar');
  if(resBar&&!resBar.hidden&&!isPointerDown&&!hasSelectionIn(resBar)){
   patchReservationCountdowns(resBar,nowMs);
  }
 }
},1000);
schedulePoll(2000);
