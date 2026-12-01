import {esc,button,field,option,empty,formatTime,icon} from './core.js';
import {timePopoverHtml,windowCheckinGapMinutes,forbiddenCheckinBand} from './automation.js';

export const MESSAGER_MIN_INTERVAL = 3;
export const MESSAGER_MAX_INTERVAL = 86400;
export const MESSAGER_DEFAULT_INTERVAL_MIN = 5;
export const MESSAGER_DEFAULT_INTERVAL_MAX = 15;
export const MESSAGER_MAX_TOTAL = 300;
export const MESSAGER_DEFAULT_BATCH = 10;
export const MESSAGER_MAX_BATCH = 300;
export const MESSAGER_MAX_MSG_LEN = 500;
export const MESSAGER_REST_MIN_FLOOR = 10;
export const MESSAGER_DEFAULT_REST_MIN = 300;
export const MESSAGER_DEFAULT_REST_MAX = 600;
export const MESSAGER_MAX_REST_SECONDS = 86400;
export const MESSAGER_CHECKIN_BUFFER_MINUTES = 30;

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

export function messagerTargetKey(account,chat){
 return `${String(account||'').trim()}::${String(chat||'').trim().replace(/^#/,'')}`;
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
  order:'random',
  mode:'interval',
  total_count:30,
  interval_min_seconds:MESSAGER_DEFAULT_INTERVAL_MIN,
  interval_max_seconds:MESSAGER_DEFAULT_INTERVAL_MAX,
  batch_size:MESSAGER_DEFAULT_BATCH,
  rest_min_seconds:MESSAGER_DEFAULT_REST_MIN,
  rest_max_seconds:MESSAGER_DEFAULT_REST_MAX,
  start_time:'20:00',
  end_time:'22:00',
  daily_enabled:false,
  show_browser:status?.browser?.visible_available!==false,
 };
 if(!preset)return base;
 const total=preset.total_count??30;
 const restMin=preset.rest_min_seconds??MESSAGER_DEFAULT_REST_MIN;
 const batchSize=preset.batch_size??(Number(preset.rest_every||0)>0?Math.min(MESSAGER_MAX_BATCH,Number(preset.rest_every)):MESSAGER_DEFAULT_BATCH);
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
  start_time:preset.start_time||'20:00',
  end_time:preset.end_time||'22:00',
  daily_enabled:Boolean(preset.daily_enabled&&preset.mode==='window'),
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

const numVal = v => (v === '' || v === null || v === undefined) ? NaN : Number(v);

function resolveCheckinSchedule(messagerPayload,cfg,status){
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
 const missing=[],violations=[],warnings=[];
 if(!String(draft?.account||'').trim())missing.push('请选择发送账号');
 const chat=String(draft?.chat||'').trim().replace(/^#/,'');
 if(!chat)missing.push('请填写目标群聊 ID 或 @用户名');
 else if(!/^-?\d+$|^@[A-Za-z0-9_]{3,}$/.test(chat))violations.push('目标会话需为有效数字 ID 或 @用户名');
 if(draft?.is_forum&&(!String(draft?.topic||'').trim()||!/^[1-9]\d*$/.test(String(draft?.topic_id||''))))missing.push('论坛群请先识别并选择具体发送话题');

 const msgs=parseMessagerMessages(draft?.messagesText);
 if(!msgs.length)missing.push('请至少填写 1 条发言内容');
 else if(msgs.length>MESSAGER_MAX_TOTAL)violations.push(`候选发言条数不能超过 ${MESSAGER_MAX_TOTAL} 条`);
 const over=msgs.findIndex(t=>t.length>MESSAGER_MAX_MSG_LEN);
 if(over>=0)violations.push(`第 ${over+1} 条发言超过 ${MESSAGER_MAX_MSG_LEN} 字上限`);
 if(msgs.length>=1&&new Set(msgs).size===1&&Number(draft?.total_count)>1&&draft?.order==='random'){
  warnings.push('建议填写多条不同文案，避免重复内容刷屏引起群管理员或系统注意');
 }

 const total=numVal(draft?.total_count);
 if(!Number.isInteger(total)||total<1||total>MESSAGER_MAX_TOTAL)violations.push(`总发送条数必须为 1–${MESSAGER_MAX_TOTAL} 之间的整数`);

 const lo=numVal(draft?.interval_min_seconds),hi=numVal(draft?.interval_max_seconds);
 const batch=numVal(draft?.batch_size??MESSAGER_DEFAULT_BATCH);
 if(!Number.isInteger(lo)||lo<MESSAGER_MIN_INTERVAL||lo>MESSAGER_MAX_INTERVAL){
  violations.push(`句间最小间隔必须为 ${MESSAGER_MIN_INTERVAL}–${MESSAGER_MAX_INTERVAL} 秒（最低 ${MESSAGER_MIN_INTERVAL} 秒）`);
 }
 if(!Number.isInteger(hi)||hi<MESSAGER_MIN_INTERVAL||hi>MESSAGER_MAX_INTERVAL){
  violations.push(`句间最大间隔必须为 ${MESSAGER_MIN_INTERVAL}–${MESSAGER_MAX_INTERVAL} 秒`);
 }else if(Number.isInteger(lo)&&hi<lo){
  violations.push('句间最大间隔不能小于最小间隔');
 }
 if(!Number.isInteger(batch)||batch<1||batch>MESSAGER_MAX_BATCH){
  violations.push(`每批发送条数必须在 1–${MESSAGER_MAX_BATCH} 之间`);
 }

 const tkey=messagerTargetKey(draft?.account,chat);
 const todaySent=Number((messagerPayload?.today_counts||{})[tkey]||0);
 const checkinSchedule=resolveCheckinSchedule(messagerPayload,cfg,status);

 let estimateText='';
 const mode=draft?.mode||'interval';
 const needRest=mode!=='window'&&Number.isInteger(total)&&Number.isInteger(batch)&&batch<total;
 if(mode==='interval'){
  const rLo=numVal(draft?.rest_min_seconds??MESSAGER_DEFAULT_REST_MIN);
  const rHi=numVal(draft?.rest_max_seconds??MESSAGER_DEFAULT_REST_MAX);
  if(needRest){
   if(!Number.isInteger(rLo)||rLo<MESSAGER_REST_MIN_FLOOR||rLo>MESSAGER_MAX_REST_SECONDS){
    violations.push(`批间休息最短时长必须在 ${MESSAGER_REST_MIN_FLOOR}–${MESSAGER_MAX_REST_SECONDS} 秒之间`);
   }
   if(!Number.isInteger(rHi)||rHi<MESSAGER_REST_MIN_FLOOR||rHi>MESSAGER_MAX_REST_SECONDS){
    violations.push(`批间休息最长时长必须在 ${MESSAGER_REST_MIN_FLOOR}–${MESSAGER_MAX_REST_SECONDS} 秒之间`);
   }else if(Number.isInteger(rLo)&&rHi<rLo){
    violations.push('批间休息最长时长不能小于最短时长');
   }
  }
  if(!violations.length&&Number.isInteger(total)&&total>=1){
   const batches=Math.ceil(total/batch);
   const intraGaps=Math.max(0,total-batches);
   const interBreaks=Math.max(0,batches-1);
   const avgMsg=hi===lo?lo+Math.min(Math.max(1.5,lo*0.2),5)/2:(lo+hi)/2;
   const avgRest=(rLo+rHi)/2;
   const estSec=intraGaps*avgMsg+interBreaks*avgRest;
   estimateText=total===1
    ?'共发送 1 条（单次发送约需 5–10 秒）'
    :`预计分 ${batches} 批发完（总耗时约 ${formatDuration(estSec)}）· 句间 ${lo===hi?`${lo} 秒起 + 随机抖动`:`${lo}–${hi} 秒随机`}${interBreaks>0?` · 每批最多 ${batch} 条，批间休息 ${formatDuration(rLo)}–${formatDuration(rHi)}`:''}`;
  }
 }else{
  const s=String(draft?.start_time||'').trim(),e=String(draft?.end_time||'').trim();
  const re=/^(?:[01]\d|2[0-3]):[0-5]\d$/;
  if(!re.test(s)||!re.test(e))violations.push('开始时间与结束时间必须为 HH:MM（00:00–23:59）');
  else if(s===e)violations.push('开始时间与结束时间不能相同');
  else{
   if(checkinSchedule.enabled){
    const gap=windowCheckinGapMinutes(s,e,checkinSchedule.time);
    if(gap!==null&&gap<MESSAGER_CHECKIN_BUFFER_MINUTES){
     violations.push(`当前已启用每日定时签到（${checkinSchedule.time}），群聊发言时间段须与签到时间至少间隔 ${MESSAGER_CHECKIN_BUFFER_MINUTES} 分钟（当前相差 ${gap} 分钟，请避开 ${checkinSchedule.avoid_start}–${checkinSchedule.avoid_end}）`);
    }
   }
   if(Number.isInteger(total)&&total>=1&&Number.isInteger(lo)&&lo>=MESSAGER_MIN_INTERVAL){
    const [sh,sm]=s.split(':').map(Number),[eh,em]=e.split(':').map(Number);
    const sSec=sh*3600+sm*60,eSec=eh*3600+em*60;
    const winSec=eSec>sSec?(eSec-sSec):(86400-(sSec-eSec));
    const maxSafe=Math.floor(winSec/lo)+1;
    if(total>1&&(total-1)*lo>winSec){
     violations.push(`时间段 ${s}–${e} 在句间 ≥${lo} 秒间隔下最多支持 ${maxSafe} 条（当前设 ${total} 条），请调短间隔或减少条数`);
    }else if(!violations.length){
     const batches=Math.ceil(total/(Number.isInteger(batch)?batch:1));
     estimateText=`${draft?.daily_enabled?'每日自动执行 · ':''}时间段 ${s}–${e}${eSec<sSec?'（跨零点）':''}（时长 ${formatDuration(winSec)}）· 共 ${total} 条分 ${batches} 批（每批最多 ${batch} 条，句间 ${lo}–${hi} 秒）`;
    }
   }
  }
 }
 if(checkinSchedule.enabled&&mode==='interval'){
  warnings.push(`已启用每日 ${checkinSchedule.time} 自动签到：若任务运行进入 ${checkinSchedule.avoid_start}–${checkinSchedule.avoid_end} 将自动暂停让路`);
 }
 const errors=[...violations,...missing];
 return {ok:errors.length===0,hasViolations:violations.length>0,errors,violations,missing,warnings,estimateText,messageCount:msgs.length,uniqueCount:new Set(msgs).size,todaySent,checkinSchedule,needRest};
}

export function messagerPrecheckHtml(draft,visibleAvailable=true,messagerPayload=null,cfg=null,status=null){
 const risk=evaluateMessagerRisk(draft,messagerPayload,cfg,status);
 const boxClass=risk.hasViolations?'is-blocked':risk.ok?'is-safe':'is-pending';
 const heading=risk.hasViolations?'校验未通过（无法启动）':risk.ok?'节奏与安全校验通过':'请先完善目标会话与发言内容';
 const countTag=risk.todaySent>0?` · 今日已发 ${risk.todaySent} 条`:'';
 const schNote=risk.checkinSchedule.enabled
  ?`<li>已开启每日 <strong>${esc(risk.checkinSchedule.time)}</strong> 自动签到：群聊时间段及执行过程须避开 <strong>${esc(risk.checkinSchedule.avoid_start)}–${esc(risk.checkinSchedule.avoid_end)}</strong>（前后 ≥ 30 分钟）</li>`
  :'<li>未启用每日自动签到；若开启定时签到，群聊发言将自动让路并保留前后 30 分钟间隔</li>';
 return `<div class="messager-precheck ${boxClass}" role="${risk.hasViolations?'alert':'status'}">
  <div class="messager-precheck-head"><strong>${heading}</strong><span>候选文案 ${risk.messageCount} 条（唯一 ${risk.uniqueCount} 条）${esc(countTag)}</span></div>
  ${risk.errors.length?`<ul class="messager-precheck-list">${risk.errors.map(err=>`<li>${esc(err)}</li>`).join('')}</ul>`:''}
  ${!risk.hasViolations&&risk.estimateText?`<p>${esc(risk.estimateText)}</p>`:''}
  ${risk.warnings.length?`<p class="small-note messager-precheck-warn">${esc(risk.warnings.join('；'))}</p>`:''}
  <ul class="messager-guardrails">
   <li>句间基础间隔下限 <strong>≥ ${MESSAGER_MIN_INTERVAL} 秒</strong>，批内复用单一浏览器并保持发完即走，批间自动释放浏览器与执行锁</li>
   <li>每批发送前后自动备份并无损恢复原会话草稿；随机洗牌袋确保相邻不重复</li>
   <li>检测到账号冻结、禁言、慢速模式、Flood 弹窗或临时消息 ID 立即熔断停止</li>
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
  return `<div class="messager-probe-box is-ok" role="status"><strong>只读检查通过</strong>：${esc(res.name||res.chat)}${res.topic?`（${esc(res.topic)}）`:''} 输入框正常，无禁言、冻结或慢速限制（${esc(res.elapsed??'')}s）</div>`;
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
  const choices=option('','请选择发送话题',draft.topic_id||'')+(!exists&&draft.topic?option('__existing',draft.topic+'（原选择，建议刷新核对）','__existing'):'')+items.map(item=>option(item.id,item.title+(items.filter(o=>o.title===item.title).length>1?' · #'+item.id:'')+(item.closed?' · 已关闭':''),exists?draft.topic_id:'')).join('');
  return `<div class="field topic-field"><span>发送到论坛话题 <span class="required-mark">必选</span></span><select id="messager-topic-select" data-messager-topic-choice aria-label="发言目标话题">${choices}</select>${refresh}<small>${esc(draft.title||chat)}${draft.topic?' → '+esc(draft.topic):'：请选择具体话题'}</small>${error?`<small role="alert" class="topic-error">${esc(error)}</small>`:''}</div>`;
 }
 return `<div class="field topic-field"><span>发送位置</span>${data&&!data.is_forum?'<span class="topic-normal" role="status">普通群组 · 无话题</span>':'<span class="topic-normal">若为论坛群，请点击右侧识别话题</span>'}${refresh}${error?`<small role="alert" class="topic-error">${esc(error)}</small>`:''}</div>`;
}

export function messagerRuntimeCardHtml(runtime,zone='Asia/Hong_Kong',serverTime=null){
 if(!runtime||(!runtime.run_id&&runtime.status==='idle'))return '';
 const meta=STATUS_META[runtime.status]||STATUS_META.idle;
 const sent=Number(runtime.sent_count||0),total=Math.max(1,Number(runtime.total_count||1));
 const pct=Math.min(100,Math.round(sent*100/total));
 const nowMs=serverTime?serverTime*1000:Date.now();
 let countdown='';
 if(['running','waiting','waiting_checkin','stopping'].includes(runtime.status)&&runtime.next_send_at){
  const targetMs=Date.parse(runtime.next_send_at);
  if(!Number.isNaN(targetMs)){
   const sec=Math.max(0,Math.ceil((targetMs-nowMs)/1000));
   countdown=`距离下次动作：约 ${formatDuration(sec)}`;
  }
 }
 const targetLabel=runtime.target_name||runtime.task?.title||runtime.task?.chat||runtime.chat||'未指定目标';
 const topicLabel=runtime.topic||runtime.task?.topic||'';
 const logs=(runtime.logs||[]).slice(-15).reverse();
 return `<div class="messager-runtime-head">
   <div><div class="eyebrow">发言执行状态</div><h2>${esc(targetLabel)}${topicLabel?` · ${esc(topicLabel)}`:''}</h2></div>
   <div class="messager-runtime-right"><span class="status-badge ${meta.cls}"><span aria-hidden="true">${meta.symbol}</span>${esc(meta.label)}</span><strong class="messager-progress-num">${sent} / ${Number(runtime.total_count||0)}</strong></div>
  </div>
  <div class="messager-progress-track" role="progressbar" aria-valuenow="${sent}" aria-valuemin="0" aria-valuemax="${Number(runtime.total_count||0)}"><span class="messager-progress-fill ${meta.cls}" style="width:${pct}%"></span></div>
  <p class="small-note messager-phase-line">${esc(runtime.phase||runtime.stop_reason||'准备就绪')}${countdown?` · <strong>${esc(countdown)}</strong>`:''}</p>
  ${runtime.risk_error&&(runtime.status==='halted_risk'||runtime.status==='failed')?`<div class="evidence-block error-block"><div class="eyebrow">${runtime.status==='halted_risk'?'风控 / 限制熔断详情':'异常终止详情'}</div><pre>${esc(runtime.risk_error)}</pre></div>`:''}
  ${logs.length?`<details class="messager-logs"><summary>最近发送记录（${logs.length} 条）</summary><div class="messager-log-list">${logs.map(item=>`<div class="messager-log-item ${item.ok?'':'is-error'}"><span class="mono">${esc(formatTime(item.time,zone)||item.time||'')}</span><span>${item.ok?`#${item.index||''} ${esc(item.text)}`:esc(item.text)}</span>${item.mid?`<span class="muted mono">mid:${esc(item.mid)}</span>`:''}</div>`).join('')}</div></details>`:''}`;
}

export function messagerPresetsHtml(tasks,active){
 if(!tasks?.length)return empty('暂无已保存的发言预设','填写上方表单后可保存为常用预设，支持一键载入或启用每日定时时段发送。');
 return `<div class="messager-preset-grid">${tasks.map(t=>{
  const isWin=t.mode==='window';
  const tagText=isWin?`${t.daily_enabled?'每日自动 · ':''}${t.start_time}–${t.end_time}`:`每批 ${Number(t.batch_size||10)} 条 · 句间 ${t.interval_min_seconds}s`;
  const batchInfo=`每批 ${Number(t.batch_size||10)} 条 · 句间 ${t.interval_min_seconds}–${t.interval_max_seconds}s`;
  const toggleBtn=isWin?button('toggle-messager-daily',t.daily_enabled?'关闭每日定时':'开启每日定时',{kind:'small',disabled:active,extra:`data-id="${esc(t.id)}"`}):'';
  return `<article class="messager-preset-card">
   <div class="messager-preset-head"><h3>${esc(t.name||t.title||t.chat)}</h3><span class="tag">${esc(tagText)}</span></div>
   <p class="small-note">${esc(t.account)} → ${esc(t.title||t.chat)}${t.topic?` (${esc(t.topic)})`:''}</p>
   <p class="small-note">目标 ${Number(t.total_count||0)} 条 · ${esc(batchInfo)} · 候选 ${(t.messages||[]).length} 句</p>
   <div class="actions">${button('load-messager-preset','载入配置',{kind:'small',disabled:active,extra:`data-id="${esc(t.id)}"`})}${toggleBtn}${button('duplicate-messager-preset','复制',{kind:'small ghost',disabled:active,extra:`data-id="${esc(t.id)}"`})}${button('delete-messager-preset','删除',{kind:'small danger',disabled:active,extra:`data-id="${esc(t.id)}"`})}</div>
  </article>`;
 }).join('')}</div>`;
}

function messagerTimeFieldHtml(id,label,fieldKey,value,pickerKey,openPicker,disabled,hint){
 const isOpen=openPicker===pickerKey;
 const ariaLabel=fieldKey==='start_time'?'发送开始时间':'发送结束时间';
 const placeholder=fieldKey==='start_time'?'20:00':'22:00';
 return `<div class="field">
  <label for="${id}">${esc(label)}</label>
  <div class="picker-wrap${isOpen?' is-open':''}" data-picker="${pickerKey}">
   <div class="picker-input-row">
    <input id="${id}" class="picker-input mono" type="text" inputmode="numeric" maxlength="5" autocomplete="off" placeholder="${placeholder}" data-messager="${fieldKey}" value="${esc(value)}" aria-label="${ariaLabel}" ${disabled?'disabled':''}>
    <button type="button" class="picker-trigger" data-action="toggle-messager-picker" data-picker-target="${pickerKey}" aria-label="选择${esc(label)}" aria-expanded="${isOpen?'true':'false'}" ${disabled?'disabled':''}>${icon('clock')}</button>
   </div>
   ${isOpen?timePopoverHtml(value):''}
  </div>
  ${hint?`<small>${esc(hint)}</small>`:''}
 </div>`;
}

export function messagerView(state){
 if(!state.messager||!state.messagerDraft)return empty('正在读取群聊发言配置与状态…');
 const draft=state.messagerDraft;
 const accounts=(state.cfg?.accounts?.length?state.cfg.accounts:state.status?.accounts)||[];
 const statusMap=new Map((state.status?.accounts||[]).map(a=>[a.name,a.status]));
 const activeAccCfg=accounts.find(a=>(a.name||'')===draft.account);
 const quickGroups=activeAccCfg?.groups||[];
 const runtime=state.messager.state;
 const liveSummary=state.status?.messager;
 const mergedRuntime=liveSummary?.run_id&&liveSummary.run_id===runtime?.run_id?{...runtime,...liveSummary,logs:runtime?.logs||[]}:(liveSummary?.active?{...runtime,...liveSummary}:runtime);
 const msgActive=Boolean(liveSummary?.active||['running','waiting','waiting_checkin','paused','stopping'].includes(mergedRuntime?.status));
 const isPaused=mergedRuntime?.status==='paused';
 const isStopping=mergedRuntime?.status==='stopping';
 const busy=Boolean(state.status?.busy);
 const risk=evaluateMessagerRisk(draft,state.messager,state.cfg||state.draft,state.status);
 const visibleOk=state.status?.browser?.visible_available!==false;
 const zone=state.status?.automation?.settings?.timezone||'Asia/Hong_Kong';
 const hasRuntime=Boolean(mergedRuntime&&(mergedRuntime.run_id||mergedRuntime.status!=='idle'));
 const selectedQuick=quickGroups.find(g=>String(g.chat)===String(draft.chat)&&String(g.topic_id||'')===String(draft.topic_id||''))?String(draft.chat)+'::'+String(draft.topic_id||''):'';
 const restInputsDisabled=msgActive||!risk.needRest;
 const checkinHint=risk.checkinSchedule.enabled?`须避开每日签到（${risk.checkinSchedule.time}）前后 30 分钟（${risk.checkinSchedule.avoid_start}–${risk.checkinSchedule.avoid_end}）`:'结束时间早于开始时间视为跨零点至次日';

 return `<div class="page-heading"><div><h1>群聊定量发言</h1><p class="subtitle">支持几秒到十几秒一句分批发送、隔段继续及每日固定时间段自动执行，每日签到前后 30 分钟自动错峰避让。</p></div><div class="actions">${draft.id&&!msgActive?button('new-messager-draft','新建草稿',{disabled:busy}):''}${button('save-messager-preset','保存为常用预设',{disabled:msgActive||busy||risk.hasViolations})}${msgActive?`${isPaused?button('resume-messager','继续发言',{primary:true,iconName:'play',disabled:busy}):button('pause-messager','暂停发言',{disabled:isStopping||busy})}${button('stop-messager','停止发言任务',{kind:'danger',iconName:'stop',disabled:isStopping})}`:button('start-messager','立即启动发送',{primary:true,iconName:'play',disabled:busy||!risk.ok||state.messagerTopicsLoading})}</div></div>
 <section id="messager-runtime-card" class="panel messager-runtime-card" ${hasRuntime?'':'hidden'}>${hasRuntime?messagerRuntimeCardHtml(mergedRuntime,zone,state.status?.server_time):''}</section>
 <div class="automation-grid">
  <section class="panel">
   <div class="panel-heading"><div><div class="eyebrow">目标会话与语料池</div><h2>发送账号与群聊内容</h2></div></div>
   <div class="fields">
    ${field('发送账号',`<select id="messager-account" data-messager="account" aria-label="发送账号" ${msgActive?'disabled':''}>${accounts.length?accounts.map(a=>option(a.name,`${a.name}${statusMap.get(a.name)?` (${statusMap.get(a.name)})`:''}`,draft.account)).join(''):option('','请先在「账号与规则」添加账号','')}</select>`)}
    ${field('预设名称（可选）',`<input id="messager-name" data-messager="name" value="${esc(draft.name||'')}" placeholder="例如：晚间水群日常" aria-label="预设名称" ${msgActive?'disabled':''}>`)}
    ${quickGroups.length?field('快速填入已配置群聊',`<select id="messager-quick-group" data-messager-quick aria-label="快速填入已配置群聊" ${msgActive?'disabled':''}>${option('','手动输入或从会话列表选择',selectedQuick)}${quickGroups.map(g=>{const val=`${g.chat}::${g.topic_id||''}`;return option(val,`${g.title||g.chat}${g.topic?` / ${g.topic}`:''} (${g.chat})`,selectedQuick);}).join('')}</select>`,'一键复用已配置群组及论坛话题'):''}
    <div class="field span-full"><span>目标群聊 ID 或 @用户名</span><div class="actions"><input id="messager-chat" data-messager="chat" value="${esc(draft.chat||'')}" placeholder="例如：-1001234567890" aria-label="目标群聊 ID 或 @用户名" style="flex:1 1 160px;min-width:0" ${msgActive?'disabled':''}>${button('messager-open-chooser','从会话列表选择',{disabled:msgActive||busy||!draft.account})}${button('messager-probe-target',state.messagerProbe?.loading?'正在检查…':'只读检查此群',{kind:'small',iconName:'shield',disabled:msgActive||busy||state.messagerProbe?.loading||!draft.account||!String(draft.chat||'').trim()})}</div><div id="messager-probe-result">${messagerTargetProbeHtml(state.messagerProbe)}</div></div>
    ${field('群名称备注',`<input id="messager-title" data-messager="title" value="${esc(draft.title||'')}" placeholder="自动填入或自定义" aria-label="群名称备注" ${msgActive?'disabled':''}>`)}
    <div id="messager-topics-wrap" class="messager-topics-wrap">${messagerTopicsFieldHtml(draft,{loading:state.messagerTopicsLoading,error:state.messagerTopicsError,data:state.messagerTopics})}</div>
    <div class="field span-full"><div class="messager-corpus-head"><span>自定义发言内容池 · 一行一条</span><div class="actions"><span class="small-note messager-corpus-stats">候选 <strong id="messager-corpus-count">${risk.messageCount}</strong> 条 · 唯一 <strong id="messager-corpus-unique">${risk.uniqueCount}</strong> 条</span>${button('messager-clean-corpus','去重清理',{kind:'small ghost',disabled:msgActive})}${button('messager-import-txt','导入 .txt',{kind:'small ghost',disabled:msgActive})}</div></div><input id="messager-txt-file" type="file" accept=".txt,text/plain" class="file-import" ${msgActive?'disabled':''}><textarea id="messager-messages" data-messager="messagesText" rows="6" aria-label="自定义发言内容" placeholder="每行填写一条消息（建议填写多条差异化日常语录，最多 300 条、单条 ≤ 500 字）" ${msgActive?'disabled':''}>${esc(draft.messagesText||'')}</textarea><small>系统自动过滤空白行；随机模式下使用洗牌袋机制，不会连续发送完全相同的内容。</small></div>
    <fieldset class="account-scope span-full"><legend>抽取顺序</legend><div class="actions"><label class="check-label"><input type="radio" name="messager-order" data-messager="order" value="random" ${draft.order!=='sequential'?'checked':''} ${msgActive?'disabled':''}>随机洗牌（相邻不重复）</label><label class="check-label"><input type="radio" name="messager-order" data-messager="order" value="sequential" ${draft.order==='sequential'?'checked':''} ${msgActive?'disabled':''}>按列表顺序循环</label></div></fieldset>
   </div>
  </section>
  <section class="panel">
   <div class="panel-heading"><div><div class="eyebrow">分批节奏与时段调度</div><h2>间隔、批次与每日时间段</h2></div></div>
   <div class="fields">
    <fieldset class="account-scope span-full"><legend>发送节奏模式</legend><div class="actions"><label class="check-label"><input type="radio" name="messager-mode" data-messager="mode" value="interval" ${draft.mode!=='window'?'checked':''} ${msgActive?'disabled':''}>按分批间隔定量发送</label><label class="check-label"><input type="radio" name="messager-mode" data-messager="mode" value="window" ${draft.mode==='window'?'checked':''} ${msgActive?'disabled':''}>每日 / 指定时间段定量发送</label></div></fieldset>
    ${field(`计划总发送条数（1–${MESSAGER_MAX_TOTAL}）`,`<input id="messager-total" type="number" min="1" max="${MESSAGER_MAX_TOTAL}" data-messager="total_count" value="${esc(draft.total_count)}" aria-label="计划总发送条数" ${msgActive?'disabled':''}>`,'单个群每日建议 300 条以内，发完自动停机')}
    ${field(`每批连续发送条数（1–${MESSAGER_MAX_BATCH}）`,`<input id="messager-batch" type="number" min="1" max="${MESSAGER_MAX_BATCH}" data-messager="batch_size" value="${esc(draft.batch_size)}" aria-label="每批连续发送条数" ${msgActive?'disabled':''}>`,'同批内保持会话连发后休息并释放浏览器')}
    ${field(`句间最短秒数（≥${MESSAGER_MIN_INTERVAL}）`,`<input id="messager-interval-min" type="number" min="${MESSAGER_MIN_INTERVAL}" max="${MESSAGER_MAX_INTERVAL}" data-messager="interval_min_seconds" value="${esc(draft.interval_min_seconds)}" aria-label="句间最短秒数" ${msgActive?'disabled':''}>`,'支持几秒到十几秒发一句')}
    ${field('句间最长秒数',`<input id="messager-interval-max" type="number" min="${MESSAGER_MIN_INTERVAL}" max="${MESSAGER_MAX_INTERVAL}" data-messager="interval_max_seconds" value="${esc(draft.interval_max_seconds)}" aria-label="句间最长秒数" ${msgActive?'disabled':''}>`,'每句在最短与最长之间随机取间隔')}
    <div class="field span-full"><span>常用句间间隔快捷设置</span><div class="actions">${INTERVAL_PRESETS.map(([lo,hi,label])=>button('messager-interval-preset',label,{kind:'small',disabled:msgActive,extra:`data-lo="${lo}" data-hi="${hi}"`})).join('')}</div></div>
    <div class="span-full fields" data-messager-mode-panel="interval" ${draft.mode==='window'?'hidden':''}>
     ${field(`批间休息最短秒数（≥${MESSAGER_REST_MIN_FLOOR}）`,`<input id="messager-rest-min" type="number" min="${MESSAGER_REST_MIN_FLOOR}" max="${MESSAGER_MAX_REST_SECONDS}" data-messager="rest_min_seconds" value="${esc(draft.rest_min_seconds)}" aria-label="批间休息最短秒数" ${restInputsDisabled?'disabled':''}>`,risk.needRest?`约 ${formatDuration(draft.rest_min_seconds)}`:'每批条数 ≥ 总条数时单批即可发完')}
     ${field('批间休息最长秒数',`<input id="messager-rest-max" type="number" min="${MESSAGER_REST_MIN_FLOOR}" max="${MESSAGER_MAX_REST_SECONDS}" data-messager="rest_max_seconds" value="${esc(draft.rest_max_seconds)}" aria-label="批间休息最长秒数" ${restInputsDisabled?'disabled':''}>`,risk.needRest?`约 ${formatDuration(draft.rest_max_seconds)}`:'多批次时在最短与最长之间随机休息')}
     <div class="field span-full"><span>常用批间休息快捷设置</span><div class="actions">${REST_PRESETS.map(([lo,hi,label])=>button('messager-rest-preset',label,{kind:'small',disabled:restInputsDisabled,extra:`data-lo="${lo}" data-hi="${hi}"`})).join('')}</div></div>
    </div>
    <div class="span-full fields" data-messager-mode-panel="window" ${draft.mode==='window'?'':'hidden'}>
     ${messagerTimeFieldHtml('messager-start-time','开始时间（HH:MM）','start_time',draft.start_time,'messager-start',state.openPicker,msgActive,'未到此时间将自动等待开始')}
     ${messagerTimeFieldHtml('messager-end-time','结束时间（HH:MM）','end_time',draft.end_time,'messager-end',state.openPicker,msgActive,checkinHint)}
     <label class="check-label span-full"><input id="messager-daily-enabled" type="checkbox" data-messager="daily_enabled" ${draft.daily_enabled?'checked':''} ${msgActive?'disabled':''}>每天在此时间段自动按批定量发送（保存为常用预设后每日自动触发一次）</label>
     <p class="small-note span-full">到达开始时间后将按所设每批条数与句间间隔在时段内错峰分散发完，并在接近结束时间前自动收尾。已启用每日签到时必须与之保持 ≥30 分钟间隔。</p>
    </div>
    <label class="check-label span-full"><input id="messager-show-browser" type="checkbox" data-messager="show_browser" ${draft.show_browser&&visibleOk?'checked':''} ${msgActive||!visibleOk?'disabled':''}>显示发送过程（打开 Telegram 浏览器窗口）</label>
   </div>
   <div id="messager-precheck">${messagerPrecheckHtml(draft,visibleOk,state.messager,state.cfg||state.draft,state.status)}</div>
  </section>
 </div>
 <section class="panel"><div class="panel-heading"><div><div class="eyebrow">常用任务预设与每日定时方案</div><h2>已保存的群聊发言方案</h2></div></div><div id="messager-presets">${messagerPresetsHtml(state.messager.tasks||[],msgActive||busy)}</div></section>`;
}
