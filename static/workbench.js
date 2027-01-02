import {esc,icon,button,field,option,empty,keyOf,badge,statusInfo,sendLabel,resultHint,methodLabel,methods,conversationLabels,conversationKind,actionMethods,isMultiStep,configuredRows,matchesSearch,isRunnableTodo} from './core.js';
import {inspector} from './views.js';
import {formatEtaClock,formatDuration,formatWeekdaysLabel,isMessagerSlotActive} from './messager.js';

function linkedReservationLabel(t){
 if(t?.reservation?.enabled){
  const r=t.reservation;
  const st=r.start_time||'';
  const stopPart=r.stop_time?`（${r.stop_time}停）`:'';
  if(r.schedule_mode==='weekly')return `${formatWeekdaysLabel(r.weekdays)||'每周'} ${st}${stopPart}`.trim();
  if(r.schedule_mode==='daily')return `每日 ${st}${stopPart}`.trim();
  return `预约 ${st}${stopPart}`.trim();
 }
 if(t?.has_reservation&&t?.next_reservation&&!t.next_reservation.active_now){
  const stopPart=t.next_reservation.stop_time?`（${t.next_reservation.stop_time}停）`:'';
  return `定时 ${t.next_reservation.start_time||''}${stopPart}`.trim();
 }
 return '';
}

export function syncLinkedMessagerDom(mainEl,linked,mSummary,mActive,queuedIds,busy,zone='Asia/Hong_Kong',nowMs=Date.now(),hasSelFn=()=>false,isLockedFn=()=>false){
 const cur=mainEl?.querySelector?.('.messager-checkin-surface');
 const tpl=document.createElement('template');
 tpl.innerHTML=linkedMessagerSection(linked,mSummary,mActive,queuedIds,busy,zone,nowMs).trim();
 const next=tpl.content.firstElementChild;
 if(!cur||!next)return false;
 const patchAttrs=(a,b,preserveLock=false)=>{
  for(const {name,value} of [...b.attributes]){
   if(preserveLock&&name==='disabled')continue;
   if(a.getAttribute(name)!==value)a.setAttribute(name,value);
  }
  for(const {name} of [...a.attributes]){
   if(name==='data-lg-pressed')continue;
   if(name==='style'&&/--lg-/.test(a.getAttribute('style')||''))continue;
   if(preserveLock&&name==='disabled')continue;
   if(!b.hasAttribute(name))a.removeAttribute(name);
  }
 };
 const patch=(a,b)=>{
  if(!a||!b)return;
  if(a.isEqualNode(b))return;
  if(a.tagName==='BUTTON'&&b.tagName==='BUTTON'){
   if(hasSelFn(a))return;
   const locked=Boolean(isLockedFn(a));
   patchAttrs(a,b,locked);
   if(!locked&&a.innerHTML!==b.innerHTML)a.innerHTML=b.innerHTML;
   return;
  }
  if(!a.querySelector('button')&&!b.querySelector('button')){
   if(!hasSelFn(a))a.replaceWith(b.cloneNode(true));
   return;
  }
  if(a.tagName===b.tagName&&a.children.length===b.children.length&&a.children.length>0){
   patchAttrs(a,b,false);
   const ac=[...a.children],bc=[...b.children];
   for(let i=0;i<ac.length;i++)patch(ac[i],bc[i]);
   return;
  }
  if(!hasSelFn(a))a.replaceWith(b.cloneNode(true));
 };
 patch(cur,next);
 return true;
}

function sameLinkedTarget(summary,preset){
 if(!summary||!preset)return false;
 if(summary.task_id)return summary.task_id===preset.id;
 return summary.account===preset.account&&summary.chat===preset.chat&&String(summary.topic??'')===String(preset.topic??'');
}

function messagerPhaseNote(summary){
 const p=String(summary?.phase||'').trim();
 if(!p)return '';
 const map={sending:'发送中',waiting:'等待间隔',cooling:'冷却等待',deleting:'待自删',paused:'已暂停',stopping:'停止中',yield:'礼让签到'};
 return ` · ${map[p]||p}`;
}

function linkedMessagerSection(linked,mSummary,mActive,queuedIds,busy,zone='Asia/Hong_Kong',nowMs=Date.now()){
 if(!linked.length){
  return `<section class="messager-checkin-surface is-empty-compact" aria-label="关联发言任务"><div class="surface-heading messager-checkin-head"><div class="surface-title"><h2>关联发言任务</h2><span class="small-note">需要配置或调整群聊发言任务，可前往「群聊发言」页面并勾选加入签到</span></div><div class="actions">${button('go-messager','去群聊发言配置',{kind:'small ghost',iconName:'send'})}</div></div></section>`;
 }
 const summaryRuns=Array.isArray(mSummary?.runs)&&mSummary.runs.length?mSummary.runs:(mSummary&&(mSummary.run_id||mSummary.status!=='idle')?[mSummary]:[]);
 const activeAccs=new Set((Array.isArray(mSummary?.active_accounts)&&mSummary.active_accounts.length?mSummary.active_accounts:summaryRuns.filter(isMessagerSlotActive).map(r=>r.account)).filter(Boolean));
 const pendingCount=linked.filter(t=>Math.max(0,Number(t.total_count||0)-Number(t.today_sent||0))>0).length;
 const idlePending=linked.some(t=>Math.max(0,Number(t.total_count||0)-Number(t.today_sent||0))>0&&!linkedReservationLabel(t)&&!activeAccs.has(t.account)&&!queuedIds.has(t.id));
 const runPendingBtn=idlePending&&!busy?button('run-checkin-messager','执行待办发言',{kind:'small',primary:true,iconName:'play'}):'';
 const rowsHtml=linked.map(t=>{
  const total=Math.max(1,Number(t.total_count||0)),sentToday=Number(t.today_sent||0),rem=Math.max(0,total-sentToday);
  const slot=summaryRuns.find(r=>sameLinkedTarget(r,t))||null;
  const isRunningThis=Boolean(slot?isMessagerSlotActive(slot):(mActive&&sameLinkedTarget(mSummary,t)));
  const accBusy=Boolean(busy||activeAccs.has(t.account)||(mActive&&!summaryRuns.length));
  const isQueuedThis=queuedIds.has(t.id);
  const paused=Boolean(isRunningThis&&(slot?.paused||slot?.status==='paused'));
  const pausing=Boolean(isRunningThis&&!paused&&slot?.pause_requested);
  const stopping=Boolean(isRunningThis&&slot?.status==='stopping');
  const remToContinue=Math.max(0,Number(slot?.remaining_count??(Number(slot?.total_count||0)-Number(slot?.sent_count||0))));
  const canContinueThis=Boolean(!isRunningThis&&!isQueuedThis&&slot?.can_continue&&remToContinue>0);
  const resWaitLabel=(!isRunningThis&&!isQueuedThis&&!canContinueThis&&rem>0)?linkedReservationLabel(t):'';
  const stCls=isRunningThis?'unconfirmed':isQueuedThis?'unconfirmed':canContinueThis?'unconfirmed':rem<=0?'success':'pending';
  const stLabel=isRunningThis?(stopping?'停止中':paused?'已暂停':pausing?'正在暂停':'正在发送'):isQueuedThis?'排队中':canContinueThis?'待续发':rem<=0?'已完成':(resWaitLabel||'待执行');
  const liveFinishClk=isRunningThis&&slot?.estimated_finish_at?formatEtaClock(slot.estimated_finish_at,nowMs,zone):'';
  const presetFinishClk=t.estimate?.finish_at?formatEtaClock(t.estimate.finish_at,nowMs,zone):'';
  const etaInfo=isRunningThis
   ?(liveFinishClk?` · 预计 ${liveFinishClk} 完成`:'')
   :(presetFinishClk?` · 预计耗时 ${formatDuration(Number(t.estimate?.total_seconds||0))}（${t.reservation?.enabled?`按预约预计 ${presetFinishClk} 完成`:`若现在启动预计 ${presetFinishClk} 完成`}）`:'');
  const phaseSuffix=isRunningThis&&!paused&&!stopping?messagerPhaseNote(slot):'';
  const progLine=isRunningThis
   ?`本轮 ${Number(slot?.sent_count||0)}/${Number(slot?.total_count||total)} · 今日累计 ${sentToday}/${total}${phaseSuffix}${etaInfo}`
   :isQueuedThis
    ?`排队等待接续 · 今日 ${sentToday}/${total}${etaInfo}`
    :canContinueThis
     ?`上次中断剩余 ${remToContinue} 条可续发 · 今日已发 ${sentToday}/${total}${etaInfo}`
     :`今日已发 ${sentToday} / ${total}${rem>0?`（余 ${rem} 条）`:'（今日已达目标）'}${etaInfo}`;
  const accAttr=`data-account="${esc(t.account||'')}"${slot?.run_id?` data-run-id="${esc(slot.run_id)}"`:''}`;
  const canPauseSlot=Boolean(isRunningThis&&!slot?.cleanup_mode&&!slot?.sending_finished);
  const pauseActionHtml=canPauseSlot
   ?(paused?button('resume-messager','继续',{kind:'small',primary:true,iconName:'play',disabled:stopping,extra:accAttr}):pausing?`${button('pause-messager','正在暂停',{kind:'small',disabled:true,extra:accAttr})}${button('resume-messager','继续',{kind:'small',primary:true,iconName:'play',disabled:stopping,extra:accAttr})}`:button('pause-messager','暂停',{kind:'small',disabled:stopping,extra:accAttr}))
   :'';
  const rowActions=isRunningThis
   ?`${pauseActionHtml}${button('stop-messager','停止',{kind:'small danger',iconName:'stop',disabled:stopping,extra:accAttr})}${button('go-messager','查看详情',{kind:'small ghost',extra:`data-id="${esc(t.id)}"`})}`
   :`${canContinueThis?button('continue-messager',`继续剩余 ${remToContinue} 条`,{kind:'small',primary:true,iconName:'play',disabled:accBusy,extra:accAttr}):''}${button('run-messager-preset',rem>0?'立即发言':'再次发言',{kind:'small',disabled:accBusy,iconName:'play',extra:`data-id="${esc(t.id)}"`})}${button('go-messager','编辑方案',{kind:'small ghost',extra:`data-id="${esc(t.id)}"`})}`;
  return `<div class="messager-linked-row" data-linked-preset-id="${esc(t.id)}">
   <div class="messager-linked-main">
    <div class="messager-linked-title"><strong>${esc(t.name||t.title||t.chat)}</strong><span class="status-badge ${stCls}">${esc(stLabel)}</span></div>
    <div class="task-meta messager-linked-meta">${esc(t.account)} → ${esc(t.title||t.chat)}${t.topic?` (${esc(t.topic)})`:''} · ${esc(progLine)}</div>
   </div>
   <div class="actions">${rowActions}</div>
  </div>`;
 }).join('');
 return `<section class="messager-checkin-surface" aria-label="关联发言任务"><div class="surface-heading messager-checkin-head"><div class="surface-title"><h2>关联发言任务</h2><span class="count-pill">${pendingCount}<span> / ${linked.length}</span></span></div><div class="actions">${runPendingBtn}${button('go-messager','去群聊发言配置',{kind:'small ghost',iconName:'send'})}</div></div><div class="messager-linked-list">${rowsHtml}</div></section>`;
}

export function workbench(state){
 if(!state.status&&state.statusError){
  return `<div class="overview-page"><section class="panel"><div class="empty-state"><h3>无法连接工作台服务</h3><p>${esc(state.statusError)}</p><div class="empty-actions">${button('retry-connect','重新连接',{primary:true,iconName:'refresh'})}</div></div></section></div>`;
 }
 const rows=configuredRows(state.status,state.cfg);
 const validAccNames=new Set((state.status?.accounts||[]).map(a=>a.name).filter(Boolean));
 if(state.accountFilter&&validAccNames.size&&!validAccNames.has(state.accountFilter))state.accountFilter='';
 const accountRows=rows.filter(row=>!state.accountFilter||row.account===state.accountFilter);
 const activeRows=accountRows.filter(row=>row.enabled!==false&&row.account_enabled!==false);
 const activeTotal=activeRows.length;
 const counts={success:0,pending:0,unconfirmed:0,failed:0,disabled:0};
 accountRows.forEach(row=>{
  if(row.enabled===false||row.account_enabled===false){counts.disabled+=1;return;}
  const code=statusInfo(row).code;
  counts[code]=(counts[code]||0)+1;
 });
 const todoCount=accountRows.filter(row=>isRunnableTodo(row,rows)).length;
 const recheckCount=activeRows.filter(row=>row.confirm!=='success'&&row.can_recheck).length;
 const hasAccounts=Boolean(state.status?.accounts?.length);
 const busy=state.status?.busy,automation=state.status?.automation,scheduled=automation?.settings?.enabled;
 const mSummary=state.status?.messager||{};
 const mTasks=Array.isArray(mSummary.tasks_summary)?mSummary.tasks_summary:[];
 const linkedMessager=mTasks.filter(t=>t.join_checkin&&(!state.accountFilter||t.account===state.accountFilter));
 const queuedIds=new Set(Array.isArray(mSummary.queued_ids)?mSummary.queued_ids:[]);
 const mActive=Boolean(mSummary.active);
 const mRuns=Array.isArray(mSummary.runs)&&mSummary.runs.length?mSummary.runs:(mSummary&&(mSummary.run_id||mSummary.status!=='idle')?[mSummary]:[]);
 const activeAccs=new Set((Array.isArray(mSummary.active_accounts)&&mSummary.active_accounts.length?mSummary.active_accounts:mRuns.filter(isMessagerSlotActive).map(r=>r.account)).filter(Boolean));
 const idleLinkedPending=linkedMessager.filter(t=>Math.max(0,Number(t.total_count||0)-Number(t.today_sent||0))>0&&!linkedReservationLabel(t)&&!activeAccs.has(t.account)&&!queuedIds.has(t.id)).length;
 const zone=automation?.settings?.timezone||'Asia/Hong_Kong';
 const nowMs=state.status?.server_time?state.status.server_time*1000+Math.max(0,Date.now()-(state.statusReceivedAt||Date.now())):Date.now();
 const linkedSection=linkedMessagerSection(linkedMessager,mSummary,mActive,queuedIds,busy,zone,nowMs);
 const primaryLabel=(state.accountFilter?'签到此账号':'签到全部待办')+(todoCount?` <span class="btn-count" aria-hidden="true">${todoCount}</span>`:'');
 const primary=busy?button('cancel','取消任务',{iconName:'stop'}):button(state.accountFilter?'run-account-filter':'run',primaryLabel,{primary:todoCount>0,iconName:'play',disabled:!todoCount,extra:!todoCount?`title="${state.accountFilter?'此账号今日已无待执行会话':'今日全部会话已处理完毕'}"`:''});
 const linkedTopBtn=todoCount===0&&idleLinkedPending>0&&!busy?button('run-checkin-messager',`执行待办发言 <span class="btn-count" aria-hidden="true">${idleLinkedPending}</span>`,{primary:true,iconName:'play'}):'';
 const recheckAll=recheckCount?button('recheck-all',(state.accountFilter?'补查此账号待核对':'补查全部待核对')+` <span class="btn-count" aria-hidden="true">${recheckCount}</span>`,{iconName:'search',disabled:busy}):'';
 let html=`<div class="overview-page"><div class="page-heading"><div><div class="page-kicker">每日任务 · DAILY CHECK-IN</div><h1>今天的签到</h1><p class="subtitle">${esc(state.status?.today||'')}<span class="heading-divider"></span>${state.accountFilter?esc(state.accountFilter):(state.status?.accounts?.length||0)+' 个账号'} · ${accountRows.length} 个会话${counts.disabled?`（${counts.disabled} 已停用）`:''}</p></div><div class="actions">${recheckAll}${button('probe',state.accountFilter?'体检此账号':'只读体检',{iconName:'shield',disabled:busy||(!accountRows.length&&!hasAccounts)})}${linkedTopBtn}${primary}</div></div>`;
 const metrics=[['success',activeRows.some(row=>row.source==='legacy')?'已完成（含旧版记录）':'已完成',counts.success,`/ ${activeTotal}`,'check','含共用系统完成'],['pending','待执行',counts.pending,'','play','尚未执行'],['unconfirmed','待核对',counts.unconfirmed,'','search','优先补查，无需重发'],['failed','失败',counts.failed,'','stop','检查原因与发送状态']];
 html+=`<section class="overview-summary" aria-label="今日执行概览"><div class="summary" aria-label="今日状态筛选">${metrics.map(([key,label,value,suffix,glyph,hint])=>`<button type="button" id="metric-${key}" class="metric-card metric-${key}${value>0?' is-nonzero':''}" data-filter="${key}" aria-label="筛选${label}会话" aria-pressed="${state.filter===key}"><span class="summary-label"><span class="metric-icon">${icon(glyph)}</span>${label}</span><span class="summary-number">${value}${suffix?` <small>${suffix}</small>`:''}</span><span class="metric-hint">${hint}</span></button>`).join('')}</div><div class="overview-runtime"><div class="completion-status"><span class="completion-track" role="img" aria-label="确认完成 ${counts.success} / ${activeTotal}">${[['success','ok'],['unconfirmed','warn'],['failed','bad']].map(([key,cls])=>`<span class="${cls}" style="width:${activeTotal?Math.min(100,100*counts[key]/activeTotal):0}%"></span>`).join('')}</span><span>确认率 <strong>${activeTotal?Math.min(100,Math.round(100*counts.success/activeTotal)):0}%</strong></span></div><div class="runtime-services">${button('go-automation',scheduled?'每天 '+esc(automation.settings.time):'设置每日计划',{kind:'small ghost',iconName:'history'})}<span class="runtime-notification ${state.status?.notification?.ok===false?'has-error':''}">${icon('shield')}${state.status?.notification?.ok===false?'最近推送未完成':state.status?.notification?.ok===true?'最近推送已受理':'微信通知'}</span></div></div></section>`;
 if(!rows.length)return html+`<div class="workspace"><div class="task-column">${linkedSection}<section class="task-surface">`+empty('还没有签到会话','在「账号与规则」中添加账号、网页扫码登录并配置会话；也可一键导入本地导出的云端迁移数据包。')+'<div class="empty-actions">'+button('go-accounts','添加账号',{primary:true,iconName:'plus'})+(!hasAccounts?button('import-cloud-bundle',state.importingCloud?'正在导入…':'导入云端迁移包（免扫码）',{iconName:'download',disabled:Boolean(state.importingCloud)}):'')+'</div></section></div></div></div>';
 const matches=(row,skip='')=>(!state.accountFilter||row.account===state.accountFilter)&&matchesSearch(row,state.query)
  &&(state.filter==='all'||(state.filter==='attention'?(['failed','unconfirmed'].includes(row.confirm)||row.draft_warning):(row.enabled!==false&&row.account_enabled!==false&&statusInfo(row).code===state.filter)))
  &&(skip==='kind'||!state.kindFilter||conversationKind(row)===state.kindFilter)
  &&(skip==='method'||!state.methodFilter||actionMethods(row).includes(state.methodFilter))
  &&(skip==='structure'||!state.structureFilter||(state.structureFilter==='multi'?isMultiStep(row):!isMultiStep(row)))
  &&(skip==='system'||!state.systemFilter||(state.systemFilter==='shared'?!!row.share_group:state.systemFilter==='independent'?!row.share_group:row.share_group===state.systemFilter.slice(6)));
 const count=(dimension,test)=>rows.filter(row=>matches(row,dimension)&&test(row)).length;
 const kindOptions=Object.entries(conversationLabels).map(([key,label])=>option(key,`${label}（${count('kind',row=>conversationKind(row)===key)}）`,state.kindFilter)).join('');
 const methodOptions=Object.entries(methods).map(([key,label])=>option(key,`${label}（${count('method',row=>actionMethods(row).includes(key))}）`,state.methodFilter)).join('');
 const systemNames=[...new Set(accountRows.map(row=>row.share_group).filter(Boolean))].sort((a,b)=>a.localeCompare(b,'zh-CN'));
 if(state.systemFilter&&state.systemFilter.startsWith('named:')&&!systemNames.includes(state.systemFilter.slice(6)))state.systemFilter='';
 const active=[['kindFilter',conversationLabels[state.kindFilter]],['methodFilter',methods[state.methodFilter]],['structureFilter',state.structureFilter==='multi'?'多步动作':state.structureFilter?'单步动作':''],['systemFilter',state.systemFilter==='shared'?'已加入系统':state.systemFilter==='independent'?'独立会话':state.systemFilter.slice(6)]].filter(([key])=>state[key]);
 const classification=field('会话类型',`<select id="catalog-kind" data-classification="kindFilter" aria-label="按会话类型筛选">${option('','全部类型',state.kindFilter)}${kindOptions}</select>`)
  +field('签到方式',`<select id="catalog-method" data-classification="methodFilter" aria-label="按签到方式筛选">${option('','全部方式',state.methodFilter)}${methodOptions}</select>`)
  +field('动作结构',`<select id="catalog-structure" data-classification="structureFilter" aria-label="按动作结构筛选">${option('','不限步骤',state.structureFilter)}${option('single',`单步（${count('structure',row=>!isMultiStep(row))}）`,state.structureFilter)}${option('multi',`多步（${count('structure',row=>isMultiStep(row))}）`,state.structureFilter)}</select>`)
  +field('共用系统',`<select id="catalog-system" data-classification="systemFilter" aria-label="按共用系统筛选">${option('','全部会话',state.systemFilter)}${option('independent',`独立会话（${count('system',row=>!row.share_group)}）`,state.systemFilter)}${option('shared',`已加入系统（${count('system',row=>!!row.share_group)}）`,state.systemFilter)}${systemNames.map(name=>option('named:'+name,`${name}（${count('system',row=>row.share_group===name)}）`,state.systemFilter)).join('')}</select>`)
  +button('reset-classification','清除分类',{kind:'small ghost',disabled:!active.length});
 const filtered=rows.filter(row=>matches(row));
 if(state.focus){const rank=row=>row.draft_warning||row.confirm==='failed'?0:row.confirm==='unconfirmed'?1:row.confirm==='success'?3:2;filtered.sort((a,b)=>rank(a)-rank(b));}
 const selected=filtered.find(row=>keyOf(row)===state.selected)||filtered.find(row=>row.confirm==='failed')||filtered[0];
 state.selected=selected?keyOf(selected):null;
 const checkedSet=state.checkedOverview instanceof Set?state.checkedOverview:new Set();
 const selectableRowKeys=new Set(rows.filter(r=>r.enabled!==false&&r.account_enabled!==false).map(r=>keyOf(r)));
 for(const k of [...checkedSet]){if(!selectableRowKeys.has(k))checkedSet.delete(k);}
 const filteredSelectable=filtered.filter(r=>r.enabled!==false&&r.account_enabled!==false);
 const checkedRows=filteredSelectable.filter(r=>checkedSet.has(keyOf(r)));
 const checkedAccCount=new Set(checkedRows.map(r=>r.account)).size;
 const checkedRecheckRows=checkedRows.filter(r=>r.confirm!=='success'&&r.can_recheck);
 const filteredUnfinished=filteredSelectable.filter(r=>r.confirm!=='success');
 const allFilteredChecked=filteredSelectable.length>0&&filteredSelectable.every(r=>checkedSet.has(keyOf(r)));
 const quickSelectBtn=filteredUnfinished.length?button('select-unfinished-chats',`勾选未完成（${filteredUnfinished.length}）`,{kind:'small ghost',extra:'id="select-unfinished-chats"'}):'';
 const mobileSelectAllHtml=filteredSelectable.length?`<label class="overview-mobile-select"><input type="checkbox" data-control="select-all-overview-mobile" aria-label="移动端全选当前筛选会话" ${allFilteredChecked?'checked':''}><span>全选 (${filteredSelectable.length})</span></label>`:'';
 const bulkBarHtml=`<div id="overview-bulk-bar" class="bulk-bar overview-bulk-bar" ${checkedRows.length?'':'hidden'}><span class="overview-bulk-summary">已选 <strong>${checkedRows.length}</strong> 个群聊${checkedAccCount>1?`（跨 ${checkedAccCount} 个账号）`:checkedAccCount===1?`（${esc(checkedRows[0].account)}）`:''}</span><div class="actions">${button('run-selected-chats',`批量补签选中（${checkedRows.length}）`,{kind:'small',primary:true,iconName:'play',disabled:busy})}${checkedRecheckRows.length?button('recheck-selected-chats',`批量补查反馈（${checkedRecheckRows.length}）`,{kind:'small',iconName:'search',disabled:busy}):''}${button('clear-selected-chats','清空选择',{kind:'small ghost'})}</div></div>`;
 html+=`<section class="scope-bar" aria-label="会话范围"><label class="account-scope-label"><span>${icon('users')}当前账号</span><select id="account-filter" data-control="account-filter" aria-label="筛选账号">${option('','全部账号',state.accountFilter)}${(state.status?.accounts||[]).map(a=>option(a.name,`${a.name} · ${a.done}/${a.total}`,state.accountFilter)).join('')}</select></label><div class="scope-tools"><label class="search-input">${icon('search')}<input id="overview-search" data-control="search" aria-label="搜索会话或账号" placeholder="搜索会话、话题或系统" value="${esc(state.query)}"></label>${button('toggle-catalog',`分类筛选${active.length?' · '+active.length:''}`,{iconName:'settings',extra:`id="toggle-catalog" aria-expanded="${state.catalogOpen}" aria-controls="catalog-panel"`})}</div></section><div id="catalog-panel" ${state.catalogOpen?'':'hidden'}><div class="classification-bar" aria-label="会话分类筛选">${classification}</div><p class="classification-note">多个分类可组合；多步会话可按其中任一签到方式筛选。</p></div>${active.length?`<div class="active-filters" aria-label="已选分类">${active.map(([key,label])=>button('clear-filter',esc(label)+' <span aria-hidden="true">×</span>',{kind:'filter-chip',extra:`data-field="${key}" aria-label="移除分类：${esc(label)}"`})).join('')}</div>`:''}<div class="workspace"><div class="task-column">${linkedSection}<section class="task-surface" aria-label="签到会话"><div class="surface-heading"><div class="surface-title"><h2>会话任务</h2><span class="count-pill">${filtered.length}<span> / ${accountRows.length}</span></span></div><div class="actions">${mobileSelectAllHtml}${quickSelectBtn}${button('toggle-focus','异常优先',{kind:'small ghost',extra:`id="toggle-focus" aria-pressed="${state.focus}"`})}</div></div><div class="filters" aria-label="筛选会话">${[['all','全部会话'],['attention','需要处理'],['pending','待执行'],['unconfirmed','待核对'],['failed','失败'],['success','已完成']].map(([key,label])=>`<button type="button" id="status-${key}" data-filter="${key}" aria-pressed="${state.filter===key}">${label}</button>`).join('')}</div>${bulkBarHtml}${state.focus?`<div class="focus-notice">${icon('shield')}<span>需要处理的会话优先显示，点击名称查看详情。</span></div>`:''}<div class="table-scroll"><table class="task-table"><thead><tr><th><label class="overview-select-all"><input type="checkbox" data-control="select-all-overview" aria-label="全选当前筛选会话" ${allFilteredChecked?'checked':''} ${filteredSelectable.length?'':'disabled'}><span>会话 / 方式</span></label></th><th class="account-column">账号</th><th>今日结果</th><th class="operation-column">操作</th></tr></thead><tbody>${filtered.map(row=>taskRow(row,state,busy,checkedSet)).join('')||'<tr><td colspan="4">'+empty('没有匹配的会话','调整关键词或清除筛选后查看其他会话。')+'<div class="empty-actions">'+button('reset-filters','清除筛选',{kind:'small'})+'</div></td></tr>'}</tbody></table></div></section><p class="small-note">支持勾选多个群聊跨账号批量补签或批量补查；已发未确认请优先补查，勿盲目重发。</p></div>${selected?inspector(selected,busy):''}</div></div>`;
 return html;
}

function taskRow(row,state,busy,checkedSet){
 const rKey=keyOf(row);
 const isRowDisabled=row.enabled===false||row.account_enabled===false;
 const isChecked=Boolean(!isRowDisabled&&checkedSet?.has(rKey));
 const glyph={group:'users',forum:'layout',private:'terminal',unknown:'search'}[conversationKind(row)];
 return `<tr data-row-key="${esc(rKey)}" class="${rKey===state.selected?'selected':''}${isChecked?' is-checked':''}${isRowDisabled?' is-disabled-row':''}"><td class="conversation-cell"><div class="row-identity"><input type="checkbox" class="overview-row-check" data-overview-check="${esc(rKey)}" aria-label="选择会话：${esc(row.account)} / ${esc(row.name)}" ${isChecked?'checked':''} ${isRowDisabled?'disabled title="已停用会话不参与批量补签"':''}><span class="account-avatar kind-${conversationKind(row)}" aria-hidden="true">${icon(glyph)}</span><div><button type="button" class="row-title" data-action="inspect" data-key="${esc(rKey)}">${esc(row.name)}</button><div class="task-meta"><span class="mobile-row-account">${esc(row.account)} · </span>${esc(methodLabel(row))}${row.topic?' · '+esc(row.topic):''}</div><div class="task-meta row-reference"><span class="kind-label">${esc(conversationLabels[conversationKind(row)])}</span> · ${esc(row.chat)}${row.share_group?' · <span class="tag">'+esc(row.share_group)+'</span>':''}</div></div></div></td><td class="account-column"><span class="row-account">${esc(row.account)}</span></td><td class="result-cell">${badge(row)}<span class="row-stage" hidden aria-live="polite"></span>${resultHint(row)?`<div class="task-meta result-hint">${esc(resultHint(row))}</div>`:''}${row.time?`<div class="task-meta row-time">${esc(row.time)}</div>`:''}</td><td class="operation-cell"><div class="row-run">${row.confirm!=='success'&&row.can_recheck?button('recheck','补查反馈',{kind:'small',iconName:'search',disabled:busy,extra:`data-key="${esc(rKey)}" aria-label="仅补查反馈：${esc(row.account)} / ${esc(row.name)}"`}):''}${button('run-chat',sendLabel(row),{kind:'small',disabled:busy,extra:`data-key="${esc(rKey)}" aria-label="${sendLabel(row)}：${esc(row.account)} / ${esc(row.name)}"`})}</div></td></tr>`;
}
