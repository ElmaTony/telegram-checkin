import {esc,button,field,option,empty,formatTime,icon} from './core.js';
import {timePopoverHtml,windowCheckinGapMinutes,forbiddenCheckinBand} from './automation.js';
import {MESSAGER_CORPUS_CATEGORIES,resolveCorpusCategories,generateMessagerCorpus,isLegacySeedCorpus,splitCoherentText} from './corpus.js';

export {MESSAGER_CORPUS_CATEGORIES,resolveCorpusCategories,generateMessagerCorpus,isLegacySeedCorpus,splitCoherentText};

export function hasAvailableLocalCorpus(messagerPayload){
 const lc=messagerPayload?.local_corpus;
 return Boolean(lc&&lc.available&&Number(lc.count)>0&&lc.categories&&typeof lc.categories==='object');
}

export const MESSAGER_MIN_INTERVAL = 3;
export const MESSAGER_MAX_INTERVAL = 86400;
export const MESSAGER_DEFAULT_INTERVAL_MIN = 5;
export const MESSAGER_DEFAULT_INTERVAL_MAX = 15;
export const MESSAGER_MAX_TOTAL = 5000;
export const MESSAGER_DEFAULT_BATCH = 10;
export const MESSAGER_MAX_BATCH = 500;
export const MESSAGER_MAX_POOL = 5000;
export const MESSAGER_MAX_MSG_LEN = 500;
export const MESSAGER_REST_MIN_FLOOR = 10;
export const MESSAGER_DEFAULT_REST_MIN = 300;
export const MESSAGER_DEFAULT_REST_MAX = 600;
export const MESSAGER_MAX_REST_SECONDS = 86400;
export const MESSAGER_CHECKIN_BUFFER_MINUTES = 30;
export const MESSAGER_MAX_WINDOWS = 12;
export const MESSAGER_MIN_DELETE_AFTER = 5;
export const MESSAGER_MAX_DELETE_AFTER = 86400;
export const MESSAGER_DEFAULT_DELETE_AFTER = 60;

const DELETE_AFTER_PRESETS = [
 ['15','15 秒'],
 ['30','30 秒'],
 ['60','1 分钟'],
 ['180','3 分钟'],
 ['300','5 分钟'],
 ['900','15 分钟'],
 ['1800','30 分钟'],
];

const INTERVAL_PRESETS = [
 ['3','8','3–8 秒'],
 ['5','15','5–15 秒'],
 ['10','25','10–25 秒'],
 ['30','60','30–60 秒'],
];

const REST_PRESETS = [
 ['60','180','1–3 分钟'],
 ['300','600','5–10 分钟'],
 ['600','1200','10–20 分钟'],
 ['1800','3600','30–60 分钟'],
];

const DEFAULT_WINDOW_CANDIDATES = [
 ['20:00','22:00'],
 ['10:00','12:00'],
 ['14:00','16:00'],
 ['17:00','19:00'],
 ['22:30','23:50'],
 ['06:00','08:00'],
];

const STATUS_META = {
 idle:{cls:'pending',label:'待启动',symbol:'○'},
 running:{cls:'unconfirmed',label:'正在发送',symbol:'▶'},
 waiting:{cls:'unconfirmed',label:'批间休息等待中',symbol:'◷'},
 waiting_checkin:{cls:'unconfirmed',label:'已避让每日签到',symbol:'◷'},
 paused:{cls:'unconfirmed',label:'已暂停',symbol:'⏸'},
 stopping:{cls:'unconfirmed',label:'正在安全停止',symbol:'◷'},
 completed:{cls:'success',label:'已完成全部发送',symbol:'✓'},
 stopped:{cls:'pending',label:'已手动停止',symbol:'■'},
 interrupted:{cls:'failed',label:'进程中断 · 请核对',symbol:'!'},
 halted_risk:{cls:'failed',label:'触发风控/限制熔断',symbol:'!'},
 failed:{cls:'failed',label:'执行异常停止',symbol:'!'},
};

export const WEEKDAY_OPTIONS = [
 [1,'周一'],
 [2,'周二'],
 [3,'周三'],
 [4,'周四'],
 [5,'周五'],
 [6,'周六'],
 [7,'周日'],
];

const WEEKDAY_MAP = new Map(WEEKDAY_OPTIONS);

export function normalizeWeekdays(raw){
 if(!Array.isArray(raw))return [];
 const set=new Set();
 for(const val of raw){
  if(typeof val==='boolean')continue;
  const n=Number(val);
  if(Number.isInteger(n)&&n>=1&&n<=7)set.add(n);
 }
 return [...set].sort((a,b)=>a-b);
}

export function formatWeekdaysLabel(weekdays){
 const days=normalizeWeekdays(weekdays);
 if(!days.length)return '';
 if(days.length===7)return '每天';
 if(days.length===5&&days.join(',')==='1,2,3,4,5')return '工作日（周一至周五）';
 if(days.length===2&&days.join(',')==='6,7')return '周末（周六、周日）';
 return '每周'+days.map(d=>(WEEKDAY_MAP.get(d)||'').replace(/^周/,'')).join('、');
}

export function normalizeSchemeReservation(raw){
 if(!raw||typeof raw!=='object'){
  return {enabled:false,schedule_mode:'manual',start_time:'20:00',end_time:'20:30',stop_time:'',weekdays:[],random_start:false};
 }
 const rawMode=String(raw.schedule_mode||'').trim().toLowerCase();
 const smode=['manual','once','daily','weekly'].includes(rawMode)?rawMode:(raw.enabled===true?(normalizeWeekdays(raw.weekdays).length?'weekly':'once'):'manual');
 const enabled=(smode==='once'||smode==='daily'||smode==='weekly')&&raw.enabled!==false;
 const weekdays=smode==='weekly'?normalizeWeekdays(raw.weekdays):[];
 const out={
  enabled,
  schedule_mode:enabled?smode:'manual',
  start_time:String(raw.start_time||'20:00').trim(),
  end_time:String(raw.end_time||'20:30').trim(),
  stop_time:String(raw.stop_time||'').trim(),
  weekdays,
  random_start:Boolean(raw.random_start),
 };
 if(enabled&&smode==='once'&&raw.once_anchor_date)out.once_anchor_date=String(raw.once_anchor_date);
 return out;
}

export function messagerTargetKey(account,chat){
 return `${String(account||'').trim()}::${String(chat||'').trim().replace(/^#/,'')}`;
}

export function currentHhmmInZone(zone='Asia/Hong_Kong',nowMs=Date.now()){
 try{
  const parts=new Intl.DateTimeFormat('en-GB',{timeZone:zone,hour:'2-digit',minute:'2-digit',hour12:false}).formatToParts(new Date(nowMs));
  const h=parts.find(p=>p.type==='hour')?.value||'00';
  const m=parts.find(p=>p.type==='minute')?.value||'00';
  return `${h==='24'?'00':h}:${m}`;
 }catch{
  const d=new Date(nowMs);
  return `${String(d.getHours()).padStart(2,'0')}:${String(d.getMinutes()).padStart(2,'0')}`;
 }
}

export function inspectWindowStatusForNow(windows,zone='Asia/Hong_Kong',nowMs=Date.now()){
 const curMin=hhmmToMinutes(currentHhmmInZone(zone,nowMs));
 const ended=[],activeOrUpcoming=[];
 for(const w of (Array.isArray(windows)?windows:[])){
  const s=String(w?.start_time||'').trim(),e=String(w?.end_time||'').trim();
  if(!/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(s)||!/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(e)||s===e)continue;
  const sm=hhmmToMinutes(s),em=hhmmToMinutes(e);
  if(sm<em&&curMin>=em)ended.push({...w,start_time:s,end_time:e});
  else activeOrUpcoming.push({...w,start_time:s,end_time:e});
 }
 const endedCountSum=ended.reduce((acc,w)=>acc+(Number(w.count)||0),0);
 return {ended,activeOrUpcoming,endedCountSum,allEnded:ended.length>0&&activeOrUpcoming.length===0};
}

function normalizeWindowScheduleMode(w,fallbackDaily=false){
 const raw=String(w?.schedule_mode||'').trim().toLowerCase();
 if(['manual','once','daily'].includes(raw))return raw;
 if(w?.daily_enabled||fallbackDaily)return 'daily';
 if(w?.once_enabled)return 'once';
 return 'manual';
}

export function suggestMessagerName(src){
 const title=String(src?.title||'').trim();
 const chat=String(src?.chat||'').trim().replace(/^#/,'');
 const base=title||chat||'群聊方案';
 const parts=[base.slice(0,32)];
 const topic=String(src?.topic||'').trim();
 if(src?.is_forum&&topic)parts.push(topic.slice(0,20));
 const wins=Array.isArray(src?.windows)&&src.windows.length?src.windows:[];
 const winEnabled=src?.windows_enabled!==undefined?Boolean(src.windows_enabled):Boolean(src?.mode==='window');
 if(winEnabled&&wins.length&&wins[0]?.start_time&&wins[0]?.end_time){
  parts.push(`${String(wins[0].start_time).trim()}-${String(wins[0].end_time).trim()}`);
 }
 return parts.join(' · ').slice(0,80);
}

function canonicalMessagerTask(src,fromDraft=false){
 const winEnabled=src?.windows_enabled!==undefined?Boolean(src.windows_enabled):Boolean(src?.mode==='window');
 const msgs=fromDraft?parseMessagerMessages(src?.messagesText):(Array.isArray(src?.messages)?src.messages.map(s=>String(s).trim()).filter(Boolean):parseMessagerMessages(src?.messagesText));
 const rawWins=Array.isArray(src?.windows)&&src.windows.length?src.windows:[{start_time:src?.start_time||'20:00',end_time:src?.end_time||'22:00',count:Number(src?.total_count),min_count:Number(src?.min_count||0),daily_enabled:Boolean(src?.daily_enabled),once_enabled:Boolean(src?.once_enabled)}];
 return {
  name:String(src?.name||'').trim()||String(src?.title||src?.chat||'').trim(),
  account:String(src?.account||'').trim(),
  chat:String(src?.chat||'').trim().replace(/^#/,''),
  title:String(src?.title||'').trim(),
  folder:String(src?.folder||'').trim(),
  is_forum:Boolean(src?.is_forum),
  topic:String(src?.topic||'').trim(),
  topic_id:String(src?.topic_id||'').trim(),
  messages:msgs,
  order:src?.order==='sequential'?'sequential':'random',
  windows_enabled:winEnabled,
  windows:winEnabled?rawWins.map(w=>{
   const smode=normalizeWindowScheduleMode(w);
   const rawMin=w?.min_count;
   const minCount=(rawMin===''||rawMin===null||rawMin===undefined)?0:Math.max(0,Number(rawMin)||0);
   return {
    start_time:String(w?.start_time||'20:00').trim(),
    end_time:String(w?.end_time||'22:00').trim(),
    count:Number(w?.count),
    min_count:minCount,
    schedule_mode:smode,
    daily_enabled:smode==='daily',
    once_enabled:smode==='once',
   };
  }):[],
  reservation:normalizeSchemeReservation(src?.reservation),
  total_count:Number(src?.total_count),
  interval_min_seconds:Number(src?.interval_min_seconds),
  interval_max_seconds:Number(src?.interval_max_seconds),
  batch_size:Number(src?.batch_size||MESSAGER_DEFAULT_BATCH),
  rest_min_seconds:Number(src?.rest_min_seconds||MESSAGER_DEFAULT_REST_MIN),
  rest_max_seconds:Number(src?.rest_max_seconds||MESSAGER_DEFAULT_REST_MAX),
  delete_after_enabled:Boolean(src?.delete_after_enabled),
  delete_after_seconds:Number(src?.delete_after_seconds||MESSAGER_DEFAULT_DELETE_AFTER),
  join_checkin:Boolean(src?.join_checkin),
  show_browser:Boolean(src?.show_browser),
 };
}

export function isMessagerDraftDirty(draft,savedTasks){
 if(!draft)return false;
 if(!draft.id){
  return Boolean(
   String(draft.chat||'').trim()
   ||String(draft.name||'').trim()
   ||String(draft.messagesText||'').trim()
   ||draft.windows_enabled
   ||draft.delete_after_enabled
   ||draft.join_checkin
   ||draft.reservation?.enabled
  );
 }
 if(!Array.isArray(savedTasks))return false;
 const saved=savedTasks.find(t=>String(t?.id||'')===String(draft.id));
 if(!saved)return false;
 return JSON.stringify(canonicalMessagerTask(draft,true))!==JSON.stringify(canonicalMessagerTask(saved,false));
}

function hhmmToMinutes(hhmm){
 const [h,m]=String(hhmm||'').trim().split(':').map(Number);
 return h*60+m;
}

function windowSegments24h(startHhmm,endHhmm){
 const s=hhmmToMinutes(startHhmm),e=hhmmToMinutes(endHhmm);
 if(s<e)return [[s,e]];
 if(s>e)return [[s,1440],[0,e]];
 return [[0,1440]];
}

export function windowsOverlap(start1,end1,start2,end2){
 for(const [a1,b1] of windowSegments24h(start1,end1)){
  for(const [a2,b2] of windowSegments24h(start2,end2)){
   if(Math.max(a1,a2)<Math.min(b1,b2))return true;
  }
 }
 return false;
}

export function nextWindowSuggestion(existingWindows,totalCount,checkinSchedule=null){
 const existing=(existingWindows||[]).filter(w=>/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(String(w?.start_time||''))&&/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(String(w?.end_time||''))&&w.start_time!==w.end_time);
 const sum=existing.reduce((acc,w)=>acc+(Number(w.count)||0),0);
 const rem=Math.max(1,Math.min(Number(totalCount)||30,(Number(totalCount)||30)-sum));
 const candidate=DEFAULT_WINDOW_CANDIDATES.find(([s,e])=>{
  if(existing.some(w=>windowsOverlap(s,e,w.start_time,w.end_time)))return false;
  if(checkinSchedule?.enabled){
   const gap=windowCheckinGapMinutes(s,e,checkinSchedule.time);
   if(gap!==null&&gap<MESSAGER_CHECKIN_BUFFER_MINUTES)return false;
  }
  return true;
 })||['20:00','22:00'];
 return {
  id:`win-${Date.now().toString(36).slice(-4)}${Math.random().toString(36).slice(2,5)}`,
  start_time:candidate[0],
  end_time:candidate[1],
  count:rem,
  min_count:0,
  schedule_mode:'manual',
  daily_enabled:false,
  once_enabled:false,
  once_anchor_date:'',
 };
}

function normalizeDraftWindows(preset,totalFallback){
 const rawWins=Array.isArray(preset?.windows)&&preset.windows.length
  ?preset.windows
  :[{
    id:'win-1',
    start_time:preset?.start_time||'20:00',
    end_time:preset?.end_time||'22:00',
    count:totalFallback,
    min_count:preset?.min_count||0,
    daily_enabled:Boolean(preset?.daily_enabled),
    once_enabled:Boolean(preset?.once_enabled),
   }];
 return rawWins.map((w,idx)=>{
  const smode=normalizeWindowScheduleMode(w);
  const rawMin=w?.min_count;
  const minVal=(rawMin===0||rawMin==='0'||rawMin===null||rawMin===undefined||rawMin==='')?'':Number(rawMin);
  return {
   id:String(w?.id||`win-${idx+1}`),
   start_time:String(w?.start_time||'20:00'),
   end_time:String(w?.end_time||'22:00'),
   count:w?.count??totalFallback,
   min_count:minVal,
   schedule_mode:smode,
   daily_enabled:smode==='daily',
   once_enabled:smode==='once',
   once_anchor_date:smode==='once'?String(w?.once_anchor_date||''):'',
  };
 });
}

export function createMessagerDraft(cfg,status,preset=null){
 const accs=cfg?.accounts?.length?cfg.accounts:(status?.accounts||[]);
 const firstAcc=accs[0]?.name||'';
 const base={
  id:'',
  name:'',
  account:firstAcc,
  chat:'',
  title:'',
  folder:'',
  is_forum:false,
  topic:'',
  topic_id:'',
  messagesText:'',
  corpusCategory:'all',
  order:'random',
  mode:'interval',
  windows_enabled:false,
  windows:[{id:'win-1',start_time:'20:00',end_time:'22:00',count:30,min_count:'',schedule_mode:'manual',daily_enabled:false,once_enabled:false,once_anchor_date:''}],
  total_count:30,
  interval_min_seconds:MESSAGER_DEFAULT_INTERVAL_MIN,
  interval_max_seconds:MESSAGER_DEFAULT_INTERVAL_MAX,
  batch_size:MESSAGER_DEFAULT_BATCH,
  rest_min_seconds:MESSAGER_DEFAULT_REST_MIN,
  rest_max_seconds:MESSAGER_DEFAULT_REST_MAX,
  start_time:'20:00',
  end_time:'22:00',
  daily_enabled:false,
  once_enabled:false,
  reservation:normalizeSchemeReservation(null),
  show_browser:status?.browser?.visible_available!==false,
  delete_after_enabled:false,
  delete_after_seconds:MESSAGER_DEFAULT_DELETE_AFTER,
  join_checkin:false,
 };
 if(!preset)return base;
 const total=preset.total_count??30;
 const restMin=preset.rest_min_seconds??MESSAGER_DEFAULT_REST_MIN;
 const batchSize=preset.batch_size??(Number(preset.rest_every||0)>0?Math.min(MESSAGER_MAX_BATCH,Number(preset.rest_every)):MESSAGER_DEFAULT_BATCH);
 const winEnabled=preset.windows_enabled!==undefined?Boolean(preset.windows_enabled):Boolean(preset.mode==='window');
 const windows=normalizeDraftWindows(preset,total);
 return {
  ...base,
  ...preset,
  messagesText:Array.isArray(preset.messages)?preset.messages.join('\n'):String(preset.messagesText||''),
  total_count:total,
  interval_min_seconds:preset.interval_min_seconds??MESSAGER_DEFAULT_INTERVAL_MIN,
  interval_max_seconds:preset.interval_max_seconds??MESSAGER_DEFAULT_INTERVAL_MAX,
  batch_size:batchSize,
  rest_min_seconds:restMin,
  rest_max_seconds:preset.rest_max_seconds??Math.max(MESSAGER_DEFAULT_REST_MAX,Number(restMin)||MESSAGER_DEFAULT_REST_MIN),
  windows_enabled:winEnabled,
  windows,
  mode:winEnabled?'window':'interval',
  start_time:windows[0]?.start_time||preset.start_time||'20:00',
  end_time:windows[0]?.end_time||preset.end_time||'22:00',
  daily_enabled:Boolean(winEnabled&&windows.some(w=>w.daily_enabled)),
  once_enabled:Boolean(winEnabled&&windows.some(w=>w.once_enabled)),
  reservation:normalizeSchemeReservation(preset.reservation),
  delete_after_enabled:Boolean(preset.delete_after_enabled),
  delete_after_seconds:preset.delete_after_seconds??MESSAGER_DEFAULT_DELETE_AFTER,
  join_checkin:Boolean(preset.join_checkin),
 };
}

export function parseMessagerMessages(rawText){
 return String(rawText||'').split(/\r?\n/).map(s=>s.trim()).filter(Boolean);
}

export function cleanMessagerMessages(rawText){
 const lines=parseMessagerMessages(rawText);
 const seen=new Set();
 const unique=[];
 for(const item of lines){
  if(!seen.has(item)){
   seen.add(item);
   unique.push(item);
  }
 }
 return {
  text:unique.join('\n'),
  beforeCount:lines.length,
  afterCount:unique.length,
  removedCount:lines.length-unique.length,
 };
}

export function formatDuration(seconds){
 const total=Math.max(0,Math.round(Number(seconds)||0));
 const h=Math.floor(total/3600),m=Math.floor((total%3600)/60),s=total%60;
 if(h>0)return `${h} 小时 ${m} 分`;
 if(m>0)return s?`${m} 分 ${s} 秒`:`${m} 分`;
 return `${s} 秒`;
}

function zoneDateParts(ms,zone='Asia/Hong_Kong'){
 try{
  const fmt=new Intl.DateTimeFormat('en-GB',{timeZone:zone,year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',weekday:'short',hour12:false});
  const parts=fmt.formatToParts(new Date(ms));
  const get=t=>parts.find(p=>p.type===t)?.value||'';
  const h=get('hour')==='24'?'00':get('hour');
  const wkMap={Mon:1,Tue:2,Wed:3,Thu:4,Fri:5,Sat:6,Sun:7};
  return {
   ymd:`${get('year')}-${get('month')}-${get('day')}`,
   hhmm:`${h}:${get('minute')}`,
   isoWeekday:wkMap[get('weekday')]||((new Date(ms).getDay()+6)%7)+1,
   hour:Number(h),
   minute:Number(get('minute')),
   second:Number(get('second')),
  };
 }catch{
  const d=new Date(ms);
  const pad=n=>String(n).padStart(2,'0');
  return {
   ymd:`${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())}`,
   hhmm:`${pad(d.getHours())}:${pad(d.getMinutes())}`,
   isoWeekday:((d.getDay()+6)%7)+1,
   hour:d.getHours(),
   minute:d.getMinutes(),
   second:d.getSeconds(),
  };
 }
}

export function formatEtaClock(finishIsoOrMs,nowMs=Date.now(),zone='Asia/Hong_Kong'){
 const targetMs=typeof finishIsoOrMs==='number'?finishIsoOrMs:Date.parse(String(finishIsoOrMs||''));
 if(!Number.isFinite(targetMs))return '';
 const cur=zoneDateParts(nowMs,zone);
 const fin=zoneDateParts(targetMs,zone);
 if(fin.ymd===cur.ymd)return fin.hhmm;
 const curDayMs=Date.parse(`${cur.ymd}T00:00:00Z`),finDayMs=Date.parse(`${fin.ymd}T00:00:00Z`);
 const diffDays=Math.round((finDayMs-curDayMs)/86400000);
 if(diffDays===1)return `次日 ${fin.hhmm}`;
 if(diffDays===2)return `后天 ${fin.hhmm}`;
 const wkLbl=WEEKDAY_MAP.get(fin.isoWeekday)||fin.ymd.slice(5);
 return diffDays<=7&&diffDays>0?`${wkLbl} ${fin.hhmm}`:`${fin.ymd.slice(5)} ${fin.hhmm}`;
}

export function estimateSegmentSeconds(count,src){
 const cnt=Math.max(0,Math.floor(Number(count)||0));
 if(cnt<=0)return 0;
 const lo=Math.max(MESSAGER_MIN_INTERVAL,Number(src?.interval_min_seconds)||MESSAGER_DEFAULT_INTERVAL_MIN);
 const hi=Math.max(lo,Number(src?.interval_max_seconds)||MESSAGER_DEFAULT_INTERVAL_MAX);
 const batch=Math.max(1,Math.min(MESSAGER_MAX_BATCH,Number(src?.batch_size)||MESSAGER_DEFAULT_BATCH));
 const rLo=Math.max(MESSAGER_REST_MIN_FLOOR,Number(src?.rest_min_seconds)||MESSAGER_DEFAULT_REST_MIN);
 const rHi=Math.max(rLo,Number(src?.rest_max_seconds)||MESSAGER_DEFAULT_REST_MAX);
 const avgMsg=hi===lo?lo+Math.min(Math.max(1.5,lo*0.2),5)/2:(lo+hi)/2;
 const avgRest=(rLo+rHi)/2;
 const batches=Math.ceil(cnt/batch);
 const intraGaps=Math.max(0,cnt-batches);
 const interBreaks=Math.max(0,batches-1);
 const overhead=batches*6+cnt*2.5;
 return Math.round((intraGaps*avgMsg+interBreaks*avgRest+overhead)*10)/10;
}

function nextStartMsForReservation(res,nowMs,zone){
 const r=normalizeSchemeReservation(res);
 if(!r.enabled)return nowMs;
 const timeRe=/^(?:[01]\d|2[0-3]):[0-5]\d$/;
 if(!timeRe.test(r.start_time)||!timeRe.test(r.end_time)||r.start_time===r.end_time)return nowMs;
 const [sh,sm]=r.start_time.split(':').map(Number);
 const [eh,em]=r.end_time.split(':').map(Number);
 const cur=zoneDateParts(nowMs,zone);
 const sSec=sh*3600+sm*60,eSec=eh*3600+em*60;
 const cross=sSec>eSec;
 const allowed=r.schedule_mode==='weekly'?new Set(r.weekdays):new Set([1,2,3,4,5,6,7]);
 for(let off=-1;off<8;off++){
  const probeMs=nowMs+off*86400000;
  const p=zoneDateParts(probeMs,zone);
  if(r.schedule_mode!=='once'&&!allowed.has(p.isoWeekday))continue;
  const relStartMs=probeMs+(sSec-(p.hour*3600+p.minute*60+p.second))*1000;
  const durSec=cross?(86400-(sSec-eSec)):(eSec-sSec);
  const relEndMs=relStartMs+durSec*1000;
  if(relEndMs<=nowMs)continue;
  return Math.max(nowMs,relStartMs);
 }
 return nowMs;
}

export function estimateMessagerCompletion(src,{nowMs=Date.now(),zone='Asia/Hong_Kong',startMsOverride=null,reservationOverride=null}={}){
 const total=Math.max(1,Math.floor(Number(src?.total_count)||1));
 const winEnabled=src?.windows_enabled!==undefined?Boolean(src.windows_enabled):Boolean(src?.mode==='window');
 const wins=winEnabled&&Array.isArray(src?.windows)?src.windows:[];
 const delEnabled=Boolean(src?.delete_after_enabled);
 const delSec=delEnabled?Math.max(MESSAGER_MIN_DELETE_AFTER,Number(src?.delete_after_seconds)||MESSAGER_DEFAULT_DELETE_AFTER):0;
 const resCfg=reservationOverride||src?.reservation;
 const startMs=startMsOverride!==null?startMsOverride:(resCfg?.enabled?nextStartMsForReservation(resCfg,nowMs,zone):nowMs);
 const rollEnded=Boolean(startMsOverride!==null||resCfg?.enabled);

 if(!wins.length){
  const sendSec=estimateSegmentSeconds(total,src);
  const finishMs=startMs+(sendSec+delSec)*1000;
  return {
   startMs,
   sendFinishMs:startMs+sendSec*1000,
   finishMs,
   totalSeconds:Math.round((finishMs-startMs)/1000),
   clockText:formatEtaClock(finishMs,nowMs,zone),
   includesDelete:delEnabled,
  };
 }

 const winSum=wins.reduce((acc,w)=>acc+Math.max(0,Math.floor(Number(w?.count)||0)),0);
 const immCount=Math.max(0,total-winSum);
 let cursor=startMs;
 if(immCount>0)cursor+=estimateSegmentSeconds(immCount,src)*1000;
 const startParts=zoneDateParts(startMs,zone);
 const startSecOfDay=startParts.hour*3600+startParts.minute*60+startParts.second;
 const timeRe=/^(?:[01]\d|2[0-3]):[0-5]\d$/;
 const items=[];
 for(const w of wins){
  const s=String(w?.start_time||'').trim(),e=String(w?.end_time||'').trim();
  const cnt=Math.max(0,Math.floor(Number(w?.count)||0));
  if(cnt<=0||!timeRe.test(s)||!timeRe.test(e)||s===e)continue;
  const [sh,sm]=s.split(':').map(Number),[eh,em]=e.split(':').map(Number);
  const sSec=sh*3600+sm*60,eSec=eh*3600+em*60;
  let wStartMs=startMs+(sSec-startSecOfDay)*1000;
  const durSec=eSec>sSec?(eSec-sSec):(86400-(sSec-eSec));
  let wEndMs=wStartMs+durSec*1000;
  if(sSec>eSec&&startSecOfDay<eSec){
   wStartMs-=86400000;
   wEndMs-=86400000;
  }else if(wEndMs<=startMs&&rollEnded){
   wStartMs+=86400000;
   wEndMs+=86400000;
  }
  items.push({wStartMs,wEndMs,cnt});
 }
 items.sort((a,b)=>a.wStartMs-b.wStartMs);
 for(const it of items){
  const segBegin=Math.max(cursor,it.wStartMs);
  let segEnd=segBegin+estimateSegmentSeconds(it.cnt,src)*1000;
  if(it.wEndMs>segBegin&&segEnd>it.wEndMs)segEnd=it.wEndMs;
  cursor=Math.max(cursor,segEnd);
 }
 const finishMs=cursor+delSec*1000;
 return {
  startMs,
  sendFinishMs:cursor,
  finishMs,
  totalSeconds:Math.max(0,Math.round((finishMs-startMs)/1000)),
  clockText:formatEtaClock(finishMs,nowMs,zone),
  includesDelete:delEnabled,
 };
}

const numVal = v => (v === '' || v === null || v === undefined) ? NaN : Number(v);

export function resolveCheckinSchedule(messagerPayload,cfg,status){
 const fromPayload=messagerPayload?.checkin_schedule;
 const fromStatus=status?.automation?.settings;
 const fromCfg=cfg?.schedule;
 const src=fromPayload?.enabled!==undefined?fromPayload:(fromStatus?.enabled!==undefined?fromStatus:fromCfg);
 if(!src||!src.enabled)return {enabled:false,time:src?.time||'09:00',timezone:src?.timezone||'Asia/Hong_Kong',avoid_start:'',avoid_end:''};
 const t=String(src.time||'09:00').trim();
 const [avoidStart,avoidEnd]=(src.avoid_start&&src.avoid_end)?[src.avoid_start,src.avoid_end]:forbiddenCheckinBand(t,MESSAGER_CHECKIN_BUFFER_MINUTES);
 return {
  enabled:Boolean(/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(t)),
  time:t,
  timezone:String(src.timezone||'Asia/Hong_Kong'),
  avoid_start:avoidStart,
  avoid_end:avoidEnd,
 };
}

export function evaluateMessagerRisk(draft,messagerPayload=null,cfg=null,status=null){
 const g=messagerPayload?.guardrails||{};
 const maxTotal=Number(g.max_total_count)||MESSAGER_MAX_TOTAL;
 const maxBatch=Number(g.max_batch_size)||MESSAGER_MAX_BATCH;
 const maxPool=Number(g.max_messages_pool)||MESSAGER_MAX_POOL;
 const maxMsgLen=Number(g.max_message_length)||MESSAGER_MAX_MSG_LEN;
 const minInterval=Number(g.min_interval_seconds)||MESSAGER_MIN_INTERVAL;
 const maxInterval=Number(g.max_interval_seconds)||MESSAGER_MAX_INTERVAL;
 const minRestFloor=Number(g.rest_min_floor)||MESSAGER_REST_MIN_FLOOR;
 const maxRestSeconds=Number(g.max_rest_seconds)||MESSAGER_MAX_REST_SECONDS;
 const maxWindows=Number(g.max_windows)||MESSAGER_MAX_WINDOWS;
 const minDeleteAfter=Number(g.min_delete_after_seconds)||MESSAGER_MIN_DELETE_AFTER;
 const maxDeleteAfter=Number(g.max_delete_after_seconds)||MESSAGER_MAX_DELETE_AFTER;
 const checkinBufferMin=Number(g.checkin_buffer_minutes)||MESSAGER_CHECKIN_BUFFER_MINUTES;

 const missing=[],violations=[],warnings=[];
 if(!String(draft?.account||'').trim())missing.push('请选择发送账号');
 const chat=String(draft?.chat||'').trim().replace(/^#/,'');
 if(!chat)missing.push('请填写目标群聊 ID 或 @用户名');
 else if(!/^-?\d+$|^@[A-Za-z0-9_]{3,}$/.test(chat))violations.push('目标会话需为有效数字 ID 或 @用户名');
 if(draft?.is_forum&&(!String(draft?.topic||'').trim()||!/^[1-9]\d*$/.test(String(draft?.topic_id||''))))missing.push('论坛群请先识别并选择具体发送话题');

 const msgs=parseMessagerMessages(draft?.messagesText);
 const uniqueCount=new Set(msgs).size;
 if(!msgs.length)missing.push('请至少填写 1 条发言内容');
 else if(msgs.length>maxPool)violations.push(`候选发言条数不能超过 ${maxPool} 条`);
 const over=msgs.findIndex(t=>t.length>maxMsgLen);
 if(over>=0)violations.push(`第 ${over+1} 条发言超过 ${maxMsgLen} 字上限`);
 if(msgs.length>=1&&uniqueCount===1&&Number(draft?.total_count)>1&&draft?.order==='random'){
  warnings.push('建议填写多条不同文案，避免重复文本高频发送触发 Telegram 官方风控（如 FLOOD_WAIT / 账号限制）');
 }

 const total=numVal(draft?.total_count);
 if(!Number.isInteger(total)||total<1||total>maxTotal)violations.push(`总发送条数必须为 1–${maxTotal} 之间的整数`);
 if(uniqueCount>=1&&Number.isInteger(total)&&total>uniqueCount&&(uniqueCount<15||total>=uniqueCount*2)){
  const avgRepeat=(total/uniqueCount).toFixed(1);
  warnings.push(`当前仅有 ${uniqueCount} 条不重复文案，计划发送 ${total} 条（平均每条约重复 ${avgRepeat} 次），建议点击「补齐不重复语料」扩充文案库`);
 }

 const lo=numVal(draft?.interval_min_seconds),hi=numVal(draft?.interval_max_seconds);
 const batch=numVal(draft?.batch_size??MESSAGER_DEFAULT_BATCH);
 if(!Number.isInteger(lo)||lo<minInterval||lo>maxInterval){
  violations.push(`句间最小间隔必须为 ${minInterval}–${maxInterval} 秒（最低 ${minInterval} 秒）`);
 }
 if(!Number.isInteger(hi)||hi<minInterval||hi>maxInterval){
  violations.push(`句间最大间隔必须为 ${minInterval}–${maxInterval} 秒`);
 }else if(Number.isInteger(lo)&&hi<lo){
  violations.push('句间最大间隔不能小于最小间隔');
 }
 if(!Number.isInteger(batch)||batch<1||batch>maxBatch){
  violations.push(`每批发送条数必须在 1–${maxBatch} 之间`);
 }else if(batch>50){
  warnings.push(`单批连发 ${batch} 条较多，建议适当分批并保留批间休息以降低 Telegram 官方限流概率`);
 }

 const needRest=Number.isInteger(total)&&Number.isInteger(batch)&&batch<total;
 const rLo=numVal(draft?.rest_min_seconds??MESSAGER_DEFAULT_REST_MIN);
 const rHi=numVal(draft?.rest_max_seconds??MESSAGER_DEFAULT_REST_MAX);
 if(needRest){
  if(!Number.isInteger(rLo)||rLo<minRestFloor||rLo>maxRestSeconds){
   violations.push(`批间休息最短时长必须在 ${minRestFloor}–${maxRestSeconds} 秒之间`);
  }
  if(!Number.isInteger(rHi)||rHi<minRestFloor||rHi>maxRestSeconds){
   violations.push(`批间休息最长时长必须在 ${minRestFloor}–${maxRestSeconds} 秒之间`);
  }else if(Number.isInteger(rLo)&&rHi<rLo){
   violations.push('批间休息最长时长不能小于最短时长');
  }
 }

 const tkey=messagerTargetKey(draft?.account,chat);
 const todaySent=Number((messagerPayload?.today_counts||{})[tkey]||0);
 const checkinSchedule=resolveCheckinSchedule(messagerPayload,cfg,status);
 const windowsEnabled=Boolean(draft?.windows_enabled);
 const windows=Array.isArray(draft?.windows)?draft.windows:[];
 let windowSum=0;
 let immediateCount=Number.isInteger(total)?total:0;
 const timeRe=/^(?:[01]\d|2[0-3]):[0-5]\d$/;

 if(windowsEnabled){
  if(!windows.length)violations.push('启用「每日 / 指定时间段定量发送」后请至少添加 1 个时间段');
  else if(windows.length>maxWindows)violations.push(`最多允许配置 ${maxWindows} 个时间段`);
  const validPairs=[];
  windows.forEach((w,idx)=>{
   const tag=windows.length>1?`第 ${idx+1} 个时间段`:'时间段';
   const s=String(w?.start_time||'').trim(),e=String(w?.end_time||'').trim();
   const cnt=numVal(w?.count);
   const rawMin=w?.min_count;
   const hasMin=rawMin!==''&&rawMin!==null&&rawMin!==undefined&&Number(rawMin)!==0;
   const minCnt=hasMin?numVal(rawMin):0;
   if(!Number.isInteger(cnt)||cnt<1||cnt>maxTotal){
    violations.push(`${tag}的发送条数必须为 1–${maxTotal} 之间的整数`);
   }else{
    windowSum+=cnt;
   }
   if(hasMin){
    if(!Number.isInteger(minCnt)||minCnt<1||minCnt>maxTotal){
     violations.push(`${tag}的数量条件（不少于 X 条）必须为 1–${maxTotal} 之间的整数（留空或 0 表示不限）`);
    }else if(Number.isInteger(cnt)&&cnt>=1&&cnt<minCnt){
     violations.push(`${tag}设定条数（${cnt} 条）不能少于其数量条件（不少于 ${minCnt} 条）`);
    }
   }
   if(!timeRe.test(s)||!timeRe.test(e)){
    violations.push(`${tag}的开始时间与结束时间必须为 HH:MM（00:00–23:59）`);
   }else if(s===e){
    violations.push(`${tag}的开始时间与结束时间不能相同`);
   }else{
    validPairs.push({idx,s,e,cnt});
    if(checkinSchedule.enabled){
     const gap=windowCheckinGapMinutes(s,e,checkinSchedule.time);
     if(gap!==null&&gap<checkinBufferMin){
      violations.push(`当前已启用每日定时签到（${checkinSchedule.time}），${tag}（${s}–${e}）须与签到时间至少间隔 ${checkinBufferMin} 分钟（当前相差 ${gap} 分钟，请避开 ${checkinSchedule.avoid_start}–${checkinSchedule.avoid_end}）`);
     }
    }
    if(Number.isInteger(lo)&&lo>=minInterval){
     const [sh,sm]=s.split(':').map(Number),[eh,em]=e.split(':').map(Number);
     const sSec=sh*3600+sm*60,eSec=eh*3600+em*60;
     const winSec=eSec>sSec?(eSec-sSec):(86400-(sSec-eSec));
     const maxSafe=Math.floor(winSec/lo)+1;
     if(hasMin&&Number.isInteger(minCnt)&&minCnt>1&&(minCnt-1)*lo>winSec){
      violations.push(`时间段 ${s}–${e} 在句间 ≥${lo} 秒间隔下最多支持 ${maxSafe} 条，无法满足「不少于 ${minCnt} 条」条件`);
     }
     if(Number.isInteger(cnt)&&cnt>1&&(cnt-1)*lo>winSec){
      violations.push(`时间段 ${s}–${e} 在句间 ≥${lo} 秒间隔下最多支持 ${maxSafe} 条（当前设 ${cnt} 条），请调短间隔或减少该时段条数`);
     }
    }
   }
  });
  for(let i=0;i<validPairs.length;i++){
   for(let j=i+1;j<validPairs.length;j++){
    const a=validPairs[i],b=validPairs[j];
    if(windowsOverlap(a.s,a.e,b.s,b.e)){
     violations.push(`第 ${a.idx+1} 个时间段（${a.s}–${a.e}）与第 ${b.idx+1} 个时间段（${b.s}–${b.e}）存在时间重叠，请调整`);
    }
   }
  }
  if(Number.isInteger(total)&&windowSum>total){
   violations.push(`各时间段设定发送条数合计（${windowSum} 条）不能超过按分批间隔定量发送的计划总条数（${total} 条）`);
  }
  immediateCount=Number.isInteger(total)?Math.max(0,total-windowSum):0;
 }

 const deleteAfterEnabled=Boolean(draft?.delete_after_enabled);
 const deleteSec=numVal(draft?.delete_after_seconds??MESSAGER_DEFAULT_DELETE_AFTER);
 if(deleteAfterEnabled&&(!Number.isInteger(deleteSec)||deleteSec<minDeleteAfter||deleteSec>maxDeleteAfter)){
  violations.push(`发送后自动删除保留时间必须在 ${minDeleteAfter}–${maxDeleteAfter} 秒之间`);
 }

 let estimateText='';
 const zone=checkinSchedule.timezone||status?.automation?.settings?.timezone||'Asia/Hong_Kong';
 const nowMs=status?.server_time?status.server_time*1000:Date.now();
 if(!violations.length&&Number.isInteger(total)&&total>=1){
  const batches=Math.ceil(total/batch);
  const interBreaks=Math.max(0,batches-1);
  const etaNow=estimateMessagerCompletion(draft,{nowMs,zone,startMsOverride:nowMs});
  const estSec=etaNow.totalSeconds;
  const etaFinishTag=etaNow.clockText?` · 若现在启动预计 ${etaNow.clockText} 完成`:'';
  const delPart=deleteAfterEnabled?` · 发出约 ${formatDuration(deleteSec)} 后自动删除`:'';
  if(!windowsEnabled){
   estimateText=total===1
    ?`共发送 1 条（单次发送约需 5–10 秒）${delPart}${etaFinishTag}`
    :`预计分 ${batches} 批发完（总耗时约 ${formatDuration(estSec)}）· 句间 ${lo===hi?`${lo} 秒起 + 随机抖动`:`${lo}–${hi} 秒随机`}${interBreaks>0?` · 每批最多 ${batch} 条，批间休息 ${formatDuration(rLo)}–${formatDuration(rHi)}`:''}${delPart}${etaFinishTag}`;
  }else{
   const dailyCount=windows.filter(w=>normalizeWindowScheduleMode(w)==='daily').length;
   const minCountNum=windows.filter(w=>Number(w?.min_count)>0).length;
   const schedNotes=[dailyCount?`${dailyCount} 个每日独立时段`:'',minCountNum?`${minCountNum} 个设最低条数`:''].filter(Boolean).join('、');
   const remainderNote=immediateCount>0?`其余 ${immediateCount} 条按分批间隔立即发送`:'全部在指定时间段内按批发送';
   estimateText=`已配置 ${windows.length} 个特定时段${schedNotes?`（${schedNotes}）`:''} · 时段合计 ${windowSum} / ${total} 条（${remainderNote}）· 每批最多 ${batch} 条 · 句间 ${lo}–${hi} 秒${needRest?` · 批间休息 ${formatDuration(rLo)}–${formatDuration(rHi)}`:''}${delPart}${etaFinishTag}`;
  }
 }
 if(checkinSchedule.enabled&&(!windowsEnabled||immediateCount>0)){
  warnings.push(`已启用每日 ${checkinSchedule.time} 自动签到：若任务运行进入 ${checkinSchedule.avoid_start}–${checkinSchedule.avoid_end} 将自动暂停让路`);
 }
 const errors=[...violations,...missing];
 const joinCheckin=Boolean(draft?.join_checkin);
 return {ok:errors.length===0,hasViolations:violations.length>0,errors,violations,missing,warnings,estimateText,messageCount:msgs.length,uniqueCount,todaySent,checkinSchedule,needRest,windowsEnabled,windowSum,immediateCount,windowsCount:windows.length,deleteAfterEnabled,deleteSec,joinCheckin,maxTotal,maxBatch,maxPool};
}

export function messagerPrecheckHtml(draft,visibleAvailable=true,messagerPayload=null,cfg=null,status=null){
 const risk=evaluateMessagerRisk(draft,messagerPayload,cfg,status);
 const boxClass=risk.hasViolations?'is-blocked':risk.ok?'is-safe':'is-pending';
 const heading=risk.hasViolations?'校验未通过（无法启动）':risk.ok?'节奏与官方风控校验通过':'请先完善目标会话与发言内容';
 const countTag=risk.todaySent>0?` · 今日已发 ${risk.todaySent} 条`:'';
 const schNote=risk.checkinSchedule.enabled
  ?`<li>已开启每日 <strong>${esc(risk.checkinSchedule.time)}</strong> 自动签到：群聊定时时间段须避开 <strong>${esc(risk.checkinSchedule.avoid_start)}–${esc(risk.checkinSchedule.avoid_end)}</strong>（前后 ≥ 30 分钟）；关联签到执行则自动顺延接续</li>`
  :'<li>未启用每日自动签到；若开启定时签到，关联预设会在签到完成后自动接续执行，独立定时时段自动避让前后 30 分钟</li>';
 const delNote=risk.deleteAfterEnabled&&Number.isInteger(risk.deleteSec)
  ?`<li>已开启防留痕定时删除：发出约 <strong>${esc(formatDuration(risk.deleteSec))}</strong> 后自动撤回（仅删除本轮登记正式 ID 且正文 100% 一致的本人消息，绝不误删）</li>`
  :'';
 const linkedNote=risk.joinCheckin
  ?'<li>已加入「每日/手动签到任务」：将在签到工作台集中展示，并在签到完成后自动排队执行今日剩余配额</li>'
  :'';
 const totalTarget=Number(draft?.total_count);
 const hasLocalCorpus=hasAvailableLocalCorpus(messagerPayload);
 const canExpandToTarget=hasLocalCorpus&&Number.isInteger(totalTarget)&&totalTarget>risk.uniqueCount&&risk.uniqueCount<risk.maxPool;
 const expandTargetCount=canExpandToTarget?Math.min(risk.maxPool,totalTarget):0;
 return `<div class="messager-precheck ${boxClass}" role="${risk.hasViolations?'alert':'status'}">
  <div class="messager-precheck-head"><strong>${heading}</strong><span>候选文案 ${risk.messageCount} 条（唯一 ${risk.uniqueCount} 条）${esc(countTag)}</span></div>
  ${risk.errors.length?`<ul class="messager-precheck-list">${risk.errors.map(err=>`<li>${esc(err)}</li>`).join('')}</ul>`:''}
  ${!risk.hasViolations&&risk.estimateText?`<p>${esc(risk.estimateText)}</p>`:''}
  ${risk.warnings.length?`<p class="small-note messager-precheck-warn">${esc(risk.warnings.join('；'))}</p>`:''}
  ${canExpandToTarget?`<div class="messager-precheck-actions">${button('messager-expand-to-total',`补齐不重复语料至 ${expandTargetCount} 条`,{kind:'small',iconName:'spark'})}</div>`:''}
  <ul class="messager-guardrails">
   <li>句间基础间隔下限 <strong>≥ ${MESSAGER_MIN_INTERVAL} 秒</strong>，批内复用单一浏览器并保持发完即走，批间自动释放浏览器与执行锁</li>
   <li>每批发送前后自动备份并无损恢复原会话草稿；连贯语料建议配合「按列表顺序」分句发出</li>
   <li>针对 Telegram 官方风控防护：遇群聊慢速模式自动等待冷却后继续；若触发 <code>FROZEN</code>、<code>PEER_FLOOD</code>、长时/连续 <code>FLOOD_WAIT</code> 或禁言立即熔断停止</li>
   <li>若网络波动出现仅临时消息 ID 或滚屏未完全对齐，将自动重试同步而非盲目中断；已取得正式 ID 的消息照常延时撤回</li>
   ${linkedNote}
   ${delNote}
   ${schNote}
  </ul>
  ${visibleAvailable?'':'<p class="small-note">当前服务器无可视桌面，将使用后台浏览器执行。</p>'}
 </div>`;
}

export function messagerTargetProbeHtml(probeState){
 if(!probeState||(!probeState.loading&&!probeState.result&&!probeState.error))return '';
 if(probeState.loading)return '<div class="messager-probe-box is-loading" role="status">正在后台只读检查账号登录状态、会话权限与输入框可用性（绝不发送消息）…</div>';
 const res=probeState.result;
 if(probeState.error)return `<div class="messager-probe-box is-bad" role="alert"><strong>只读检查未完成</strong>：${esc(probeState.error)}</div>`;
 if(!res)return '';
 if(res.ok){
  return `<div class="messager-probe-box is-ok" role="status"><strong>只读检查通过</strong>：${esc(res.name||res.chat)}${res.topic?`（${esc(res.topic)}）`:''} 输入框正常，无账号冻结、官方限制或禁言（${esc(res.elapsed??'')}s）</div>`;
 }
 return `<div class="messager-probe-box is-bad" role="alert"><strong>只读检查拦截</strong>：${esc(res.error||'目标会话当前不可发言')}${res.elapsed!=null?`（${esc(res.elapsed)}s）`:''}</div>`;
}

export function messagerTopicsFieldHtml(draft,topicsState){
 const chat=String(draft?.chat||'').trim().replace(/^#/,'');
 if(/^[1-9]\d*$/.test(chat))return '<div class="field topic-field"><span>发送位置</span><span class="topic-normal" role="status">机器人或私聊 · 无话题</span></div>';
 const loading=Boolean(topicsState?.loading),error=topicsState?.error||'',data=topicsState?.data;
 const refresh=button('messager-load-topics',loading?'正在识别…':'识别 / 刷新话题',{kind:'small',disabled:loading||!chat||!draft?.account,extra:'id="messager-load-topics"'});
 if(loading)return `<div class="field topic-field"><span>发送位置</span><div class="topic-loading" role="status">正在识别会话并读取话题…</div>${refresh}</div>`;
 if(draft?.is_forum||data?.is_forum){
  const items=data?.topics||[];
  const exists=items.some(item=>item.id===draft.topic_id&&item.title===draft.topic);
  const selectedChoice=exists?draft.topic_id:(draft.topic&&draft.topic_id?'__existing':'');
  const legacyNote=draft.topic_id?'（原选择，建议刷新核对）':'（缺少话题 ID，请点击识别并选择）';
  const choices=option('','请选择发送话题',selectedChoice)+(!exists&&draft.topic?option('__existing',draft.topic+legacyNote,selectedChoice):'')+items.map(item=>option(item.id,item.title+(items.filter(o=>o.title===item.title).length>1?' · #'+item.id:'')+(item.closed?' · 已关闭':''),selectedChoice)).join('');
  return `<div class="field topic-field"><span>发送到论坛话题 <span class="required-mark">必选</span></span><select id="messager-topic-select" data-messager-topic-choice aria-label="发言目标话题">${choices}</select>${refresh}<small>${esc(draft.title||chat)}${draft.topic&&draft.topic_id?' → '+esc(draft.topic):'：请选择具体话题'}</small>${error?`<small role="alert" class="topic-error">${esc(error)}</small>`:''}</div>`;
 }
 return `<div class="field topic-field"><span>发送位置</span>${data&&!data.is_forum?'<span class="topic-normal" role="status">普通群组 · 无话题</span>':'<span class="topic-normal">若为论坛群，请点击右侧识别话题</span>'}${refresh}${error?`<small role="alert" class="topic-error">${esc(error)}</small>`:''}</div>`;
}

const DELETE_STATUS_LABELS = {
 scheduled:'待定时删',
 deleted:'已删除',
 already_gone:'已不存在',
 skipped_mismatch:'安全跳过',
 no_server_mid:'无正式ID',
 delete_failed:'删除失败',
};

export function isMessagerSlotActive(slot){
 return Boolean(slot&&['running','waiting','waiting_checkin','paused','stopping'].includes(slot.status));
}

export function extractMessagerRuns(messagerPayload,liveSummary){
 const payloadRuns=Array.isArray(messagerPayload?.runs)?messagerPayload.runs:[];
 const liveRuns=Array.isArray(liveSummary?.runs)?liveSummary.runs:[];
 if(!payloadRuns.length&&!liveRuns.length){
  const single=mergeMessagerRuntime(messagerPayload?.state,liveSummary);
  if(!single)return [];
  const pCnt=Number(single.pending_delete_count??(single.pending_deletes||[]).length??0);
  if(!single.run_id&&single.status==='idle'&&pCnt<=0)return [];
  return [single];
 }
 const byKey=new Map();
 const keyOfSlot=(r,idx)=>String(r?.account||r?.run_id||`slot-${idx}`);
 payloadRuns.forEach((r,idx)=>{
  if(!r||typeof r!=='object')return;
  byKey.set(keyOfSlot(r,idx),{...r,logs:Array.isArray(r.logs)?r.logs:[]});
 });
 liveRuns.forEach((r,idx)=>{
  if(!r||typeof r!=='object')return;
  const k=keyOfSlot(r,idx);
  const existing=byKey.get(k);
  if(existing){
   byKey.set(k,{...existing,...r,logs:(existing.logs&&existing.logs.length)?existing.logs:(Array.isArray(r.logs)?r.logs:[])});
  }else{
   const stateLogs=(messagerPayload?.state?.run_id&&messagerPayload.state.run_id===r.run_id&&Array.isArray(messagerPayload.state.logs))?messagerPayload.state.logs:[];
   byKey.set(k,{...r,logs:Array.isArray(r.logs)&&r.logs.length?r.logs:stateLogs});
  }
 });
 const sharedPending=Array.isArray(messagerPayload?.state?.pending_deletes)?messagerPayload.state.pending_deletes:[];
 const sharedPendingCount=Number(liveSummary?.pending_delete_count??messagerPayload?.state?.pending_delete_count??sharedPending.length??0);
 const out=[...byKey.values()].map(r=>{
  if(r.pending_delete_count===undefined&&sharedPendingCount>0)return {...r,pending_delete_count:sharedPendingCount,pending_deletes:sharedPending};
  return r;
 });
 out.sort((a,b)=>{
  const aa=isMessagerSlotActive(a)?1:0,ba=isMessagerSlotActive(b)?1:0;
  if(aa!==ba)return ba-aa;
  return String(b.ended_at||b.started_at||'').localeCompare(String(a.ended_at||a.started_at||''));
 });
 return out;
}

export function findMessagerRunForAccount(runs,account,liveSummary=null){
 const list=Array.isArray(runs)?runs:[];
 const acc=String(account||'');
 if(acc){
  const matched=list.find(r=>String(r?.account||'')===acc);
  if(matched)return matched;
 }
 if(!acc&&list.length)return list[0];
 if(liveSummary&&(!acc||String(liveSummary.account||'')===acc)){
  return liveSummary;
 }
 return null;
}

export function mergeMessagerRuntime(rt,live){
 if(!live)return rt;
 if(live.active||!rt||live.run_id===rt.run_id){
  if(live.account&&rt?.account&&live.account!==rt.account)return rt;
  return {...rt,...live,logs:rt?.logs||[]};
 }
 return rt;
}

function messagerAccountAttr(runtime){
 const acc=String(runtime?.account||'');
 const rid=String(runtime?.run_id||'');
 return `${acc?` data-account="${esc(acc)}"`:''}${rid?` data-run-id="${esc(rid)}"`:''}`;
}

function messagerSlotBodyHtml(runtime,zone='Asia/Hong_Kong',serverTime=null,{showAccountControls=false}={}){
 const pendingCount=Number(runtime?.pending_delete_count ?? (runtime?.pending_deletes||[]).length ?? 0);
 const meta=STATUS_META[runtime.status]||STATUS_META.idle;
 const isActive=isMessagerSlotActive(runtime);
 const isPaused=runtime.status==='paused';
 const isStopping=runtime.status==='stopping';
 const pauseRequested=Boolean(!isPaused&&!isStopping&&runtime.pause_requested);
 const sent=Number(runtime.sent_count||0),total=Math.max(1,Number(runtime.total_count||1));
 const pct=Math.min(100,Math.round(sent*100/total));
 const nowMs=serverTime?serverTime*1000:Date.now();
 let countdown='';
 let etaTag='';
 if(isActive&&runtime.next_send_at){
  const targetMs=Date.parse(runtime.next_send_at);
  if(!Number.isNaN(targetMs)){
   const sec=Math.max(0,Math.ceil((targetMs-nowMs)/1000));
   countdown=`距离下次动作：约 ${formatDuration(sec)}`;
  }
 }
 if(isActive&&runtime.estimated_finish_at){
  const finClk=formatEtaClock(runtime.estimated_finish_at,nowMs,zone);
  const remEta=Number(runtime.estimated_remaining_seconds||0);
  if(finClk)etaTag=`预计 ${finClk} 完成${remEta>0?`（余约 ${formatDuration(remEta)}）`:''}`;
 }
 const unmetList=Array.isArray(runtime.unmet_conditions)?runtime.unmet_conditions:[];
 const deletedCount=Number(runtime.deleted_count||0);
 const delStat=deletedCount>0||pendingCount>0||runtime.delete_after_enabled
  ?` · 已删 ${deletedCount}${pendingCount>0?` · 待删 ${pendingCount}`:''}`
  :'';
 const accName=String(runtime.account||runtime.task?.account||'');
 const targetLabel=runtime.target_name||runtime.task?.title||runtime.task?.chat||runtime.chat||'未指定目标';
 const topicLabel=runtime.topic||runtime.task?.topic||'';
 const queuedCount=Number(runtime.queued_count||0);
 const linkedTag=runtime.triggered_by_checkin?'<span class="tag tag-checkin">签到联动</span>':'';
 const stopCutTag=(isActive&&runtime.hard_stop_time)?`<span class="tag">${esc(runtime.hard_stop_time)} 自动停止</span>`:'';
 const queueTag=queuedCount>0?`<span class="tag">后续排队 ${queuedCount} 个</span>`:'';
 const accAttr=messagerAccountAttr(runtime);
 const inlineSlotCtrls=(showAccountControls&&isActive)
  ?`<div class="messager-slot-controls actions">${isPaused?button('resume-messager','继续',{kind:'small',primary:true,iconName:'play',extra:accAttr}):pauseRequested?`${button('pause-messager','正在暂停…',{kind:'small',disabled:true,extra:accAttr})}${button('resume-messager','继续',{kind:'small',primary:true,iconName:'play',extra:accAttr})}`:button('pause-messager','暂停',{kind:'small',disabled:isStopping,extra:accAttr})}${button('stop-messager','停止',{kind:'small danger',iconName:'stop',disabled:isStopping,extra:accAttr})}</div>`
  :'';
 const logs=(runtime.logs||[]).slice(-15).reverse();
 const totalCountNum=Number(runtime.total_count||0);
 const canContinue=Boolean(!isActive&&['stopped','failed','interrupted'].includes(runtime.status)&&sent>0&&sent<totalCountNum&&(runtime.can_continue||(Array.isArray(runtime.task?.messages)&&runtime.task.messages.length>0)));
 const remContinue=Math.max(0,totalCountNum-sent);
 const continueBar=canContinue
  ?`<div class="messager-runtime-actions"><span class="small-note">当前已发送 <strong>${sent} / ${totalCountNum}</strong> 条，尚余 <strong>${remContinue}</strong> 条未完成，可从断点直接接续发送。</span><div class="actions">${button('continue-messager',`继续发送剩余 ${remContinue} 条`,{kind:'small',primary:true,iconName:'play',extra:accAttr})}</div></div>`
  :'';
 const pendingBar=!isActive&&pendingCount>0
  ?`<div class="messager-runtime-actions"><span class="small-note">当前仍有 <strong>${pendingCount}</strong> 条已登记正式 ID 的消息待清理（将严格核对本人消息与原文后删除）。</span><div class="actions">${button('cleanup-messager-deletes',`立即清理待删消息（${pendingCount} 条）`,{kind:'small',primary:!canContinue,iconName:'trash'})}${button('clear-messager-deletes','忽略待删记录',{kind:'small ghost'})}</div></div>`
  :'';
 const unmetBar=unmetList.length
  ?`<div class="evidence-block draft-warning"><div class="eyebrow">子时段最低数量条件未达标</div><p class="small-note">${esc(unmetList.join('；'))}</p></div>`
  :'';
 const headingPrefix=showAccountControls&&accName?`<span class="tag">${esc(accName)}</span> `:'';
 return `<div class="messager-runtime-head">
   <div><div class="eyebrow">${showAccountControls?'账号发言槽位':'发言执行状态'}</div><h2>${headingPrefix}${esc(targetLabel)}${topicLabel?` · ${esc(topicLabel)}`:''}</h2></div>
   <div class="messager-runtime-right">${linkedTag}${stopCutTag}${queueTag}<span class="status-badge ${meta.cls}"><span aria-hidden="true">${meta.symbol}</span>${esc(meta.label)}</span><strong class="messager-progress-num">${sent} / ${Number(runtime.total_count||0)}${esc(delStat)}</strong>${inlineSlotCtrls}</div>
  </div>
  <div class="messager-progress-track" role="progressbar" aria-valuenow="${sent}" aria-valuemin="0" aria-valuemax="${Number(runtime.total_count||0)}"><span class="messager-progress-fill ${meta.cls}" style="width:${pct}%"></span></div>
  <p class="small-note messager-phase-line">${esc(runtime.phase||runtime.stop_reason||'准备就绪')}${countdown?` · <strong>${esc(countdown)}</strong>`:''}${etaTag?` · <span class="messager-eta-badge">${esc(etaTag)}</span>`:''}</p>
  ${unmetBar}${continueBar}${pendingBar}
  ${runtime.risk_error&&(runtime.status==='halted_risk'||runtime.status==='failed')?`<div class="evidence-block error-block"><div class="eyebrow">${runtime.status==='halted_risk'?'Telegram 官方风控 / 限制熔断详情':'异常终止详情'}</div><pre>${esc(runtime.risk_error)}</pre></div>`:''}
  ${logs.length?`<details class="messager-logs"><summary>最近发送记录（${logs.length} 条）</summary><div class="messager-log-list">${logs.map(item=>{const dtag=item.delete_status?`<span class="tag">${esc(DELETE_STATUS_LABELS[item.delete_status]||item.delete_status)}</span>`:'';return `<div class="messager-log-item ${item.ok?'':'is-error'}"><span class="mono">${esc(formatTime(item.time,zone)||item.time||'')}</span><span>${item.ok?`#${item.index||''} ${esc(item.text)}`:esc(item.text)}</span>${item.mid?`<span class="muted mono">mid:${esc(item.mid)}</span>`:''}${dtag}</div>`;}).join('')}</div></details>`:''}`;
}

export function messagerRuntimeCardHtml(runtimeOrRuns,zone='Asia/Hong_Kong',serverTime=null){
 if(Array.isArray(runtimeOrRuns)){
  const slots=runtimeOrRuns.filter(r=>{
   if(!r||typeof r!=='object')return false;
   const pCnt=Number(r.pending_delete_count??(r.pending_deletes||[]).length??0);
   return Boolean(r.run_id||r.status!=='idle'||pCnt>0);
  });
  if(!slots.length)return '';
  if(slots.length===1)return messagerSlotBodyHtml(slots[0],zone,serverTime,{showAccountControls:false});
  const activeSlots=slots.filter(isMessagerSlotActive);
  const allPaused=activeSlots.length>0&&activeSlots.every(r=>r.status==='paused');
  const multiCtrl=activeSlots.length
   ?`<div class="actions">${allPaused?button('resume-messager','全部继续',{kind:'small',primary:true,iconName:'play',extra:'data-account="__all__"'}):`${button('pause-messager','全部暂停',{kind:'small',extra:'data-account="__all__"'})}${activeSlots.some(r=>r.status==='paused')?button('resume-messager','全部继续',{kind:'small',iconName:'play',extra:'data-account="__all__"'}):''}`}${button('stop-messager','全部停止',{kind:'small danger',iconName:'stop',extra:'data-account="__all__"'})}</div>`
   :'';
  return `<div class="messager-multi-head"><div><div class="eyebrow">多账号并行发言控制台</div><h2>${activeSlots.length?`当前有 ${activeSlots.length} 个账号并行运行中`:`最近 ${slots.length} 个账号发言记录`}</h2></div>${multiCtrl}</div><div class="messager-slots-grid">${slots.map(slot=>`<article class="messager-runtime-slot" data-run-account="${esc(slot.account||'')}">${messagerSlotBodyHtml(slot,zone,serverTime,{showAccountControls:true})}</article>`).join('')}</div>`;
 }
 const pendingCount=Number(runtimeOrRuns?.pending_delete_count ?? (runtimeOrRuns?.pending_deletes||[]).length ?? 0);
 if(!runtimeOrRuns||(!runtimeOrRuns.run_id&&runtimeOrRuns.status==='idle'&&pendingCount<=0))return '';
 return messagerSlotBodyHtml(runtimeOrRuns,zone,serverTime,{showAccountControls:false});
}

export function messagerReservationsBarHtml(reservations,active=false,{zone='Asia/Hong_Kong',nowMs=Date.now()}={}){
 const items=(Array.isArray(reservations)?reservations:[]).filter(r=>r&&!r.expired);
 if(!items.length)return '';
 const rows=items.map(r=>{
  const isScheme=(r.kind||'scheme')==='scheme'||r.window_id==='__scheme__';
  const modeLbl=r.schedule_mode==='once'?'单次预约':r.schedule_mode==='weekly'?(r.weekday_label||formatWeekdaysLabel(r.weekdays)||'每周预约'):(isScheme?'每日预约':'每日子时段');
  const modeCls=(r.schedule_mode==='once'||r.schedule_mode==='weekly')?'tag-selected':'tag-checkin';
  const timeTip=r.active_now
   ?(isScheme?`启动窗进行中`:`进行中 · 距结束约 ${formatDuration(Number(r.seconds_until_end||0))}`)
   :`${r.anchor_date||''} · 距开始约 ${formatDuration(Number(r.seconds_until_start||0))}`;
  const etaClock=r.estimated_finish_at?formatEtaClock(r.estimated_finish_at,nowMs,zone):'';
  const etaNote=etaClock?` · 预计 ${etaClock} 完成`:'';
  const winAttr=isScheme?'':` data-win-id="${esc(r.window_id||'')}"`;
  return `<div class="messager-res-item" data-res-task="${esc(r.task_id)}" data-res-win="${esc(r.window_id||'')}">
   <div class="messager-res-main">
    <strong>${esc(r.task_name||r.target_name||r.chat)}</strong>
    <span class="tag ${modeCls}">${esc(modeLbl)}</span>
    <span class="mono messager-res-window">${esc(r.start_time)}–${esc(r.end_time)}${isScheme?' 启动':''}${isScheme&&r.stop_time?` · ${esc(r.stop_time)} 停止`:''}</span>
    <span class="small-note">${esc(r.account)} → ${esc(r.target_name||r.chat)} · ${Number(r.count||0)} 条 · ${esc(timeTip)}${esc(etaNote)}</span>
   </div>
   <div class="actions">${isScheme?button('messager-preset-reserve','调整预约',{kind:'small',disabled:active,extra:`data-id="${esc(r.task_id)}"`}):''}${button('messager-preset-cancel-reserve','取消预约',{kind:'small ghost',disabled:active,extra:`data-id="${esc(r.task_id)}"${winAttr}`})}</div>
  </div>`;
 }).join('');
 return `<div class="messager-res-head"><span class="eyebrow">近期方案预约与定时子时段（${items.length}）</span><span class="small-note">整套方案按预约启动时间窗触发并完整跑完；特定子时段按各自起止时间执行与收口</span></div><div class="messager-res-list">${rows}</div>`;
}

export function messagerPresetsHtml(tasks,active,currentDraftId='',todayTaskCounts={},queuedIds=null,{zone='Asia/Hong_Kong',nowMs=Date.now(),summaryMap=null,activeAccounts=null}={}){
 if(!tasks?.length)return empty('暂无已保存的发言预设','在下方表单填写目标群聊与语料后可保存为常用预设，保存后将置顶展示并支持默认载入或预约执行。');
 const qSet=queuedIds instanceof Set?queuedIds:new Set(Array.isArray(queuedIds)?queuedIds:[]);
 const actAccSet=activeAccounts instanceof Set?activeAccounts:(Array.isArray(activeAccounts)?new Set(activeAccounts):null);
 const globalBusy=typeof active==='boolean'?active:Boolean(active);
 return `<div class="messager-preset-grid">${tasks.map(t=>{
  const accBusy=actAccSet?actAccSet.has(t.account):globalBusy;
  const cardBusy=Boolean(globalBusy||accBusy);
  const winEnabled=t.windows_enabled!==undefined?Boolean(t.windows_enabled):(t.mode==='window');
  const wins=winEnabled?(Array.isArray(t.windows)&&t.windows.length?t.windows:[{start_time:t.start_time,end_time:t.end_time,count:t.total_count,min_count:t.min_count||0,daily_enabled:t.daily_enabled,once_enabled:t.once_enabled}]):[];
  const anyDaily=wins.some(w=>normalizeWindowScheduleMode(w)==='daily');
  const resCfg=normalizeSchemeReservation(t.reservation);
  const resEnabled=resCfg.enabled;
  const stopSuffix=resCfg.stop_time?`（${resCfg.stop_time}停）`:'';
  const resBadge=resEnabled
   ?(resCfg.schedule_mode==='weekly'
     ?`${formatWeekdaysLabel(resCfg.weekdays)} ${resCfg.start_time}–${resCfg.end_time}启动${stopSuffix}`
     :resCfg.schedule_mode==='daily'
      ?`每日 ${resCfg.start_time}–${resCfg.end_time}启动${stopSuffix}`
      :`单次预约 ${resCfg.start_time}–${resCfg.end_time}${stopSuffix}`)
   :'';
  const tagText=winEnabled
   ?(wins.length>1?`${anyDaily?'每日定时 · ':''}${wins.length} 个特定时段`:`${anyDaily?'每日定时 · ':''}${wins[0].start_time}–${wins[0].end_time}`)
   :`每批 ${Number(t.batch_size||10)} 条 · 句间 ${t.interval_min_seconds}s`;
  const delText=t.delete_after_enabled?` · ${formatDuration(t.delete_after_seconds||MESSAGER_DEFAULT_DELETE_AFTER)}后删`:'';
  const batchInfo=`每批 ${Number(t.batch_size||10)} 条 · 句间 ${t.interval_min_seconds}–${t.interval_max_seconds}s · 批休 ${formatDuration(t.rest_min_seconds||300)}–${formatDuration(t.rest_max_seconds||600)}${delText}`;
  const winSummary=winEnabled?`<p class="small-note">特定子时段：${wins.map(w=>{const sm=normalizeWindowScheduleMode(w);const mc=Number(w.min_count||0);return `${esc(w.start_time)}–${esc(w.end_time)} (${Number(w.count||0)}条${mc>0?`·不少于${mc}条`:''}${sm==='daily'?'·每日':''})`;}).join('，')}</p>`:'';
  const sumItem=summaryMap?.get(t.id);
  const srvFin=sumItem?.estimate?.finish_at||sumItem?.next_reservation?.estimated_finish_at;
  const etaObj=estimateMessagerCompletion(t,{nowMs,zone});
  const finClock=srvFin?formatEtaClock(srvFin,nowMs,zone):etaObj.clockText;
  const durSec=Number(sumItem?.estimate?.total_seconds??etaObj.totalSeconds??0);
  const etaLine=`预计耗时约 ${formatDuration(durSec)}${finClock?` · ${resEnabled?`按预约预计 ${finClock} 完成`:`若现在启动预计 ${finClock} 完成`}`:''}`;
  const isSelected=Boolean(currentDraftId&&String(t.id||'')===String(currentDraftId));
  const sentToday=Number((todayTaskCounts||{})[t.id]||0);
  const remToday=Math.max(0,Number(t.total_count||0)-sentToday);
  const isQueued=qSet.has(t.id);
  const toggleBtn=winEnabled?button('toggle-messager-daily',anyDaily?'关闭每日定时':'开启每日定时',{kind:'small',disabled:cardBusy,extra:`data-id="${esc(t.id)}"`}):'';
  const reserveBtn=button('messager-preset-reserve',resEnabled?'调整预约':'预约执行',{kind:'small',disabled:cardBusy,extra:`data-id="${esc(t.id)}"`});
  const cancelResBtn=resEnabled?button('messager-preset-cancel-reserve','取消预约',{kind:'small ghost',disabled:cardBusy,extra:`data-id="${esc(t.id)}"`}):'';
  return `<article class="messager-preset-card${isSelected?' is-selected':''}" data-preset-id="${esc(t.id)}">
   <div class="messager-preset-head"><h3>${esc(t.name||t.title||t.chat)}</h3><div class="messager-preset-tags">${isSelected?'<span class="tag tag-selected">当前编辑</span>':''}${resEnabled?`<span class="tag tag-selected">${esc(resBadge)}</span>`:''}${t.join_checkin?'<span class="tag tag-checkin">已入签到</span>':''}${isQueued?'<span class="tag">待执行队列</span>':''}<span class="tag">${esc(tagText)}</span></div></div>
   <p class="small-note">${esc(t.account)} → ${esc(t.title||t.chat)}${t.topic?` (${esc(t.topic)})`:''}</p>
   <p class="small-note">目标 ${Number(t.total_count||0)} 条${sentToday>0?`（今日已发 ${sentToday} · 余 ${remToday} 条）`:''} · ${esc(batchInfo)} · 候选 ${(t.messages||[]).length} 句</p>
   <p class="small-note messager-eta-line">${esc(etaLine)}</p>
   ${winSummary}
   <div class="actions">${button('run-messager-preset','立即运行',{kind:'small',primary:true,iconName:'play',disabled:cardBusy,extra:`data-id="${esc(t.id)}"`})}${reserveBtn}${cancelResBtn}${button('load-messager-preset',isSelected?'已载入':'载入配置',{kind:'small',disabled:globalBusy,extra:`data-id="${esc(t.id)}"`})}${button('messager-preset-rename','改名',{kind:'small ghost',disabled:cardBusy,extra:`data-id="${esc(t.id)}"`})}${button('toggle-messager-checkin',t.join_checkin?'移出签到任务':'加入签到任务',{kind:'small',disabled:cardBusy,extra:`data-id="${esc(t.id)}"`})}${toggleBtn}${button('duplicate-messager-preset','复制',{kind:'small ghost',disabled:globalBusy,extra:`data-id="${esc(t.id)}"`})}${button('delete-messager-preset','删除',{kind:'small danger',disabled:cardBusy,extra:`data-id="${esc(t.id)}"`})}</div>
  </article>`;
 }).join('')}</div>`;
}

function messagerWinTimeFieldHtml(idx,label,fieldKey,value,openPicker,disabled){
 const short=fieldKey==='start_time'?'start':'end';
 const id=`messager-win-${short}-${idx}`;
 const pickerKey=id;
 const isOpen=openPicker===pickerKey;
 const placeholder=fieldKey==='start_time'?'20:00':'22:00';
 return `<div class="field">
  <label for="${id}">${esc(label)}</label>
  <div class="picker-wrap${isOpen?' is-open':''}" data-picker="${pickerKey}">
   <div class="picker-input-row">
    <input id="${id}" class="picker-input mono" type="text" inputmode="numeric" maxlength="5" autocomplete="off" placeholder="${placeholder}" data-messager-win="${fieldKey}" data-win-index="${idx}" value="${esc(value)}" aria-label="时间段 ${idx+1} ${esc(label)}" ${disabled?'disabled':''}>
    <button type="button" class="picker-trigger" data-action="toggle-messager-picker" data-picker-target="${pickerKey}" aria-label="选择时间段 ${idx+1} ${esc(label)}" aria-expanded="${isOpen?'true':'false'}" ${disabled?'disabled':''}>${icon('clock')}</button>
   </div>
   ${isOpen?timePopoverHtml(value):''}
  </div>
 </div>`;
}

export function messagerWindowsSummaryText(draft){
 const wins=Array.isArray(draft?.windows)?draft.windows:[];
 const total=Number(draft?.total_count);
 const sum=wins.reduce((acc,w)=>acc+(Number.isInteger(Number(w?.count))&&String(w?.count)!==''?Number(w.count):0),0);
 const totalStr=Number.isInteger(total)&&total>0?String(total):'--';
 if(!Number.isInteger(total)||total<1)return `已设 ${wins.length} 个时间段 · 时段条数合计 ${sum} 条`;
 if(sum>total)return `已设 ${wins.length} 个时间段 · 时段合计 ${sum} / ${totalStr} 条（超出总条数 ${sum-total} 条）`;
 if(sum===total)return `已设 ${wins.length} 个时间段 · 时段合计 ${sum} / ${totalStr} 条（全部在时段内分批发送）`;
 return `已设 ${wins.length} 个时间段 · 时段合计 ${sum} / ${totalStr} 条（余 ${total-sum} 条按分批间隔立即发送）`;
}

export function messagerWindowsListHtml(draft,openPicker,disabled,maxTotal=MESSAGER_MAX_TOTAL){
 const wins=Array.isArray(draft?.windows)?draft.windows:[];
 const safeMax=Math.max(1,Number(maxTotal)||MESSAGER_MAX_TOTAL);
 const canRemove=wins.length>1;
 return wins.map((w,idx)=>`<div class="messager-window-card" data-win-index="${idx}">
  <div class="messager-window-head">
   <strong>特定时段 ${idx+1}</strong>
   <div class="actions">
    <label class="check-label"><input type="checkbox" data-messager-win="daily_enabled" data-win-index="${idx}" ${normalizeWindowScheduleMode(w)==='daily'?'checked':''} ${disabled?'disabled':''}>每日自动触发</label>
    ${button('messager-remove-window','删除',{kind:'small danger ghost',disabled:disabled||!canRemove,extra:`data-win-index="${idx}" aria-label="删除时间段 ${idx+1}"`})}
   </div>
  </div>
  <div class="messager-window-fields">
   ${messagerWinTimeFieldHtml(idx,'开始时间（HH:MM）','start_time',w.start_time,openPicker,disabled)}
   ${messagerWinTimeFieldHtml(idx,'结束时间（HH:MM）','end_time',w.end_time,openPicker,disabled)}
   ${field(`本时段条数（1–${safeMax}）`,`<input id="messager-win-count-${idx}" type="number" min="1" max="${safeMax}" data-messager-win="count" data-win-index="${idx}" value="${esc(w.count)}" aria-label="时间段 ${idx+1} 发送条数" ${disabled?'disabled':''}>`)}
   ${field(`数量条件：不少于 X 条`,`<input id="messager-win-min-count-${idx}" type="number" min="0" max="${safeMax}" placeholder="不限" data-messager-win="min_count" data-win-index="${idx}" value="${esc(w.min_count??'')}" aria-label="时间段 ${idx+1} 最低条数条件" ${disabled?'disabled':''}>`)}
  </div>
 </div>`).join('');
}

export function messagerView(state){
 if(!state.messager||!state.messagerDraft)return empty('正在读取群聊发言配置与状态…');
 const draft=state.messagerDraft;
 const accounts=(state.cfg?.accounts?.length?state.cfg.accounts:state.status?.accounts)||[];
 const statusMap=new Map((state.status?.accounts||[]).map(a=>[a.name,a.status]));
 const activeAccCfg=accounts.find(a=>(a.name||'')===draft.account);
 const quickGroups=activeAccCfg?.groups||[];
 const liveSummary=state.status?.messager;
 const runs=extractMessagerRuns(state.messager,liveSummary);
 const activeRuns=runs.filter(isMessagerSlotActive);
 const activeAccounts=new Set((Array.isArray(liveSummary?.active_accounts)&&liveSummary.active_accounts.length?liveSummary.active_accounts:activeRuns.map(r=>r.account)).filter(Boolean));
 const cleanupBusy=Boolean(liveSummary?.cleanup_mode||runs.some(r=>r.cleanup_mode&&isMessagerSlotActive(r)));
 const draftRun=findMessagerRunForAccount(runs,draft.account,liveSummary);
 const draftActive=Boolean(cleanupBusy||(draftRun&&isMessagerSlotActive(draftRun))||(!runs.length&&liveSummary?.active&&(!liveSummary.account||liveSummary.account===draft.account)));
 const msgActive=draftActive;
 const isPaused=draftRun?.status==='paused';
 const isStopping=draftRun?.status==='stopping';
 const pauseRequested=Boolean(!isPaused&&!isStopping&&draftRun?.pause_requested);
 const scanAcc=state.status?.scanning?(state.status?.job?.scan_account||''):'';
 const busy=Boolean((state.status?.busy&&!state.status?.scanning)||(scanAcc&&scanAcc===draft.account));
 const risk=evaluateMessagerRisk(draft,state.messager,state.cfg||state.draft,state.status);
 const visibleOk=state.status?.browser?.visible_available!==false;
 const zone=state.status?.automation?.settings?.timezone||'Asia/Hong_Kong';
 const hasRuntime=runs.length>0;
 const selectedQuick=quickGroups.find(g=>String(g.chat)===String(draft.chat)&&String(g.topic_id||'')===String(draft.topic_id||''))?String(draft.chat)+'::'+String(draft.topic_id||''):'';
 const restInputsDisabled=msgActive||!risk.needRest;
 const draftDirty=isMessagerDraftDirty(draft,state.messager.tasks||[]);
 const checkinHint=risk.checkinSchedule.enabled
  ?`结束早于开始视为跨零点至次日；须避开每日签到（${risk.checkinSchedule.time}）前后 30 分钟（${risk.checkinSchedule.avoid_start}–${risk.checkinSchedule.avoid_end}）`
  :'结束时间早于开始时间视为跨零点至次日；各时间段设定条数合计须 ≤ 计划总发送条数。';

 const upcomingReservations=Array.isArray(state.messager.upcoming_reservations)?state.messager.upcoming_reservations:(Array.isArray(liveSummary?.upcoming_reservations)?liveSummary.upcoming_reservations:[]);
 const summaryMap=new Map((liveSummary?.tasks_summary||[]).map(x=>[x.id,x]));
 const nowMs=state.status?.server_time?state.status.server_time*1000:Date.now();
 const reservationsHtml=messagerReservationsBarHtml(upcomingReservations,busy,{zone,nowMs});
 const hasReservations=Boolean(reservationsHtml);
 const draftAccAttr=draft.account?`data-account="${esc(draft.account)}"`:'';

 return `<div class="page-heading"><div><h1>群聊定量发言</h1><p class="subtitle">支持多账号并行独立发言（同账号自动排队防冲突）；已保存方案置顶显示并默认载入，支持预约启动时段、特定子时段最低条数及预计完成时间。</p></div><div class="actions"><span id="messager-dirty-tag" class="tag" ${draftDirty?'':'hidden'}>修改未保存</span>${(draft.id||msgActive)?button('new-messager-draft','新建草稿',{disabled:cleanupBusy}):''}${draft.id&&!msgActive?button('messager-save-new-preset','另存为新方案',{disabled:msgActive||busy||risk.hasViolations}):''}${button('save-messager-preset','保存为常用预设',{disabled:msgActive||busy||risk.hasViolations})}${button('messager-open-reserve','预约发言任务',{iconName:'clock',disabled:msgActive||busy})}${msgActive?`${isPaused?button('resume-messager','继续发言',{primary:true,iconName:'play',disabled:busy,extra:draftAccAttr}):pauseRequested?`${button('pause-messager','正在暂停…',{disabled:true,extra:draftAccAttr})}${button('resume-messager','继续发言',{primary:true,iconName:'play',disabled:busy,extra:draftAccAttr})}`:button('pause-messager','暂停发言',{disabled:isStopping||busy,extra:draftAccAttr})}${button('stop-messager','停止发言任务',{kind:'danger',iconName:'stop',disabled:isStopping,extra:draftAccAttr})}`:button('start-messager','立即启动发送',{primary:true,iconName:'play',disabled:busy||!risk.ok||state.messagerTopicsLoading})}</div></div>
 <section id="messager-runtime-card" class="panel messager-runtime-card" ${hasRuntime?'':'hidden'}>${hasRuntime?messagerRuntimeCardHtml(runs,zone,state.status?.server_time):''}</section>
 <section id="messager-reservations-bar" class="panel messager-reservations-bar" ${hasReservations?'':'hidden'}>${reservationsHtml}</section>
 <section id="messager-presets-panel" class="panel messager-presets-panel"><div class="panel-heading"><div><div class="eyebrow">常用任务预设与预约调度</div><h2>已保存的群聊发言方案（${(state.messager.tasks||[]).length}）</h2></div><div class="actions"><span class="small-note">打开页面默认载入已保存方案；不同账号可同时并发运行</span>${(draft.id||msgActive)?button('new-messager-draft','新建空白预设',{kind:'small ghost',disabled:cleanupBusy}):''}</div></div><div id="messager-presets">${messagerPresetsHtml(state.messager.tasks||[],Boolean(state.status?.busy&&!state.status?.scanning),draft.id||'',state.messager.today_task_counts||{},liveSummary?.queued_ids||[],{zone,nowMs,summaryMap,activeAccounts})}</div></section>
 <div class="automation-grid">
  <section class="panel">
   <div class="panel-heading"><div><div class="eyebrow">目标会话与语料池</div><h2>发送账号与群聊内容</h2></div></div>
   <div class="fields">
    ${field('发送账号',`<select id="messager-account" data-messager="account" aria-label="发送账号" ${cleanupBusy?'disabled':''}>${accounts.length?accounts.map(a=>option(a.name,`${a.name}${statusMap.get(a.name)?` (${statusMap.get(a.name)})`:''}`,draft.account)).join(''):option('','请先在「账号与规则」添加账号','')}</select>`)}
    ${field('方案名称（可选）',`<div class="messager-name-row"><input id="messager-name" data-messager="name" value="${esc(draft.name||'')}" placeholder="例如：晚间水群方案" aria-label="方案名称" ${msgActive?'disabled':''}>${button('messager-auto-name','自动命名',{kind:'small ghost',disabled:msgActive})}</div>`)}
    ${quickGroups.length?field('快速填入已配置群聊',`<select id="messager-quick-group" data-messager-quick aria-label="快速填入已配置群聊" ${msgActive?'disabled':''}>${option('','手动输入或从会话列表选择',selectedQuick)}${quickGroups.map(g=>{const val=`${g.chat}::${g.topic_id||''}`;return option(val,`${g.title||g.chat}${g.topic?` / ${g.topic}`:''} (${g.chat})`,selectedQuick);}).join('')}</select>`,'一键复用已配置群组及论坛话题'):''}
    <div class="field span-full"><span>目标群聊 ID 或 @用户名</span><div class="actions"><input id="messager-chat" data-messager="chat" value="${esc(draft.chat||'')}" placeholder="例如：-1001234567890" aria-label="目标群聊 ID 或 @用户名" style="flex:1 1 160px;min-width:0" ${msgActive?'disabled':''}>${button('messager-open-chooser','从会话列表选择',{disabled:msgActive||busy||!draft.account})}${button('messager-probe-target',state.messagerProbe?.loading?'正在检查…':'只读检查此群',{kind:'small',iconName:'shield',disabled:msgActive||busy||state.messagerProbe?.loading||!draft.account||!String(draft.chat||'').trim()})}</div><div id="messager-probe-result">${messagerTargetProbeHtml(state.messagerProbe)}</div></div>
    ${field('群名称备注',`<input id="messager-title" data-messager="title" value="${esc(draft.title||'')}" placeholder="自动填入或自定义" aria-label="群名称备注" ${msgActive?'disabled':''}>`)}
    <div id="messager-topics-wrap" class="messager-topics-wrap">${messagerTopicsFieldHtml(draft,{loading:state.messagerTopicsLoading,error:state.messagerTopicsError,data:state.messagerTopics})}</div>
    <div class="field span-full">${(() => {
     const hasLocalCorpus = hasAvailableLocalCorpus(state.messager);
     const localCount = Number(state.messager?.local_corpus?.count || 0);
     const catOptions = resolveCorpusCategories(state.messager?.local_corpus);
     const activeCat = catOptions.some(c => c.id === draft.corpusCategory) ? draft.corpusCategory : 'all';
     const corpusTools = hasLocalCorpus
      ? `<select id="messager-corpus-category" data-messager="corpusCategory" aria-label="语料主题分类" ${msgActive?'disabled':''}>${catOptions.map(c=>option(c.id,c.label,activeCat)).join('')}</select>${button('messager-generate-corpus','生成语料',{kind:'small ghost',disabled:msgActive})}${button('messager-refresh-corpus','换一批',{kind:'small ghost',disabled:msgActive})}`
      : '';
     const corpusPlaceholder = hasLocalCorpus
      ? `可手动编写发言短句（每行一条）、选择分类点击「生成语料 / 换一批」，或粘贴长文点击「长文拆句」（语料库最多 ${risk.maxPool} 条、单条 ≤ ${MESSAGER_MAX_MSG_LEN} 字）`
      : `可手动编写发言短句（每行一条）、粘贴完整长文点击「长文拆句」自动分句，或点击「导入 .txt」批量载入（最多 ${risk.maxPool} 条、单条 ≤ ${MESSAGER_MAX_MSG_LEN} 字）`;
     const corpusNote = hasLocalCorpus
      ? `系统自动过滤空白行；已加载本地私有短句语料库（共 ${localCount.toLocaleString()} 条，仅存本机 data/local-corpus.json），支持按分类生成、换一批及跨轮防重。`
      : '系统自动过滤空白行，公开源码不含预置语料；如需本地分类生成功能，可将私有语料存放在本机 data/local-corpus.json。';
     return `<div class="messager-corpus-head"><span>自定义发言内容池 · 一行一条</span><div class="actions"><span class="small-note messager-corpus-stats">候选 <strong id="messager-corpus-count">${risk.messageCount}</strong> 条 · 唯一 <strong id="messager-corpus-unique">${risk.uniqueCount}</strong> 条</span>${corpusTools}${button('messager-split-coherent','长文拆句',{kind:'small ghost',disabled:msgActive})}${button('messager-clean-corpus','去重清理',{kind:'small ghost',disabled:msgActive})}${button('messager-import-txt','导入 .txt',{kind:'small ghost',disabled:msgActive})}${button('messager-clear-corpus','清空',{kind:'small ghost',disabled:msgActive})}</div></div><input id="messager-txt-file" type="file" accept=".txt,text/plain" class="file-import" ${msgActive?'disabled':''}><textarea id="messager-messages" data-messager="messagesText" rows="6" aria-label="自定义发言内容" placeholder="${esc(corpusPlaceholder)}" ${msgActive?'disabled':''}>${esc(draft.messagesText||'')}</textarea><small>${esc(corpusNote)}</small>`;
    })()}</div>
    <fieldset class="account-scope span-full"><legend>抽取顺序</legend><div class="actions"><label class="check-label"><input type="radio" name="messager-order" data-messager="order" value="random" ${draft.order!=='sequential'?'checked':''} ${msgActive?'disabled':''}>随机洗牌（相邻不重复）</label><label class="check-label"><input type="radio" name="messager-order" data-messager="order" value="sequential" ${draft.order==='sequential'?'checked':''} ${msgActive?'disabled':''}>按列表顺序循环（推荐连贯文字分开发送）</label></div></fieldset>
   </div>
  </section>
  <section class="panel">
   <div class="panel-heading"><div><div class="eyebrow">分批节奏与时段调度</div><h2>按分批间隔定量发送</h2></div></div>
   <div class="fields">
    ${field(`计划总发送条数（1–${risk.maxTotal}）`,`<input id="messager-total" type="number" min="1" max="${risk.maxTotal}" data-messager="total_count" value="${esc(draft.total_count)}" aria-label="计划总发送条数" ${msgActive?'disabled':''}>`,`支持高数量定量任务（最高 ${risk.maxTotal} 条，含下方各时间段合计）`)}
    ${field(`每批连续发送条数（1–${risk.maxBatch}）`,`<input id="messager-batch" type="number" min="1" max="${risk.maxBatch}" data-messager="batch_size" value="${esc(draft.batch_size)}" aria-label="每批连续发送条数" ${msgActive?'disabled':''}>`,'同批内保持会话连发后休息并释放浏览器')}
    ${field(`句间最短秒数（≥${MESSAGER_MIN_INTERVAL}）`,`<input id="messager-interval-min" type="number" min="${MESSAGER_MIN_INTERVAL}" max="${MESSAGER_MAX_INTERVAL}" data-messager="interval_min_seconds" value="${esc(draft.interval_min_seconds)}" aria-label="句间最短秒数" ${msgActive?'disabled':''}>`,'支持几秒到十几秒发一句')}
    ${field('句间最长秒数',`<input id="messager-interval-max" type="number" min="${MESSAGER_MIN_INTERVAL}" max="${MESSAGER_MAX_INTERVAL}" data-messager="interval_max_seconds" value="${esc(draft.interval_max_seconds)}" aria-label="句间最长秒数" ${msgActive?'disabled':''}>`,'每句在最短与最长之间随机取间隔')}
    <div class="field span-full"><span>常用句间间隔快捷设置</span><div class="actions">${INTERVAL_PRESETS.map(([lo,hi,label])=>button('messager-interval-preset',label,{kind:'small',disabled:msgActive,extra:`data-lo="${lo}" data-hi="${hi}"`})).join('')}</div></div>
    ${field(`批间休息最短秒数（≥${MESSAGER_REST_MIN_FLOOR}）`,`<input id="messager-rest-min" type="number" min="${MESSAGER_REST_MIN_FLOOR}" max="${MESSAGER_MAX_REST_SECONDS}" data-messager="rest_min_seconds" value="${esc(draft.rest_min_seconds)}" aria-label="批间休息最短秒数" ${restInputsDisabled?'disabled':''}>`,risk.needRest?`约 ${formatDuration(draft.rest_min_seconds)}`:'每批条数 ≥ 总条数时单批即可发完')}
    ${field('批间休息最长秒数',`<input id="messager-rest-max" type="number" min="${MESSAGER_REST_MIN_FLOOR}" max="${MESSAGER_MAX_REST_SECONDS}" data-messager="rest_max_seconds" value="${esc(draft.rest_max_seconds)}" aria-label="批间休息最长秒数" ${restInputsDisabled?'disabled':''}>`,risk.needRest?`约 ${formatDuration(draft.rest_max_seconds)}`:'多批次时在最短与最长之间随机休息')}
    <div class="field span-full"><span>常用批间休息快捷设置</span><div class="actions">${REST_PRESETS.map(([lo,hi,label])=>button('messager-rest-preset',label,{kind:'small',disabled:restInputsDisabled,extra:`data-lo="${lo}" data-hi="${hi}"`})).join('')}</div></div>

    <div class="span-full messager-windows-box">
     <label class="check-label"><input id="messager-windows-enabled" type="checkbox" data-messager="windows_enabled" ${draft.windows_enabled?'checked':''} ${msgActive?'disabled':''}>启用「每日 / 指定时间段定量发送」（作为整套方案其中一部分的特定发言任务，条数计入上方总条数）</label>
     <div class="messager-windows-body" data-messager-windows-body ${draft.windows_enabled?'':'hidden'}>
      <div class="messager-windows-toolbar">
       <span id="messager-windows-summary" class="small-note">${esc(messagerWindowsSummaryText(draft))}</span>
       <div class="actions">${button('messager-sync-total','总条数同步为时段合计',{kind:'small ghost',disabled:msgActive||risk.windowSum<1||risk.windowSum>risk.maxTotal})}${button('messager-add-window','+ 添加时间段',{kind:'small',disabled:msgActive||(draft.windows||[]).length>=MESSAGER_MAX_WINDOWS})}</div>
      </div>
      <div id="messager-windows-list" class="messager-windows-list">${messagerWindowsListHtml(draft,state.openPicker,msgActive,risk.maxTotal)}</div>
      <p class="small-note">${esc(checkinHint)}</p>
     </div>
    </div>

    <div class="span-full messager-delete-box">
     <label class="check-label"><input id="messager-delete-enabled" type="checkbox" data-messager="delete_after_enabled" ${draft.delete_after_enabled?'checked':''} ${msgActive?'disabled':''}>发送后定时自动删除已发文字（防留痕 · 严格核对本人消息 ID 与原文，绝不误删）</label>
     <div class="messager-delete-body" data-messager-delete-body ${draft.delete_after_enabled?'':'hidden'}>
      <div class="messager-delete-row">
       ${field(`发送后保留秒数（${MESSAGER_MIN_DELETE_AFTER}–${MESSAGER_MAX_DELETE_AFTER}）`,`<input id="messager-delete-seconds" type="number" min="${MESSAGER_MIN_DELETE_AFTER}" max="${MESSAGER_MAX_DELETE_AFTER}" data-messager="delete_after_seconds" value="${esc(draft.delete_after_seconds)}" aria-label="发送后删除保留秒数" ${msgActive?'disabled':''}>`,'仅删除本轮成功取得服务器正式 ID 且正文完全匹配的本人消息')}
       <div class="field"><span>常用保留时长快捷设置</span><div class="actions">${DELETE_AFTER_PRESETS.map(([sec,label])=>button('messager-delete-preset',label,{kind:'small',disabled:msgActive,extra:`data-sec="${sec}"`})).join('')}</div></div>
      </div>
     </div>
    </div>

    <label class="check-label span-full"><input id="messager-join-checkin" type="checkbox" data-messager="join_checkin" ${draft.join_checkin?'checked':''} ${msgActive?'disabled':''}>加入签到任务（在「签到工作台」显示，并随每日定时或手动签到自动接续发送）</label>
    <label class="check-label span-full"><input id="messager-show-browser" type="checkbox" data-messager="show_browser" ${draft.show_browser&&visibleOk?'checked':''} ${msgActive||!visibleOk?'disabled':''}>显示发送过程（打开 Telegram 浏览器窗口）</label>
   </div>
   <div id="messager-precheck">${messagerPrecheckHtml(draft,visibleOk,state.messager,state.cfg||state.draft,state.status)}</div>
  </section>
 </div>`;
}
