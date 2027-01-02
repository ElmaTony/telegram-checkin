import {esc,icon,button,field,option,empty,keyOf,badge,statusInfo,sendLabel,sendUncertain,methodLabel,methods,sourceLabels,stageLabels,range,lines,actionsOf,conversationLabels,conversationKind,proxyCheckResultHtml} from './core.js';

const heading=(title,subtitle,actions='')=>`<div class="page-heading"><div><h1>${title}</h1><p class="subtitle">${subtitle}</p></div><div class="actions">${actions}</div></div>`;
const input=(value,attrs='')=>`<input value="${esc(value)}" ${attrs}>`;
const area=(value,attrs='')=>`<textarea rows="3" ${attrs}>${esc(lines(value))}</textarea>`;

export function inspector(row,busy){
 const isAllBtnOnly=Boolean((row.methods?.length?row.methods.every(m=>m==='button_only'):row.method==='button_only')||(row.actions?.length&&row.actions.every(a=>a.button_only||a.method==='button_only')));
 const sent=isAllBtnOnly?(row.clicked?'已点击按钮':row.sent===false?'未点击':row.confirm?'点击状态待核对':row.system_blocked?'同系统待核对 · 暂缓发送':'尚未执行'):row.sent===true?(sendUncertain(row)?'可能已发出，需核对':'已发出'):row.sent===false?'0 次 · 未发送':row.confirm?(row.source==='legacy'?'旧记录 · 发送状态未留存':'发送状态待核对'):row.system_blocked?'同系统待核对 · 暂缓发送':'尚未发送';
 const error=row.error||(row.confirm==='failed'?'旧版记录未保存准确错误原因。请先在 Telegram 核对，避免重复发送。':'');
 const hint=row.feedback_hint?`<div class="evidence-block draft-warning feedback-hint" role="note"><div class="eyebrow">${row.feedback_hint.code==='rule_mismatch'?'判定词需要核对':row.feedback_hint.code==='buttons_pending'?'按钮尚未完成':'发送证据待核对'}</div><p>${esc(row.feedback_hint.message)}</p>${row.feedback_hint.code==='rule_mismatch'?button('edit-selected','检查判定词',{kind:'small',disabled:busy,extra:`data-key="${esc(keyOf(row))}"`}):''}</div>`:'';
 const canRecheckBtn=row.confirm!=='success'&&(row.confirm==='unconfirmed'||Boolean(row.can_recheck));
 const preferRecheck=Boolean(canRecheckBtn&&row.can_recheck);
 const preferSend=!row.confirm;
 const confirmLabels={success:'已确认',unconfirmed:'待确认',failed:'失败'};
 return `<aside class="inspector" data-inspected-key="${esc(keyOf(row))}" aria-label="会话详情">${button('back-to-task','返回会话列表',{kind:'small mobile-back'})}<div class="eyebrow">会话详情 / ${esc(row.account)}</div><h2>${esc(row.name)}</h2>${badge(row)}${hint}<dl class="detail-fields"><dt>会话类型</dt><dd>${esc(conversationLabels[conversationKind(row)])}</dd><dt>签到方式</dt><dd>${esc(methodLabel(row))}</dd><dt>${isAllBtnOnly?'本次执行':'本次发送'}</dt><dd>${sent}</dd><dt>反馈来源</dt><dd>${esc(sourceLabels[row.source]||'旧记录 · 归属未留存')}</dd>${row.shared_from?`<dt>实际签到会话</dt><dd>${esc(row.shared_from.name)}</dd>`:''}${row.expected_peer?`<dt>配置目标</dt><dd>${esc(row.expected_peer)}</dd>`:''}${row.actual_peer?`<dt>当前会话</dt><dd>${esc(row.actual_peer)}</dd>`:''}${row.stage?`<dt>执行阶段</dt><dd>${esc(stageLabels[row.stage]||row.stage)}</dd>`:''}${row.chat!=null&&row.chat!==''?`<dt>会话 ID</dt><dd class="detail-id-row"><span class="mono">${esc(String(row.chat))}</span>${button('copy-text','复制',{kind:'small ghost copy-inline-btn',iconName:'copy',extra:`data-copy="${esc(String(row.chat))}" aria-label="复制会话 ID"`})}</dd>`:''}</dl>${row.draft_warning?`<div class="evidence-block draft-warning"><div class="eyebrow">原草稿恢复需处理</div><pre>${esc(row.draft_warning)}</pre></div>`:''}${error?`<div class="evidence-block error-block"><div class="eyebrow">执行错误</div><pre>${esc(error)}</pre></div>`:''}<div class="evidence-block"><div class="eyebrow">${row.confirm==='success'?'判定反馈':'反馈记录'}</div><pre>${esc(row.replies?.length?row.replies.join('\n\n'):row.confirm==='failed'?'错误详情优先展示在上方。':row.detail||'尚无反馈。')}</pre></div><div class="candidate-feedback">${row.confirm==='unconfirmed'&&row.candidate_replies?.length?`<div class="evidence-block draft-warning"><div class="eyebrow">候选签到反馈 · 归属待核对</div><pre>${esc(row.candidate_replies.map(item=>item.t).join('\n\n'))}</pre><p class="small-note">已捕获这些话术，但机器人未关联本次消息，暂不自动确认。</p></div>`:''}</div><div class="actions">${canRecheckBtn?button('recheck','仅补查反馈',{primary:preferRecheck,iconName:'search',disabled:busy||!row.can_recheck,extra:`data-key="${esc(keyOf(row))}"`}):''}${button('probe-chat','只检查此群',{iconName:'shield',disabled:busy,extra:`data-key="${esc(keyOf(row))}"`})}${button('edit-selected','编辑规则',{iconName:'settings',extra:`data-key="${esc(keyOf(row))}"`})}${button('run-chat',sendLabel(row),{primary:preferSend,disabled:busy,extra:`data-key="${esc(keyOf(row))}"`})}</div>${row.confirm==='unconfirmed'&&!row.can_recheck?'<p class="footnote">本次未留存发送消息 ID，无法安全补查；请先在 Telegram 核对。</p>':''}<details><summary>动作与消息证据</summary>${(row.actions||[]).map((action,index)=>{const isBtnOnly=Boolean(action.button_only||action.method==='button_only');const execText=isBtnOnly?(action.clicked?'已点击按钮':action.sent===false?'未点击':'待核对'):(action.sent===true?'已发出':action.sent===false?'未发出':'待核对');const rawMids=(action.sent_mids||[]).map(String);const formalMids=rawMids.filter(m=>!m.includes('.'));const displayMids=formalMids.length?formalMids:rawMids;const midLabel=isBtnOnly?`按钮消息 ID：${esc(action.button_mid||'未记录')}`:`消息 ID：${esc(displayMids.join(', ')||'未记录')}${action.button_mid?` · 按钮消息 ID：${esc(action.button_mid)}`:''}`;return `<div class="action-evidence">动作 ${index+1} · ${esc(confirmLabels[action.confirm]||'待确认')}<p class="muted">${isBtnOnly?'执行':'发送'}：${execText}${!isBtnOnly?`；按钮：${action.clicked?'已点击':'未点击'}`:''}</p>${action.error?`<pre>${esc(action.error)}</pre>`:''}${action.warning?`<pre>${esc(action.warning)}</pre>`:''}<pre>${midLabel}</pre></div>`;}).join('')||'<p class="small-note">此条结果没有动作证据。</p>'}${(row.evidence||[]).map(e=>`<div class="action-evidence"><div class="eyebrow">消息 ${esc(e.mid)} · ${esc(sourceLabels[e.source]||'非关联消息')} · 回复 ${esc(e.rm||'无')}</div><pre>${esc(e.t)}</pre></div>`).join('')}</details><p class="footnote section-gap">补查只读取反馈；重签会再次发送消息。</p></aside>`;
}

export function accountsView(state){
 if(!state.draft){
  if(state.configError)return `<section class="panel"><div class="empty-state"><h3>读取账号与规则配置失败</h3><p>${esc(state.configError)}</p><div class="empty-actions">${button('retry-connect','重新加载',{primary:true,iconName:'refresh'})}</div></div></section>`;
  return empty('正在读取配置…');
 }
 const cfg=state.draft,accounts=cfg.accounts||[],account=accounts[state.accountIndex];
 let html=heading('账号与签到规则','配置作为草稿编辑，保存后生效。话题、文件夹与多步动作完整保留。',button('import-config','导入',{kind:'small'})+button('export-config','导出',{kind:'small',iconName:'download'})+button('discard-config','重新载入')+button('add-account','添加账号',{iconName:'plus'})+button('save-config','保存配置',{primary:true,disabled:state.status?.busy}));
 const cards=accounts.map((a,index)=>{
  const live=state.status?.accounts?.find(x=>x.name===state.origins.get(a));
  const selected=index===state.accountIndex,loggedIn=live?.status==='上次已登录',accDisabled=a.enabled===false;
  const statusDesc=live?.status||'尚未保存或登录';
  const extraMeta=(accDisabled?' · 已停用':'')+(!loggedIn&&live?.staged_session?' · 离线会话待注入':'');
  const orderBtns=accounts.length>1?button('move-account-up','',{kind:'small icon-only',iconName:'up',disabled:index===0,extra:`data-index="${index}" aria-label="上移账号：${esc(a.name)}" title="上移"`})+button('move-account-down','',{kind:'small icon-only',iconName:'down',disabled:index===accounts.length-1,extra:`data-index="${index}" aria-label="下移账号：${esc(a.name)}" title="下移"`}):'';
  return `<article class="account-card ${selected?'active':''}${accDisabled?' is-disabled':''}">
   <h3>${esc(a.name)}${accDisabled?' <span class="tag tag-muted">已停用</span>':''}</h3><p>${esc(statusDesc)} · ${a.groups?.length||0} 个会话${esc(extraMeta)}</p>
   <div class="actions">
    ${orderBtns}
    ${button('run-account','账号签到',{kind:'small',iconName:'play',disabled:state.status?.busy||state.dirty||!live||accDisabled,extra:`data-account="${esc(state.origins.get(a)||'')}" aria-label="账号签到：${esc(a.name)}"`})}
    ${button('manage-account',selected?'当前管理':'管理会话',{kind:'small',extra:`id="manage-account-${index}" data-index="${index}" aria-label="管理会话：${esc(a.name)}" aria-pressed="${selected}"`})}
    ${button('login',loggedIn?'重新扫码':'扫码登录',{kind:loggedIn?'small ghost':'small',disabled:state.status?.busy,extra:`data-index="${index}"`})}
   </div>
  </article>`;
 });
 html+=`<div class="account-list">${cards.join('')||'<div class="empty-state"><h3>添加第一个账号</h3><p>只需起一个名称，支持远程网页扫码登录；或直接导入从本机导出的云端迁移数据包。</p><div class="empty-actions">'+button('add-account','添加账号',{primary:true,iconName:'plus'})+button('import-cloud-bundle',state.importingCloud?'正在导入…':'导入云端迁移包',{iconName:'download',disabled:Boolean(state.importingCloud)})+'</div></div>'}</div>`;
 if(account){
  const groups=account.groups||[],systems=[...new Set(groups.map(g=>g.share_group).filter(Boolean))];
  const liveSelected=state.status?.accounts?.find(x=>x.name===state.origins.get(account));
  const otherAccounts=accounts.filter((_,i)=>i!==state.accountIndex);
  const groupQ=(state.groupQuery||'').trim().toLocaleLowerCase();
  const indexedGroups=groups.map((g,index)=>({g,index})).filter(({g})=>!groupQ||[g.title,g.chat,g.topic,g.share_group].filter(Boolean).join(' ').toLocaleLowerCase().includes(groupQ));
  const showReorder=!groupQ&&groups.length>1;
  html+=`<section class="panel"><div class="panel-heading"><div class="account-meta-controls">${field('账号名称',input(account.name,`data-account-name="${state.accountIndex}" aria-label="账号名称"`))}${field('账号独立代理',input(account.web_proxy||'',`data-account-proxy="${state.accountIndex}" aria-label="账号独立代理" placeholder="留空继承全局代理；直连填 direct"`))}<label class="check-label"><input type="checkbox" data-account-enabled="${state.accountIndex}" ${account.enabled!==false?'checked':''}>启用此账号参与批量与定时签到</label></div><div class="actions">${button('clear-session','清除登录会话',{kind:'small',iconName:'logout',disabled:state.status?.busy||state.dirty||liveSelected?.status!=='上次已登录',extra:`data-index="${state.accountIndex}" title="仅退出本地浏览器会话，保留账号与全部群规则"${liveSelected?.status==='上次已登录'?'':' hidden'}`})}${button('delete-account','删除账号与会话',{kind:'danger small',disabled:state.status?.busy,extra:`data-index="${state.accountIndex}"`})}${button('batch-add-groups','批量导入群',{iconName:'users',disabled:state.status?.busy})}${button('add-group','添加群',{iconName:'plus'})}</div></div>${systems.length?`<div class="system-strip">${systems.map(system=>{const primaryChat=groups.find(x=>x.share_group===system&&x.primary)?.chat||'';return `<div class="system-item"><span class="tag">${esc(system)}</span> · ${groups.filter(g=>g.share_group===system).length} 个成员<select data-system-primary="${esc(system)}" aria-label="${esc(system)} 主签到群">${option('','主群：按配置顺序',primaryChat)}${groups.filter(g=>g.share_group===system).map(g=>option(g.chat,g.title||g.chat,primaryChat)).join('')}</select></div>`;}).join('')}</div>`:''}${groups.length?`<div class="table-toolbar"><label class="search-input">${icon('search')}<input id="group-search" data-control="group-search" aria-label="搜索当前账号的会话规则" placeholder="搜索此账号下的会话、ID、话题或系统" value="${esc(state.groupQuery||'')}"></label>${groupQ?`<span class="muted">匹配 ${indexedGroups.length} / ${groups.length}</span>`:''}</div>`:''}<div class="bulk-bar" ${state.checkedGroups.size?'':'hidden'}><span>已选 ${state.checkedGroups.size} 个会话</span><input id="bulk-system" aria-label="签到系统名称" placeholder="输入系统名称">${button('assign-system','加入系统',{kind:'small'})}${button('clear-system','移出系统',{kind:'small'})}${button('enable-groups','批量启用',{kind:'small'})}${button('disable-groups','批量停用',{kind:'small'})}${otherAccounts.length?`<select id="bulk-copy-target" aria-label="复制到目标账号">${otherAccounts.map(acc=>option(acc.name,`复制到：${acc.name}`,otherAccounts[0].name)).join('')}</select>${button('copy-groups-to-account','复制到账号',{kind:'small',iconName:'copy'})}`:''}${button('delete-groups','删除选中',{kind:'danger small'})}</div><div class="table-scroll"><table class="config-table"><thead><tr><th><input type="checkbox" data-control="select-all-groups" aria-label="选择全部群" ${indexedGroups.length&&indexedGroups.every(({index})=>state.checkedGroups.has(index))?'checked':''} ${indexedGroups.length?'':'disabled'}></th><th>目标会话</th><th>签到方式</th><th>规则 / 系统</th><th>操作</th></tr></thead><tbody>${indexedGroups.map(({g,index})=>`<tr class="${g.enabled===false?'is-disabled-row':''}"><td><input type="checkbox" data-group-check="${index}" aria-label="选择 ${esc(g.title||g.chat)}" ${state.checkedGroups.has(index)?'checked':''}></td><td>${esc(g.title||g.chat)}${g.enabled===false?' <span class="tag tag-muted">已停用</span>':''}<div class="task-meta">${esc(g.chat)}${g.topic?` · ${esc(g.topic)}`:''}</div></td><td>${esc(actionsOf(g).map(a=>methods[a.method]).join(' → '))}</td><td><span class="muted">${(g.success_keywords?.length||0)+(g.fail_keywords?.length||0)?'专属判定词':'全局判定词'}${g.reply_wait_seconds!==undefined&&g.reply_wait_seconds!==''&&g.reply_wait_seconds!==null?` · 等待 ${esc(g.reply_wait_seconds)}s`:''}</span>${g.share_group?`<div class="task-meta"><span class="tag">${esc(g.share_group)}</span>${g.primary?' · 主群':''}</div>`:''}</td><td><div class="actions">${showReorder?button('move-group-up','',{kind:'small icon-only',iconName:'up',disabled:index===0,extra:`data-index="${index}" aria-label="上移：${esc(g.title||g.chat)}" title="上移"`})+button('move-group-down','',{kind:'small icon-only',iconName:'down',disabled:index===groups.length-1,extra:`data-index="${index}" aria-label="下移：${esc(g.title||g.chat)}" title="下移"`}):''}${button('toggle-group-enabled',g.enabled===false?'启用':'停用',{kind:'small ghost',extra:`data-index="${index}"`})}${button('copy-group','',{kind:'small icon-only',iconName:'copy',extra:`data-index="${index}" aria-label="复制规则：${esc(g.title||g.chat)}" title="复制规则到当前或其他账号"`})}${button('run-chat','单群签到',{kind:'small',disabled:state.status?.busy||state.dirty,extra:`data-key="${esc(JSON.stringify([state.origins.get(account),String(g.chat)]))}" aria-label="单群签到：${esc(account.name)} / ${esc(g.title||g.chat)}"`})}${button('edit-group','编辑',{kind:'small',extra:`data-index="${index}"`})}${button('delete-group','删除',{kind:'small danger',extra:`data-index="${index}"`})}</div></td></tr>`).join('')||'<tr><td colspan="5">'+empty(groupQ?'没有匹配的会话规则':'这个账号还没有配置会话',groupQ?'清空搜索词可查看此账号下全部规则。':'添加群或批量导入群后可从 Telegram 会话列表选择。')+'</td></tr>'}</tbody></table></div></section>`;
 }
 const gDelay=range(cfg.group_delay_seconds),aDelay=range(cfg.account_delay_seconds,[0,0]);
 const effectiveLowRes=(cfg.low_resource_mode!==undefined?cfg.low_resource_mode:state.effectiveLowResourceMode)!==false;
 html+=`<details class="panel global-settings" ${state.globalOpen?'open':''}><summary>全局设置</summary><div class="fields"><div class="field"><span>群间隔 · 最小 / 最大（秒）</span><div class="actions">${input(gDelay[0],'type="number" min="0" max="3600" data-delay="group:0" aria-label="群间隔最小值"')}${input(gDelay[1],'type="number" min="0" max="3600" data-delay="group:1" aria-label="群间隔最大值"')}</div><small>同一账号发送的最小间隔；导航和等待反馈会抵扣此时间</small></div><div class="field"><span>账号间隔 · 最小 / 最大（秒）</span><div class="actions">${input(aDelay[0],'type="number" min="0" max="3600" data-delay="account:0" aria-label="账号间隔最小值"')}${input(aDelay[1],'type="number" min="0" max="3600" data-delay="account:1" aria-label="账号间隔最大值"')}</div></div>${field('反馈窗口上限（秒）',input(cfg.reply_wait_seconds===undefined?6:(cfg.reply_wait_seconds??''),'type="number" min="0" max="3600" data-global="reply_wait_seconds"'))}${field('网页版代理',input(cfg.web_proxy||'','data-global="web_proxy" placeholder="留空自动探测；云服务器直连可填 direct"'))}${field('代理探测主机',input(cfg.web_proxy_host||'','data-global="web_proxy_host" placeholder="可选，容器/WSL 可填 host.docker.internal"'))}${field('浏览器内核',`<select data-global="web_browser_channel" aria-label="浏览器内核">${option('','内置 Chromium（默认）',cfg.web_browser_channel||'')}${option('chrome','系统 Google Chrome',cfg.web_browser_channel||'')}${option('msedge','系统 Microsoft Edge',cfg.web_browser_channel||'')}</select>`,'默认使用 Playwright Chromium；也可复用本机已安装的 Chrome 或 Edge')}${field('默认反馈采集范围',`<select data-global="reply_mode" aria-label="默认反馈采集范围">${option('reply_only','仅关联本轮消息的回复（默认）',cfg.reply_mode||'reply_only')}${option('after','收集群内新消息供诊断（仍仅关联回复可确认）',cfg.reply_mode||'reply_only')}</select>`)}${field('全局成功词 · 一行一条',area(cfg.success_keywords||[],'data-global="success_keywords" placeholder="留空使用内置默认词（如：签到成功、已经签到、已打卡）"'),'留空使用内置默认词表；填写后将覆盖全局默认词')}${field('全局失败词 · 一行一条',area(cfg.fail_keywords||[],'data-global="fail_keywords" placeholder="留空使用内置默认词（如：签到失败、禁言、无法）"'),'留空使用内置默认词表；填写后将覆盖全局默认词')}<div class="global-checks-group span-full"><label class="check-label"><input type="checkbox" data-global="reply_second_pass" ${cfg.reply_second_pass?'checked':''}>本轮结束后补查未确认项（不重发）</label><label class="check-label"><input type="checkbox" data-global="web_headless" ${cfg.web_headless?'checked':''}>命令行默认后台运行（手动任务在执行预览中选择）</label><label class="check-label"><input type="checkbox" data-global="low_resource_mode" ${effectiveLowRes?'checked':''}>轻量省资源浏览器模式（推荐低配 Windows / Linux 云主机）</label><label class="check-label"><input type="checkbox" data-global="skip_proxy_preflight" ${cfg.skip_proxy_preflight?'checked':''}>跳过执行前网络代理预检（直接由浏览器尝试连接）</label></div></div><div class="proxy-check-bar">${button('test-proxy',state.testingProxyDraft?'正在检测…':'测试代理连通性',{kind:'small',iconName:'shield',disabled:Boolean(state.status?.busy||state.testingProxyDraft)})}${button('open-remote-mobile','手机遥控与远程监听设置',{kind:'small ghost',iconName:'globe'})}<span class="small-note">支持未保存草稿直测；若本机仅需浏览器内置根证书直连或走代理，可勾选上方「跳过执行前网络代理预检」</span></div><div id="proxy-check-result">${proxyCheckResultHtml(state.draftProxyCheckResult)}</div><p class="small-note">群聊只用明确关联本轮发送的反馈确认结果；私聊可使用本次发送后的对方反馈。</p></details><div class="save-bar ${state.dirty?'is-dirty':''}"><span class="save-state">${state.dirty?'草稿有未保存修改，保存后才会对签到任务生效':'所有配置已保存'}</span><div class="actions">${state.dirty?button('discard-config','放弃草稿'):''}${button('save-config','保存所有配置',{primary:true,disabled:state.status?.busy})}</div></div><input type="file" id="config-file" class="file-import" accept=".json,.yaml,.yml,application/json,text/yaml">`;
 return html;
}

export function imagePreviewStripHtml(rawImage,actionIndex){
 const items=(Array.isArray(rawImage)?rawImage:String(rawImage??'').split(/\r?\n/)).map(s=>s.trim()).filter(Boolean);
 if(!items.length)return '';
 return `<div class="image-preview-strip">${items.map((item,imgIdx)=>{
  const norm=item.replace(/\\/g,'/');
  const canPreview=/^images\/.+\.(png|jpe?g|gif|webp|bmp)$/i.test(norm);
  const thumb=canPreview
   ?`<img class="image-preview-thumb" data-auth-src="/api/images/preview?path=${encodeURIComponent(norm)}" alt="${esc(norm)}"><span class="image-preview-fallback" hidden>无法预览</span>`
   :'<span class="image-preview-fallback">外部路径</span>';
  return `<div class="image-preview-item">${thumb}<span class="image-preview-name" title="${esc(item)}">${esc(norm.split('/').pop()||item)}</span>${button('remove-action-image','×',{kind:'small ghost',extra:`data-index="${actionIndex}" data-image-index="${imgIdx}" aria-label="移除图片 ${esc(item)}"`})}</div>`;
 }).join('')}</div>`;
}

export function groupEditor(editor,state){
 const g=editor.group,actions=editor.actions;
 g.reply_mode??=state.draft.reply_mode||'reply_only';
 const hasShare=!!String(g.share_group||'').trim();
 const hasReplyWait=g.reply_wait_seconds!==undefined&&g.reply_wait_seconds!==null&&g.reply_wait_seconds!=='';
 const hasAdvanced=Boolean(g.share_group||g.primary||g.folder||hasReplyWait||(g.reply_mode&&g.reply_mode!==(state.draft.reply_mode||'reply_only'))||g.success_keywords?.length||g.fail_keywords?.length);
 const advancedOpen=Boolean(editor.advancedOpen||hasAdvanced);
 return `<form id="group-form"><div class="dialog-heading"><h2>${editor.index<0?'添加会话':'编辑签到规则'}</h2>${button('close-modal','关闭',{kind:'small ghost dialog-close',iconName:'close'})}</div><div id="editor-error" class="dialog-error" hidden role="alert"></div><div class="fields"><div class="field span-full"><span>目标会话 ID 或 @用户名</span><div class="actions">${input(g.chat||'','data-editor="chat" aria-label="目标会话 ID 或 @用户名" required style="flex:1"')}${button('open-chooser','从会话列表选择')}</div></div>${field('显示名称',input(g.title||'','data-editor="title"'))}${topicEditor(editor)}<label class="check-label span-full"><input type="checkbox" data-editor="enabled" ${g.enabled!==false?'checked':''}>启用此会话参与批量与定时签到</label></div><h3 class="section-gap">按顺序执行动作</h3>${actions.map((action,index)=>`<section class="action-editor"><div class="action-editor-head"><span class="muted">动作 ${index+1}</span><select data-action-method="${index}" aria-label="动作 ${index+1} 签到方式">${Object.entries(methods).map(([key,label])=>option(key,label,action.method)).join('')}</select>${actions.length>1?`<div class="actions">${button('move-action-up','上移',{kind:'small',disabled:index===0,extra:`data-index="${index}"`})}${button('move-action-down','下移',{kind:'small',disabled:index===actions.length-1,extra:`data-index="${index}"`})}${button('remove-action','移除',{kind:'small danger',extra:`data-index="${index}"`})}</div>`:''}</div><div class="fields">${!['image_only','button_only'].includes(action.method)?field('文字 / 口令 · 多行表示随机选一条',area(action.message??'签到',`data-action-field="message" data-index="${index}"`)):''}${action.method==='command_button'?field('按钮文字 · 一行一级',area(action.click_button,`data-action-field="click_button" data-index="${index}"`)):''}${action.method==='button_only'?field('按钮完整文字',input(action.click_button||'',`data-action-field="click_button" data-index="${index}" placeholder="点我签到"`))+field('消息链接或 ID',input(action.button_message||'',`data-action-field="button_message" data-index="${index}"`),'私聊可留空，自动选最新的匹配按钮；群聊须指定消息。'):''}${['image_text','image_only'].includes(action.method)?`<div class="field span-full"><span>图片路径（一行一张，多张随机发送）</span><textarea rows="2" data-action-field="image" data-index="${index}" placeholder="images/checkin.jpg">${esc(lines(action.image||''))}</textarea><div class="image-upload-toolbar">${button('upload-action-image','上传图片',{kind:'small',iconName:'plus',extra:`data-index="${index}"`})}<input type="file" class="file-import" data-action-image-file="${index}" accept=".png,.jpg,.jpeg,.gif,.webp,.bmp"><small>支持直接上传至 images 目录，或手填路径</small></div><div class="image-preview-host" data-action-image-preview="${index}">${imagePreviewStripHtml(action.image,index)}</div></div>`:''}</div></section>`).join('')}<div class="actions section-gap">${button('add-action','添加动作',{iconName:'plus'})}</div><details class="advanced-editor section-gap" ${advancedOpen?'open':''}><summary>高级规则与专属判定词${hasAdvanced?' <span class="tag">已自定义</span>':''}</summary><div class="fields"><div class="field"><span>所属共用系统</span>${input(g.share_group||'','data-editor="share_group" placeholder="可选，同系统签中一个即完成"')}<label class="check-label"><input type="checkbox" data-editor="primary" ${g.primary&&hasShare?'checked':''} ${hasShare?'':'disabled'}>作为共用系统的主签到群</label></div>${field('Telegram 文件夹',input(g.folder||'','data-editor="folder" placeholder="可选，用于快速定位"'))}${field('反馈采集范围',`<select data-editor="reply_mode">${option('reply_only','仅关联本轮消息的回复',g.reply_mode||state.draft.reply_mode||'reply_only')}${option('after','收集群内新消息，关联回复才算确认',g.reply_mode)}</select>`)}${field('本群反馈等待上限（秒）',input(g.reply_wait_seconds??'','type="number" min="0" max="3600" data-editor="reply_wait_seconds" placeholder="留空继承全局"'))}<div class="span-full fields">${field('本群成功词 · 一行一条',area(g.success_keywords||[],'data-editor="success_keywords"'),'支持 X / {n} 数字通配，留空继承全局')}${field('本群失败词 · 一行一条',area(g.fail_keywords||[],'data-editor="fail_keywords"'),'整条保存，句子里的逗号不会拆开')}</div><div class="actions span-full">${button('test-rule','测试判定词')}${button('inherit-keywords','从其他账号继承同会话规则')}</div></div></details><div class="dialog-actions">${button('close-modal','取消')}<button class="primary" type="submit">保存到草稿</button></div></form>`;
}

export function topicEditor(editor){
 const g=editor.group,topics=editor.topics;
 if(/^#?[1-9]\d*$/.test(String(g.chat||'').trim()))return '<div class="field topic-field"><span>发送位置</span><span class="topic-normal" role="status">机器人或私聊 · 无话题</span><small>签到动作在当前会话执行。</small></div>';
 const refresh=button('load-topics',editor.topicsLoading?'正在识别…':'识别 / 刷新话题',{kind:'small',disabled:editor.topicsLoading||!g.chat,extra:'id="load-topics"'});
 if(editor.topicsLoading)return `<div class="field topic-field"><span>发送位置</span><div class="topic-loading" role="status">正在识别会话并读取话题…</div>${refresh}</div>`;
 if(g.is_forum||topics?.is_forum){
  const items=topics?.topics||[];
  const exists=items.some(item=>item.id===g.topic_id&&item.title===g.topic);
  const placeholderSel=(!exists&&g.topic)?'__none__':(g.topic_id||'');
  const choices=option('','请选择发送话题',placeholderSel)+(!exists&&g.topic?option('__existing',g.topic+'（原配置，待刷新核对）','__existing'):'')+items.map(item=>option(item.id,item.title+(items.filter(other=>other.title===item.title).length>1?' · #'+item.id:'')+(item.closed?' · 已关闭':''),exists?g.topic_id:'')).join('');
  return `<div class="field topic-field"><span>发送到论坛话题 <span class="required-mark">必选</span></span><select id="editor-topic" data-topic-choice aria-label="签到发送话题">${choices}</select>${refresh}${topics?.is_forum?`<small role="status">已读取 ${items.length} 个话题</small>`:''}<small>${esc(g.title||g.chat)}${g.topic?' → '+esc(g.topic):'：请先选择具体话题'}</small>${editor.topicsError?`<small role="alert" class="topic-error">${esc(editor.topicsError)}</small>`:''}</div>`;
 }
 return `<div class="field topic-field"><span>发送位置</span>${topics&&!topics.is_forum?'<span class="topic-normal" role="status">已识别为普通会话 · 无话题</span>':input(g.topic||'','data-editor="topic" aria-label="论坛话题" placeholder="可选，可先识别话题"')}${refresh}${editor.topicsError?`<small role="alert" class="topic-error">${esc(editor.topicsError)}</small>`:'<small>论坛群需选择话题；普通群和私聊直接发送。</small>'}</div>`;
}

export function historyView(state){
 const data=state.history,f=state.historyFilter;
 const states=[['成功','success'],['未确认','unconfirmed'],['失败','failed']];
 const accountNames=[...new Set([...(state.status?.accounts||[]).map(a=>a.name),...(data?.accounts||[])])].filter(Boolean).sort((a,b)=>a.localeCompare(b,'zh-CN'));
 const days=new Map();
 for(const row of data?.rows||[]){
  const day=/^\d{4}-\d{2}-\d{2}/.exec(row.time)?.[0]||'日期未记录';
  if(!days.has(day))days.set(day,[]);
  days.get(day).push(row);
 }
 const lastPage=data?Math.max(1,Math.ceil(data.total/data.limit)):1;
 const entries=[...days].map(([day,rows])=>`<section class="history-day">
  <h3>${esc(day)} <span>${lastPage>1?`本页展示 ${rows.length} 条`:`共 ${rows.length} 条`}</span></h3>
  ${rows.map(row=>{
   const detail=String(row.detail||'');
   const result=states.find(([label])=>label===row.status)?.[1];
   const cells=`<time class="history-time" datetime="${esc(String(row.time).replace(' ','T'))}">${esc(day==='日期未记录'?row.time:row.time.slice(11)||'—')}</time>
    <span class="history-account" title="${esc(row.account)}">${esc(row.account)}</span>
    <span class="history-group" title="${esc(row.group)}">${esc(row.group)}</span>
    <span class="history-status">${result?badge({confirm:result}):esc(row.status||'未记录')}</span>
    <span class="history-preview">${esc(detail.trim().replace(/\s+/g,' ')||'无反馈详情')}</span>`;
   return detail?`<details class="history-entry"><summary class="history-grid">${cells}<span class="history-expand" title="展开反馈">${icon('arrow')}</span></summary><pre class="history-detail">${esc(detail)}</pre></details>`:`<div class="history-entry history-grid">${cells}<span aria-hidden="true"></span></div>`;
  }).join('')}
 </section>`).join('');
 const totals=data?`<div class="history-totals" aria-label="筛选结果统计"><span>记录 <strong>${data.total}</strong></span>${data.counts?states.map(([label,result])=>`<span>${badge({confirm:result})}<strong>${data.counts[label]||0}</strong></span>`).join(''):''}</div>`:'';
 return heading('执行记录','',button('export-history','导出筛选结果',{iconName:'download',disabled:!data?.total}))+
 `<section class="history-filters-panel"><form id="history-filters" class="filter-form">
  ${field('关键词',input(f.q,'name="q" placeholder="群名、账号或反馈"'))}
  ${field('账号',`<select name="account">${option('','全部账号',f.account)}${accountNames.map(name=>option(name,name,f.account)).join('')}</select>`)}
  ${field('状态',`<select name="status">${option('','全部状态',f.status)}${states.map(([label])=>option(label,label,f.status)).join('')}</select>`)}
  ${field('开始日期',input(f.from,'type="date" name="from"'))}${field('结束日期',input(f.to,'type="date" name="to"'))}
  <div class="actions"><button class="primary" type="submit">筛选</button>${Object.values(f).some(Boolean)?button('history-reset','清空筛选'):''}</div>
 </form><div class="history-quick-dates"><span class="muted">快捷范围：</span>${button('history-range','今天',{kind:'small ghost',extra:'data-days="1"'})}${button('history-range','近 7 天',{kind:'small ghost',extra:'data-days="7"'})}${button('history-range','近 30 天',{kind:'small ghost',extra:'data-days="30"'})}</div>${totals}</section>
 <section class="task-surface history-surface" aria-label="执行记录列表">
  ${entries?`<div class="history-grid history-column-head" aria-hidden="true"><span>时间</span><span>账号</span><span>会话</span><span>结果</span><span>反馈摘要</span><span></span></div>${entries}`:state.historyError?`<div class="empty-state"><h3>读取执行记录失败</h3><p>${esc(state.historyError)}</p><div class="empty-actions">${button('reload-history','重新加载',{primary:true,iconName:'refresh'})}</div></div>`:empty(data?'没有匹配的执行记录':'正在读取记录…',data?'可清空筛选或调整日期范围。':'')}
 </section>
 ${data?.total?`<div class="pagination history-pagination"><span>第 ${state.historyPage} / ${lastPage} 页</span><div class="actions">${button('history-prev','上一页',{disabled:state.historyPage<=1})}${button('history-next','下一页',{disabled:state.historyPage>=lastPage})}</div></div>`:''}`;
}

export function statsView(state){
 const data=state.stats;
 const head=heading('签到统计','按执行记录统计，包含手动重签次数。');
 if(!data){
  if(state.statsError)return head+`<section class="panel"><div class="empty-state"><h3>读取统计数据失败</h3><p>${esc(state.statsError)}</p><div class="empty-actions">${button('reload-stats','重新加载',{primary:true,iconName:'refresh'})}</div></div></section>`;
  return head+empty('正在读取统计数据…');
 }
 const t=data.total||{},sum=(t['成功']||0)+(t['未确认']||0)+(t['失败']||0);
 const perDay=[...(data.per_day||[])].sort((a,b)=>b.date.localeCompare(a.date));
 const perAcc=data.per_acc||[];
 const rows=(items,kind)=>{
  const maxN=Math.max(1,...items.map(item=>(item['成功']||0)+(item['未确认']||0)+(item['失败']||0)));
  return items.map(item=>{
   const ok=item['成功']||0,unc=item['未确认']||0,bad=item['失败']||0,n=ok+unc+bad;
   const targetAttr=kind==='date'?`data-date="${esc(item.date)}"`:`data-account="${esc(item.account)}"`;
   return `<button type="button" class="stats-row" data-action="stats-drill" ${targetAttr} title="点击查看明细记录"><span>${esc(item.date||item.account)}</span><div class="stats-track" role="img" aria-label="成功 ${ok}，未确认 ${unc}，失败 ${bad}（共 ${n} 次）">${[[ok,'success'],[unc,'unconfirmed'],[bad,'failed']].map(([val,cls])=>`<span class="${cls}" style="width:${100*val/maxN}%"></span>`).join('')}</div><span class="stats-numbers">${ok} / ${unc} / ${bad}</span></button>`;
  }).join('');
 };
 return head+`<div class="toolbar stats-toolbar"><label class="stats-range-label"><span>时间范围</span><select data-control="stats-days">${[7,30,90].map(n=>option(n,`近 ${n} 天`,state.statsDays)).join('')}</select></label><span class="muted">共 ${sum} 次记录 · 成功 ${sum?Math.round(100*(t['成功']||0)/sum):0}%</span></div><section class="panel"><div class="stats-legend"><span class="legend-item"><i class="legend-dot ok" aria-hidden="true"></i>成功 <strong>${t['成功']||0}</strong></span><span class="legend-item"><i class="legend-dot warn" aria-hidden="true"></i>未确认 <strong>${t['未确认']||0}</strong></span><span class="legend-item"><i class="legend-dot bad" aria-hidden="true"></i>失败 <strong>${t['失败']||0}</strong></span><span class="muted stats-tip">按最大单日/账号总次数比例展示 · 点击行钻取明细</span></div>${perDay.length?`<div class="stats-head"><span>日期</span><span>执行量与结果分布</span><span class="stats-numbers">成功 / 未确认 / 失败</span></div>${rows(perDay,'date')}`:empty('所选时间范围内没有记录')}${perAcc.length?`<h3 class="section-gap">按账号</h3><div class="stats-head"><span>账号</span><span>执行量与结果分布</span><span class="stats-numbers">成功 / 未确认 / 失败</span></div>${rows(perAcc,'account')}`:''}</section>`;
}

export function logsBodyHtml(state){
 const hasFilter=Boolean(state.logLevel||state.logQuery);
 const raw=state.logs;
 if(raw===null){
  if(state.logsError)return `<div class="panel"><div class="empty-state"><h3>读取运行日志失败</h3><p>${esc(state.logsError)}</p><div class="empty-actions">${button('refresh-logs','重新加载',{primary:true,iconName:'refresh'})}</div></div></div>`;
  return empty('正在读取日志…');
 }
 if(!raw.trim())return `<div class="panel">${empty(hasFilter?'没有匹配的日志记录':'暂无运行日志',hasFilter?'请尝试放宽日志级别或清空搜索关键词。':'执行签到或启动后台任务后日志会显示在这里。')}</div>`;
 let lastCls='';
 const rawLines=raw.replace(/\r?\n$/,'').split(/\r?\n/);
 const linesHtml=rawLines.map(line=>{
  if(/^\d{4}-\d{2}-\d{2}\s/.test(line))lastCls=/\[(ERROR|CRITICAL)\]/.test(line)?' is-error':/\[WARNING\]/.test(line)?' is-warn':'';
  return `<span class="log-line${lastCls}">${esc(line)}</span>`;
 }).join('');
 return `<pre class="log-output">${linesHtml}</pre>`;
}

export function logsView(state){
 const hasFilter=Boolean(state.logLevel||state.logQuery);
 return heading('运行日志','保留最近 500 条匹配日志，完整文件可下载。',button('download-logs','下载完整日志',{iconName:'download'})+button('refresh-logs','刷新',{iconName:'refresh'}))+`<form id="log-filters" class="filter-form">${field('级别',`<select id="log-level-select" name="level" data-control="log-level">${option('','全部级别',state.logLevel)}${['INFO','WARNING','ERROR','CRITICAL'].map(s=>option(s,s,state.logLevel)).join('')}</select>`)}${field('关键词',input(state.logQuery,'id="log-search" name="q" placeholder="按账号、会话或错误搜索"'))}<div class="actions"><button type="submit">筛选</button>${hasFilter?button('log-reset','清空筛选'):''}<label class="check-label log-follow-toggle"><input type="checkbox" data-control="log-follow" ${state.logAutoFollow?'checked':''}>自动跟随最新</label></div></form><div id="logs-body">${logsBodyHtml(state)}</div>`;
}
