"""Exercise production UI with anonymous, intercepted APIs. Never sends to Telegram."""
import asyncio
import os
import copy
import json
import sys
from urllib.parse import urlparse
from pathlib import Path
from playwright.async_api import async_playwright

ROOT=Path(__file__).resolve().parents[1]
BASE_URL=os.environ.get('CHECKIN_TEST_URL','http://127.0.0.1:8577')
OUT=ROOT/'audit'/'ui-check'
OUT.mkdir(parents=True,exist_ok=True)
sys.stdout.reconfigure(encoding='utf-8')
CFG={'group_delay_seconds':1,'account_delay_seconds':2,'reply_wait_seconds':6,'accounts':[
 {'name':'主账号','groups':[
  {'chat':'-101','title':'开发者社区','topic':'每日签到','folder':'签到','primary':True,'share_group':'社区积分','method':'text','message':'签到','reply_mode':'after','success_keywords':['签到成功，获得积分']},
  {'chat':'-102','title':'摄影交流','method':'command_button','message':['/checkin','/daily'],'click_button':['确认签到','领取奖励'],'reply_mode':'reply_only'},
  {'chat':'-103','title':'读书小组','actions':[{'method':'text','message':'签到'},{'method':'image_text','message':'打卡','image':'images/checkin.jpg'}]}]},
 {'name':'备用账号','groups':[{'chat':'-201','title':'开源讨论','method':'text','message':'签到'}]},
 {'name':'工作账号','groups':[{'chat':'-301','title':'英语角','method':'text','message':'签到'},{'chat':'-302','title':'设计灵感','method':'text','message':'签到'}]}]}


async def main():
 cfg=copy.deepcopy(CFG);posts=[];errors=[];topic_calls=[];history_calls=[];history_multi_page=False;history_fail_once=False;force_401=False;status_fail_once=False;revision='initial';busy=False
 status={'today':'2026-10-30','busy':False,'accounts':[], 'progress':{}, 'probe':{'running':False,'result':None},'job':None}
 for a in cfg['accounts']:
  groups=[]
  for g in a['groups']:
   confirm='failed' if g['chat']=='-101' else 'unconfirmed' if g['chat']=='-102' else 'success' if g['chat'] in ['-301','-302'] else None
   groups.append({'chat':g['chat'],'name':g['title'],'method':g.get('method','text'),'methods':[x['method'] for x in g.get('actions',[{'method':g.get('method','text')}])],'topic':g.get('topic',''),'action_count':len(g.get('actions',[{}])),
                  'share_group':g.get('share_group',''),'confirm':confirm,'done':confirm in ('success','unconfirmed'),
                  'sent':False if confirm=='failed' else True if confirm else None,'can_recheck':confirm=='unconfirmed',
                  'expected_peer':'-101' if confirm=='failed' else None,'actual_peer':'-999' if confirm=='failed' else None,
                  'source':'unknown' if confirm!='success' else 'reply_to_sent','error':'目标会话核对失败，未发送' if confirm=='failed' else '',
                  'replies':['签到成功，获得 10 积分'] if confirm=='success' else [],'detail':''})
   if confirm=='unconfirmed':
    groups[-1]['candidate_replies']=[{'mid':'candidate','t':'签到成功 +5，尚未关联当前发送'}]
    groups[-1]['feedback_hint']={'code':'rule_mismatch','message':'已捕获本轮关联反馈，但当前自定义判定词未命中。请检查该会话的成功／失败词。'}
  status['accounts'].append({'name':a['name'],'status':'上次已登录','total':len(groups),'done':sum(g['confirm']=='success' for g in groups),'groups':groups})

 async def intercept(route):
  nonlocal cfg,revision,busy,history_fail_once,status_fail_once
  req=route.request;path=urlparse(req.url).path
  if force_401 and req.headers.get('x-token','')!='valid-v116-tok':
   return await route.fulfill(status=401,json={'ok':False,'error':'需要访问令牌'})
  if req.method!='GET':
   data=req.post_data_json;posts.append({'path':path,'body':copy.deepcopy(data),'headers':req.headers})
   if path=='/api/config':cfg=copy.deepcopy(data['cfg']);revision='saved-'+str(len(posts));return await route.fulfill(json={'ok':True,'revision':revision})
   if path in ('/api/checkin_now','/api/probe','/api/recheck'):
    busy=True;status.update(busy=True,job={'id':'job','mode':{'/api/checkin_now':'checkin','/api/probe':'probe','/api/recheck':'recheck'}[path],'status':'running'});return await route.fulfill(status=202,json={'ok':True,'job_id':'job'})
   if path=='/api/cancel':busy=False;status.update(busy=False,job={'id':'job','mode':'checkin','status':'cancelled'});return await route.fulfill(json={'ok':True})
   if path=='/api/delete_account':
    del_acc=data.get('account','')
    cfg['accounts']=[a for a in cfg['accounts'] if a['name']!=del_acc]
    status['accounts']=[a for a in status['accounts'] if a['name']!=del_acc]
    revision='del-'+str(len(posts))
    return await route.fulfill(json={'ok':True,'revision':revision,'warnings':[]})
   if path=='/api/judge':return await route.fulfill(json={'ok':True,'confirm':'success','hits':{'success_keywords':['签到成功'],'fail_keywords':[]}})
   if path=='/api/remote-access':return await route.fulfill(json={'ok':True,'gui_public_url':'https://example.invalid/m','revision':'ra-1'})
   return await route.fulfill(json={'ok':True})
  if path=='/api/config':return await route.fulfill(json={**cfg,'_revision':revision})
  if path=='/api/status':
   if status_fail_once:
    status_fail_once=False
    return await route.fulfill(status=500,json={'ok':False,'error':'模拟状态服务暂不可用'})
   return await route.fulfill(json=status)
  if path=='/api/dialogs':return await route.fulfill(json={'ok':True,'dialogs':[{'id':'-401','title':"O'Reilly <group>",'type':'群组','is_forum':False},{'id':'-402','title':'新社区','type':'群组','is_forum':False}],'folders':['签到'],'cached':True,'updated':'2026-10-30 20:00'})
  if path=='/api/topics':topic_calls.append(req.url);return await route.fulfill(json={'ok':True,'is_forum':False,'topics':[]})
  if path=='/api/history':
   history_calls.append(req.url)
   if history_fail_once:
    history_fail_once=False
    return await route.fulfill(status=500,json={'ok':False,'error':'模拟历史服务暂不可用'})
   if 'q=Target' in req.url:return await route.fulfill(json={'ok':True,'rows':[],'total':0,'counts':{},'page':1,'limit':100})
   rows=[{'time':f'2026-10-{day} 09:32:{i:02}','account':'主账号','group':group,'status':status,'detail':detail}
         for i,(day,group,status,detail) in enumerate([
          (30,'开发者社区','失败','目标核对失败：页面仍停留在上一个会话。' * 5),
          (30,'摄影交流','未确认','已发送，等待本次发送关联的签到反馈。'),
          (30,'读书小组','成功','签到成功，获得 10 积分。\n今日累计 45 积分。'),
          (29,'开源讨论','成功','已签到，连续签到 7 天。')])]
   return await route.fulfill(json={'ok':True,'rows':rows,'total':150 if history_multi_page else 4,'counts':{'失败':1,'成功':2,'未确认':1},'page':1,'limit':100})
  if path=='/api/stats':return await route.fulfill(json={'ok':True,'total':{'成功':2,'未确认':1,'失败':1},'per_day':[{'date':'2026-10-30','成功':2,'未确认':1,'失败':1}],'per_acc':[{'account':'主账号','成功':2,'未确认':1,'失败':1}]})
  if path=='/api/logs':
   if 'q=empty-check' in req.url:return await route.fulfill(json={'ok':True,'text':''})
   return await route.fulfill(json={'ok':True,'text':'2026-10-30 [INFO] 本地测试日志\n2026-10-30 [ERROR] 测试报错\nTraceback (most recent call last):\n  RuntimeError: demo\n'})
  if path=='/api/remote-info':
   return await route.fulfill(json={'ok':True,'mobile_url':'http://127.0.0.1:8577/m','candidates':['http://127.0.0.1:8577/m'],'gui_host':'127.0.0.1','gui_port':8577,'is_loopback':True,'token_enabled':False,'token':''})
  if path=='/api/remote-access':
   return await route.fulfill(json={'ok':True,'gui_public_url':'https://example.invalid/m','revision':'ra-1'})
  return await route.fulfill(body='fixture data',content_type='text/plain')

 async def click_api(page,button,path):
  async with page.expect_response(lambda response:urlparse(response.url).path==path and response.request.method=='POST') as pending:
   await button.click()
  assert (await pending.value).ok

 async def confirm_scoped_job(page,account,chats=None):
  assert await page.get_by_role('checkbox',name='显示签到过程',exact=False).is_checked()
  await click_api(page,page.get_by_role('button',name='确认发送',exact=True),'/api/checkin_now')
  await page.get_by_role('button',name='取消任务',exact=True).first.wait_for()
  submitted=[p for p in posts if p['path']=='/api/checkin_now'][-1]['body']
  expected={'account':account,'show_browser':True} if chats is None else {'account':account,'chats':chats,'show_browser':True}
  assert submitted==expected,submitted
  assert await page.locator('[data-action="run-account"],[data-action="run-chat"],[data-action="run-account-filter"]').evaluate_all('(els)=>els.every(el=>el.disabled)')
  await page.get_by_role('button',name='取消任务',exact=True).first.click()
  await page.wait_for_function("document.querySelector('#job-banner').hidden")

 async with async_playwright() as pw:
  browser=await pw.chromium.launch(**({} if Path(pw.chromium.executable_path).is_file() else ({'channel':'msedge'} if sys.platform=='win32' else {})),headless=True)
  page=await browser.new_page(viewport={'width':1440,'height':1050})
  page.on('pageerror',lambda e:errors.append(str(e)))
  await page.route('**/api/**',intercept)
  await page.goto(BASE_URL)
  await page.get_by_role('heading',name='今天的签到').wait_for()
  await page.screenshot(path=str(OUT/'overview-desktop.png'),full_page=True)
  assert await page.get_by_text('0 次 · 未发送',exact=True).count()==1
  status['progress']={'主账号':{'chat':'-101','stage':'阶段一'}}
  status.update(busy=True,activity='阶段一',job={'id':'refresh-job','mode':'checkin','status':'running'})
  await page.locator('#job-banner .job-head').get_by_text('阶段一',exact=False).wait_for(timeout=7000)
  await page.locator('.inspector details').evaluate("el=>{el.open=true;window.savedInspector=el.closest('.inspector')}")
  status['activity']='阶段二';status['progress']['主账号']['stage']='阶段二'
  await page.locator('#job-banner .job-head').get_by_text('阶段二',exact=False).wait_for(timeout=4000)
  assert await page.evaluate("document.querySelector('.inspector')===window.savedInspector")
  assert '阶段二' in await page.locator('.task-table .is-running .row-stage').inner_text()
  assert await page.locator('.inspector details').evaluate('(el)=>el.open')
  status['accounts'][0]['groups'][0]['time']='12:34:56';status['activity']='阶段三'
  await page.locator('.task-table').get_by_text('12:34:56',exact=True).wait_for(timeout=4000)
  assert await page.locator('.inspector details').evaluate('(el)=>el.open')
  status.update(busy=False,activity='',job=None)
  await page.wait_for_function("document.querySelector('#job-banner').hidden")
  await page.get_by_role('button',name='需要处理',exact=True).click()
  assert await page.locator('.task-table tbody tr').count()==2
  await page.get_by_role('button',name='全部会话',exact=True).click()
  await page.get_by_role('textbox',name='搜索会话或账号').fill('摄影')
  assert await page.locator('.task-table tbody tr').count()==1
  assert '候选签到反馈' in await page.locator('.candidate-feedback').inner_text()
  assert '自定义判定词未命中' in await page.locator('.feedback-hint').inner_text()
  before_hint=len(posts)
  await page.get_by_role('button',name='检查判定词',exact=True).click()
  await page.get_by_role('textbox',name='本群成功词',exact=False).wait_for()
  assert not posts[before_hint:]
  await page.get_by_role('button',name='取消',exact=True).click()
  await page.get_by_role('textbox',name='账号名称',exact=True).fill('示例草稿账号')
  await page.get_by_role('button',name='签到工作台',exact=True).click()
  await page.get_by_role('button',name='检查判定词',exact=True).click()
  assert await page.locator('[data-account-name="0"]').input_value()=='示例草稿账号'
  await page.get_by_role('button',name='取消',exact=True).click()
  await page.get_by_role('textbox',name='账号名称',exact=True).fill('主账号')
  await page.get_by_role('button',name='签到工作台',exact=True).click()
  await click_api(page,page.get_by_role('button',name='仅补查反馈：主账号 / 摄影交流',exact=True),'/api/recheck')
  assert [p for p in posts if p['path']=='/api/recheck'][-1]['body']=={'account':'主账号','chats':['-102']}
  await page.get_by_role('button',name='取消任务',exact=True).first.click()
  await page.wait_for_function("document.querySelector('#job-banner').hidden")
  await page.get_by_role('textbox',name='搜索会话或账号').fill('')
  await page.get_by_role('combobox',name='筛选账号',exact=True).select_option('备用账号')
  assert await page.locator('.inspector h2').inner_text()=='开源讨论'
  await click_api(page,page.get_by_role('button',name='只检查此群',exact=True),'/api/probe')
  assert [p for p in posts if p['path']=='/api/probe'][-1]['body']=={'account':'备用账号','chats':['-201']}
  await page.get_by_role('button',name='取消任务',exact=True).first.click()
  await page.wait_for_function("document.querySelector('#job-banner').hidden")
  await page.get_by_role('textbox',name='搜索会话或账号').fill('不存在的会话')
  assert await page.locator('.inspector').count()==0
  await page.get_by_role('textbox',name='搜索会话或账号').fill('')
  await page.get_by_role('combobox',name='筛选账号',exact=True).select_option('')
  await click_api(page,page.get_by_role('button',name='补查全部待核对',exact=False),'/api/recheck')
  assert [p for p in posts if p['path']=='/api/recheck'][-1]['body']=={}
  await page.get_by_role('button',name='取消任务',exact=True).first.click()
  await page.wait_for_function("document.querySelector('#job-banner').hidden")
  await page.get_by_role('button',name='账号与规则',exact=True).click()
  await page.locator('.global-settings summary').click()
  assert await page.locator('[data-global="web_browser_channel"]').input_value()==''
  assert await page.locator('[data-global="reply_mode"]').input_value()=='reply_only'
  assert await page.locator('[data-global="success_keywords"]').input_value()==''
  assert await page.locator('[data-global="fail_keywords"]').input_value()==''
  status['accounts'][1]['status']='待扫码'
  await page.wait_for_function("document.querySelectorAll('.account-card')[1]?.innerText.includes('待扫码')",timeout=7000)
  status['accounts'][1]['status']='上次已登录'
  await page.wait_for_function("document.querySelectorAll('.account-card')[1]?.innerText.includes('上次已登录')",timeout=7000)
  assert await page.get_by_role('spinbutton',name='账号间隔最小值').input_value()=='2'
  assert await page.get_by_role('spinbutton',name='账号间隔最大值').input_value()=='2'
  await page.get_by_role('spinbutton',name='反馈窗口上限（秒）').fill('23')
  assert await page.locator('.save-bar.is-dirty').count()==1
  assert await page.locator('#nav-accounts .nav-dirty-dot').count()==1
  await page.locator('#group-search').fill('摄影')
  await page.get_by_role('checkbox',name='选择全部群',exact=True).check()
  assert '已选 1 个会话' in await page.locator('.bulk-bar').inner_text()
  await page.get_by_role('checkbox',name='选择全部群',exact=True).uncheck()
  await page.locator('#group-search').fill('')
  await page.locator('.account-card').nth(1).click(position={'x':10,'y':9})
  assert await page.get_by_role('textbox',name='账号名称',exact=True).input_value()=='备用账号'
  assert await page.get_by_role('button',name='管理会话：备用账号').get_attribute('aria-pressed')=='true'
  assert not await page.locator('#modal').is_visible()
  await page.get_by_role('button',name='管理会话：主账号').press('Space')
  assert await page.get_by_role('textbox',name='账号名称',exact=True).input_value()=='主账号'
  assert await page.get_by_role('spinbutton',name='反馈窗口上限（秒）').input_value()=='23'
  await page.locator('[data-action="edit-group"][data-index="0"]').click()
  await page.get_by_role('textbox',name='论坛话题',exact=True).fill('每日签到新话题')
  await page.get_by_role('button',name='保存到草稿',exact=True).click()
  assert await page.get_by_role('spinbutton',name='反馈窗口上限（秒）').input_value()=='23'
  await click_api(page,page.get_by_role('button',name='保存所有配置',exact=True),'/api/config')
  saved=[p for p in posts if p['path']=='/api/config'][-1]['body']['cfg']
  g=saved['accounts'][0]['groups'][0]
  assert g['topic']=='每日签到新话题' and g['folder']=='签到' and g['primary'] and g['reply_mode']=='after'
  assert saved['reply_wait_seconds']==23
  assert 'web_browser_channel' not in saved and 'reply_mode' not in saved
  await page.locator('[data-action="edit-group"][data-index="1"]').click()
  assert await page.get_by_role('textbox',name='按钮文字 · 一行一级').input_value()=='确认签到\n领取奖励'
  await page.get_by_role('button',name='保存到草稿',exact=True).click()
  await click_api(page,page.get_by_role('button',name='保存所有配置',exact=True),'/api/config')
  assert cfg['accounts'][0]['groups'][1]['click_button']==['确认签到','领取奖励']
  assert cfg['accounts'][0]['groups'][1]['message']==['/checkin','/daily']
  await page.get_by_role('button',name='添加群',exact=True).click()
  await page.get_by_role('button',name='从会话列表选择',exact=True).click()
  await page.get_by_role('button',name='选用',exact=True).first.click()
  await page.get_by_role('button',name='保存到草稿',exact=True).click()
  await click_api(page,page.get_by_role('button',name='保存所有配置',exact=True),'/api/config')
  await page.wait_for_timeout(100)
  assert cfg['accounts'][0]['groups'][-1]['title']=="O'Reilly <group>"
  # 验证「复制签到规则 → 勾选作为新群模板打开规则编辑」不崩溃且状态保留
  await page.locator('[data-action="copy-group"][data-index="0"]').click()
  await page.locator('#modal input[name="as_template"]').check()
  await page.get_by_role('button',name='确认复制',exact=True).click()
  await page.locator('#modal #group-form').wait_for()
  await page.locator('#modal [data-editor="chat"]').fill('-999')
  await page.locator('#modal').get_by_role('button',name='取消',exact=True).click()
  await page.locator('#modal').wait_for(state='hidden')
  await page.get_by_role('spinbutton',name='反馈窗口上限（秒）').fill('77')
  await page.locator('.brand').click()
  await page.get_by_role('heading',name='今天的签到').wait_for()
  await page.get_by_role('button',name='账号与规则',exact=True).click()
  assert await page.get_by_role('spinbutton',name='反馈窗口上限（秒）').input_value()=='77'
  await page.get_by_role('button',name='重新载入',exact=True).click()
  await page.get_by_role('button',name='放弃草稿并载入',exact=True).click()
  await page.wait_for_function("document.querySelector('[data-global=reply_wait_seconds]')?.value==='23'")
  assert await page.get_by_role('spinbutton',name='反馈窗口上限（秒）').input_value()=='23'
  await page.evaluate('window.scrollTo(0,0);document.querySelector("#notifications").replaceChildren()')
  await page.screenshot(path=str(OUT/'accounts-desktop.png'),full_page=True)
  await page.get_by_role('button',name='账号签到：主账号',exact=True).click()
  assert await page.locator('.plan-list').inner_text()=='主账号 · 2 个目标\n开发者社区、读书小组'
  await confirm_scoped_job(page,'主账号',None)
  await page.get_by_role('button',name='单群签到：主账号 / 开发者社区',exact=True).click()
  await confirm_scoped_job(page,'主账号',['-101'])
  await page.get_by_role('button',name='签到工作台',exact=True).click()
  await page.get_by_role('combobox',name='筛选账号',exact=True).select_option('备用账号')
  await page.get_by_role('button',name='签到此账号',exact=True).click()
  await confirm_scoped_job(page,'备用账号',None)
  await page.get_by_role('combobox',name='筛选账号',exact=True).select_option('')
  await page.get_by_role('button',name='单群重签：工作账号 / 英语角',exact=True).click()
  assert await page.locator('.plan-list').inner_text()=='工作账号 · 1 个目标\n英语角'
  await confirm_scoped_job(page,'工作账号',['-301'])
  await page.get_by_role('combobox',name='筛选账号',exact=True).select_option('工作账号')
  assert await page.get_by_role('button',name='签到此账号',exact=True).is_disabled()
  await page.get_by_role('combobox',name='筛选账号',exact=True).select_option('')
  await page.get_by_role('button',name='签到全部待办',exact=True).click()
  assert await page.get_by_role('checkbox',name='显示签到过程',exact=False).is_checked()
  await click_api(page,page.get_by_role('button',name='确认发送',exact=True),'/api/checkin_now')
  assert [p for p in posts if p['path']=='/api/checkin_now'][-1]['body']['show_browser'] is True
  await page.get_by_role('button',name='取消任务',exact=True).first.wait_for()
  await page.get_by_role('button',name='取消任务',exact=True).first.click()
  await page.get_by_role('button',name='执行记录',exact=True).click()
  await page.locator('.history-entry').first.wait_for()
  assert await page.locator('.history-day').count()==2
  assert await page.locator('.history-entry summary').first.evaluate('el=>el.getBoundingClientRect().height<65')
  assert await page.locator('.history-preview').first.evaluate('el=>el.getBoundingClientRect().width>200')
  await page.locator('.history-entry summary').first.click()
  assert await page.locator('details[open] .history-detail').count()==1
  assert (await page.locator('details[open] .history-detail').inner_text()).count('目标核对失败')==5
  await page.evaluate('document.querySelector("#notifications").replaceChildren()')
  await page.screenshot(path=str(OUT/'history-desktop.png'))
  await page.set_viewport_size({'width':390,'height':900})
  assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
  await page.screenshot(path=str(OUT/'history-mobile.png'))
  await page.set_viewport_size({'width':1440,'height':1050})
  await page.get_by_role('textbox',name='关键词',exact=True).fill('Target')
  await page.get_by_role('button',name='筛选',exact=True).click()
  await page.get_by_text('没有匹配的执行记录',exact=True).wait_for()
  await page.get_by_role('button',name='清空筛选',exact=True).click()
  await page.locator('.history-entry').first.wait_for()
  await page.get_by_role('button',name='统计',exact=True).click()
  await page.get_by_text('共 4 次记录',exact=False).wait_for()
  assert await page.locator('.legend-dot').count()==3
  await page.locator('.stats-row').first.click()
  await page.get_by_role('heading',name='执行记录',exact=True).wait_for()
  await page.get_by_role('button',name='运行日志',exact=True).click()
  await page.get_by_text('本地测试日志',exact=False).wait_for()
  assert await page.locator('.log-output .log-line.is-error').count()==3
  assert await page.locator('.log-output').evaluate('el=>[...el.childNodes].every(n=>n.nodeType===1)')
  # v1.12.3: empty logs polling must not wipe #log-search input
  await page.locator('#log-search').fill('empty-check')
  await page.locator('#log-filters button[type="submit"]').click()
  await page.get_by_text('没有匹配的日志记录',exact=True).wait_for()
  await page.locator('#log-search').fill('typing-in-empty')
  await page.evaluate("window.__emptyLogSearch = document.querySelector('#log-search')")
  await page.locator('[data-action="refresh-logs"]').wait_for()
  async with page.expect_response('**/api/status'):pass
  assert await page.evaluate("document.querySelector('#log-search') === window.__emptyLogSearch || document.querySelector('#log-search').value === 'typing-in-empty'")
  # v1.12.4: explicit filter & reset re-renders logs list cleanly
  await page.locator('#log-search').fill('')
  await page.locator('[data-action="log-reset"]').click()
  await page.get_by_text('本地测试日志',exact=False).wait_for()
  await page.locator('#log-search').fill('empty-check')
  await page.locator('#log-filters button[type="submit"]').click()
  await page.get_by_text('没有匹配的日志记录',exact=True).wait_for()
  await page.locator('[data-action="log-reset"]').click()
  await page.get_by_text('本地测试日志',exact=False).wait_for()
  assert await page.locator('#log-search').input_value()==''
  await page.get_by_role('button',name='签到工作台',exact=True).click()
  # v1.19.0: overview filter click switches static active pill cleanly without .lg-lens
  assert await page.locator('.task-surface > .filters > .lg-lens').count()==0
  await page.locator('.task-surface > .filters button[data-filter="failed"]').click()
  assert await page.locator('.task-surface > .filters button[data-filter="failed"]').get_attribute('aria-pressed')=='true'
  active_filter_bg=await page.locator('.task-surface > .filters button[data-filter="failed"]').evaluate('el=>getComputedStyle(el).backgroundColor')
  assert active_filter_bg not in ('','transparent','rgba(0, 0, 0, 0)'),active_filter_bg
  await page.locator('.task-surface > .filters button[data-filter="all"]').click()
  # v1.12.3: remote public URL save strips #token= fragment before POST
  await page.locator('#remote-mobile-btn').click()
  await page.locator('#remote-url-input').wait_for(state='visible')
  await page.locator('#remote-url-input').fill('https://example.invalid/m?foo=1#token=secret123')
  await click_api(page,page.locator('[data-action="save-remote-public-url"]'),'/api/remote-access')
  ra_post=[p for p in posts if p['path']=='/api/remote-access'][-1]['body']
  assert ra_post.get('public_url')=='https://example.invalid/m',ra_post
  await page.locator('#modal [data-action="close-modal"]').first.click()
  await page.locator('#modal').wait_for(state='hidden')
  await page.get_by_role('button',name='签到工作台',exact=True).click()
  await page.locator('.metric-failed').click()
  assert await page.locator('.task-table tbody tr').count()==1
  await page.locator('.metric-failed').click()
  assert await page.locator('.task-table tbody tr').count()==6
  await page.evaluate('document.querySelector("#notifications").replaceChildren()')
  for width in [1024,736,390,320]:
   await page.set_viewport_size({'width':width,'height':1000})
   await page.wait_for_timeout(80)
   bounds=await page.evaluate('''()=>({width:innerWidth,scroll:document.documentElement.scrollWidth,buttons:[...document.querySelectorAll('main button,.sidebar button')].filter(el=>el.getBoundingClientRect().width && el.getBoundingClientRect().right>innerWidth+1).length})''')
   assert bounds['scroll']<=width+1 and bounds['buttons']==0,bounds
  await page.screenshot(path=str(OUT/'overview-mobile.png'),full_page=True)
  await page.set_viewport_size({'width':390,'height':900})
  await page.get_by_role('button',name='开源讨论',exact=True).click()
  await page.wait_for_function("document.querySelector('.inspector').getBoundingClientRect().top<innerHeight && document.querySelector('.inspector').getBoundingClientRect().top>=-2")
  await page.get_by_role('button',name='返回会话列表',exact=True).click()
  await page.wait_for_function("document.querySelector('.task-table tr.selected').getBoundingClientRect().top<innerHeight && document.querySelector('.task-table tr.selected').getBoundingClientRect().bottom>0")
  await page.set_viewport_size({'width':1440,'height':1050})
  # Verify text selection persists across /api/status polling and inspector chat ID copy works
  await page.evaluate('''()=>{const h=document.querySelector('.messager-checkin-head h2');const r=document.createRange();r.selectNodeContents(h);const s=window.getSelection();s.removeAllRanges();s.addRange(r);}''')
  async with page.expect_response('**/api/status'):pass
  assert (await page.evaluate('window.getSelection().toString()')).strip()=='关联发言任务'
  await page.evaluate('window.getSelection().removeAllRanges()')
  await page.locator('.inspector [data-action="copy-text"]').click()
  await page.get_by_text('已复制到剪贴板',exact=False).wait_for()
  await page.get_by_role('button',name='夜间模式',exact=True).click()
  assert await page.locator('#theme-dark').get_attribute('aria-pressed')=='true'
  assert await page.locator('#theme-light').get_attribute('aria-pressed')=='false'
  await page.evaluate('window.scrollTo(0,0);document.querySelector("#notifications").replaceChildren()')
  await page.wait_for_timeout(80)
  await page.screenshot(path=str(OUT/'overview-dark.png'),full_page=True)
  await page.get_by_role('button',name='日间模式',exact=True).click()
  await page.reload();await page.get_by_role('heading',name='今天的签到').wait_for()
  assert await page.evaluate('document.documentElement.dataset.theme')=='light'
  assert await page.locator('#theme-light').get_attribute('aria-pressed')=='true'
  status.update(busy=False,job={'id':'completed-job','mode':'checkin','status':'completed','retry_map':{'主账号':['-101','-102']}})
  await page.get_by_role('button',name='查看待处理',exact=True).wait_for(timeout=7000)
  assert '2 个会话需要核对' in await page.locator('#job-banner').inner_text()
  await page.get_by_role('button',name='查看待处理',exact=True).click()
  assert await page.locator('.task-table tbody tr').count()==2
  # Multi-select chats batch补签 across rows
  await page.locator('[data-control="select-all-overview"]').check()
  await page.locator('#overview-bulk-bar').wait_for(state='visible')
  await page.locator('[data-action="run-selected-chats"]').click()
  await page.locator('#modal').get_by_role('heading',name='确认批量补签（已选 2 个会话）',exact=True).wait_for()
  await click_api(page,page.get_by_role('button',name='确认发送',exact=True),'/api/checkin_now')
  batch_sub=[p for p in posts if p['path']=='/api/checkin_now'][-1]['body']
  assert batch_sub.get('chats_by_account')=={'主账号':['-101','-102']},batch_sub
  await page.get_by_role('button',name='取消任务',exact=True).first.click()
  # v1.7.1 UI regressions: normalizeActions text check, disabled chat skipped by select-unfinished, delete_account clears accountFilter
  await page.get_by_role('button',name='账号与规则',exact=True).click()
  await page.get_by_role('button',name='添加群',exact=True).click()
  await page.locator('[data-editor="chat"]').fill('@demobot')
  await page.locator('[data-action-field="message"][data-index="0"]').fill('   ')
  await page.get_by_role('button',name='保存到草稿',exact=True).click()
  await page.locator('#editor-error').filter(has_text='文字签到必须配置发送文字').wait_for()
  # v1.12.4: mutating actions clears stale editor error and keeps it cleared across redraw
  await page.get_by_role('button',name='添加动作',exact=True).click()
  await page.locator('#editor-error').wait_for(state='hidden')
  await page.locator('[data-action="remove-action"][data-index="1"]').click()
  await page.locator('#editor-error').wait_for(state='hidden')
  await page.get_by_role('button',name='取消',exact=True).click()
  await page.locator('#modal').wait_for(state='hidden')
  # Mark an enabled-false chat in status, wait for status sync, and ensure select-unfinished-chats skips it
  status['accounts'][1]['groups'][0]['enabled']=False
  await page.get_by_role('button',name='签到工作台',exact=True).click()
  await page.get_by_role('button',name='全部会话',exact=True).click()
  async with page.expect_response('**/api/status'):pass
  if await page.locator('#overview-bulk-bar').is_visible():
   await page.get_by_role('button',name='清空选择',exact=True).click()
  await page.locator('#select-unfinished-chats').click()
  assert '已选 3 个群聊' in await page.locator('#overview-bulk-bar').inner_text()
  # v1.12.1: overview filtered selection ignores hidden checked rows
  await page.locator('[data-control="search"]').fill('开发者')
  await page.locator('#overview-bulk-bar').get_by_text('已选 1 个群聊',exact=False).wait_for()
  await page.locator('[data-action="run-selected-chats"]').click()
  await page.locator('#modal').get_by_role('heading',name='确认批量补签（已选 1 个会话）',exact=True).wait_for()
  await page.locator('#modal [data-action="close-modal"]').first.click()
  await page.locator('#modal').wait_for(state='hidden')
  await page.locator('[data-control="search"]').fill('')
  await page.locator('#overview-bulk-bar').get_by_text('已选 3 个群聊',exact=False).wait_for()
  # v1.13.0 / v1.19.0: inspecting a row and toggling selection preserve #navigation and .task-table instances
  await page.evaluate("() => { window.__navRef = document.querySelector('#navigation'); window.__tableRef = document.querySelector('.task-table'); }")
  second_title = (await page.locator('.row-title').nth(1).inner_text()).strip()
  await page.locator('.row-title').nth(1).click()
  assert (await page.locator('.inspector h2').inner_text()).strip() == second_title, 'inspect should update .inspector heading'
  assert await page.evaluate("() => window.__navRef === document.querySelector('#navigation') && window.__tableRef === document.querySelector('.task-table')"), 'inspect should patch locally without rebuilding nav/table'
  await page.locator('.overview-row-check').first.click()
  assert await page.evaluate("() => window.__navRef === document.querySelector('#navigation') && window.__tableRef === document.querySelector('.task-table')"), 'checkbox toggle should patch locally without rebuilding nav/table'
  # v1.14.1 & v1.14.2: failed+can_recheck（含存在 error 时）表格行与右侧 inspector 同步显示补查按钮
  status['accounts'][0]['groups'][0]['can_recheck']=True
  status['accounts'][0]['groups'][0]['error']='网络波动待核对'
  async with page.expect_response('**/api/status'):pass
  await page.locator('tr[data-row-key=\'["主账号","-101"]\'] [data-action="recheck"]').wait_for(state='visible')
  await page.locator('tr[data-row-key=\'["主账号","-101"]\'] .row-title').click()
  await page.locator('.inspector [data-action="recheck"]').wait_for(state='visible')
  status['accounts'][0]['groups'][0]['can_recheck']=False
  status['accounts'][0]['groups'][0]['error']='目标会话核对失败，未发送'
  await page.get_by_role('button',name='账号与规则',exact=True).click()
  # v1.14.2: 全局设置 reply_wait_seconds 缺省（未显式保存）时改后再改回默认值 6 不误判脏态
  if not await page.locator('.global-settings').evaluate('el=>el.open'):
   await page.locator('.global-settings summary').click()
  rw_inp=page.locator('[data-global="reply_wait_seconds"]')
  await rw_inp.fill('')
  await click_api(page,page.get_by_role('button',name='保存所有配置',exact=True),'/api/config')
  await page.wait_for_function("document.querySelectorAll('.save-bar.is-dirty').length===0")
  assert 'reply_wait_seconds' not in cfg
  await rw_inp.fill('9')
  assert await page.locator('.save-bar.is-dirty').count()==1
  await rw_inp.fill('6')
  assert await page.locator('.save-bar.is-dirty').count()==0
  await page.get_by_role('button',name='添加群',exact=True).click()
  before_topic_calls=len(topic_calls)
  await page.locator('[data-editor="chat"]').fill('-999888')
  await page.locator('#modal [data-action="close-modal"]').first.click()
  await page.locator('#modal').wait_for(state='hidden')
  await page.wait_for_timeout(120)
  assert len(topic_calls)==before_topic_calls,(before_topic_calls,topic_calls)
  # v1.14.2: 规则编辑器修改 chat 后直接点提交按钮「保存到草稿」不抢跑触发 /api/topics
  await page.get_by_role('button',name='添加群',exact=True).click()
  before_submit_topics=len(topic_calls)
  await page.locator('[data-editor="chat"]').fill('-777666')
  await page.locator('#group-form button[type="submit"]').click()
  await page.locator('#modal').wait_for(state='hidden')
  await page.wait_for_timeout(120)
  assert len(topic_calls)==before_submit_topics,(before_submit_topics,topic_calls)
  await page.get_by_role('button',name='重新载入',exact=True).click()
  await page.get_by_role('button',name='放弃草稿并载入',exact=True).click()
  await page.locator('#modal').wait_for(state='hidden')
  await page.get_by_role('button',name='签到工作台',exact=True).click()
  # Deleting filtered account clears stale accountFilter
  await page.get_by_role('combobox',name='筛选账号',exact=True).select_option('备用账号')
  await page.get_by_role('button',name='账号与规则',exact=True).click()
  await page.get_by_role('button',name='管理会话：备用账号').click()
  await page.get_by_role('button',name='删除账号与会话',exact=True).click()
  await page.locator('#modal [data-action="confirm-delete"]').click()
  await page.locator('#modal').wait_for(state='hidden')
  await page.get_by_role('button',name='签到工作台',exact=True).click()
  assert await page.get_by_role('combobox',name='筛选账号',exact=True).input_value()==''
  # v1.14.3: 停用会话即便带有今日 success 记录也不计入顶部 KPI 已完成分子，防止确认率超过 100%
  before_succ_txt=' '.join((await page.locator('#metric-success').inner_text()).split())
  status['accounts'][0]['groups'].append({'chat':'-909','name':'已停用旧群','enabled':False,'method':'text','confirm':'success','done':True,'sent':True})
  async with page.expect_response('**/api/status'):pass
  after_succ_txt=' '.join((await page.locator('#metric-success').inner_text()).split())
  assert after_succ_txt==before_succ_txt,(before_succ_txt,after_succ_txt)
  assert '1 个已停用' in await page.locator('.overview-page .subtitle').inner_text() or '已停用' in await page.locator('.overview-page .subtitle').inner_text()
  # v1.14.4: 停用会话复选框禁用且全选跳过；全局默认布尔改完改回无假脏态；草稿新账号可直接删除；hashchange 关闭弹窗；历史翻页同步新筛选；后台更新不锁死保存按钮
  disabled_cb=page.locator('tr[data-row-key=\'["主账号","-909"]\'] .overview-row-check')
  assert await disabled_cb.is_disabled()
  if await page.locator('#overview-bulk-bar').is_visible():
   await page.get_by_role('button',name='清空选择',exact=True).click()
  await page.locator('[data-control="select-all-overview"]').check()
  assert not await disabled_cb.is_checked()
  await page.get_by_role('button',name='清空选择',exact=True).click()

  await page.get_by_role('button',name='账号与规则',exact=True).click()
  if not await page.locator('.global-settings').evaluate('el=>el.open'):
   await page.locator('.global-settings summary').click()
  wh_cb=page.locator('[data-global="web_headless"]')
  orig_wh=await wh_cb.is_checked()
  await wh_cb.click()
  assert await page.locator('.save-bar.is-dirty').count()==1
  await wh_cb.click()
  assert await wh_cb.is_checked()==orig_wh
  assert await page.locator('.save-bar.is-dirty').count()==0

  # 新建未保存草稿账号后无需保存可直接删除
  await page.get_by_role('button',name='添加账号',exact=True).click()
  await page.locator('#account-form input[name="name"]').fill('临时草稿账号')
  await page.get_by_role('button',name='添加到草稿',exact=True).click()
  await page.locator('#modal').wait_for(state='hidden')
  assert await page.locator('.save-bar.is-dirty').count()==1
  await page.get_by_role('button',name='删除账号与会话',exact=True).click()
  await page.locator('#modal [data-action="confirm-delete-draft-account"]').wait_for(state='visible')
  await page.locator('#modal [data-action="confirm-delete-draft-account"]').click()
  await page.locator('#modal').wait_for(state='hidden')
  assert await page.locator('.save-bar.is-dirty').count()==0

  # 打开弹窗后触发 hashchange 自动关闭弹窗
  await page.get_by_role('button',name='添加群',exact=True).click()
  await page.locator('#modal[open]').wait_for(state='visible')
  await page.evaluate("window.location.hash='#overview'")
  await page.locator('#modal').wait_for(state='hidden')

  # 执行记录页修改筛选后直接点下一页，自动同步并携带新筛选词从第 1 页查询
  history_multi_page=True
  await page.get_by_role('button',name='执行记录',exact=True).click()
  await page.locator('[data-action="history-next"]').wait_for(state='visible')
  await page.get_by_role('textbox',name='关键词',exact=True).fill('SyncPageQ')
  before_h_calls=len(history_calls)
  await page.locator('[data-action="history-next"]').click()
  await page.wait_for_timeout(150)
  assert len(history_calls)>before_h_calls and 'q=SyncPageQ' in history_calls[-1] and 'page=1' in history_calls[-1],history_calls[-1:]
  history_multi_page=False

  # 后台处于更新下载中时，保存配置后普通业务按钮不被误锁死
  status['update_status']={'progress':{'in_progress':True,'phase':'downloading'}}
  await page.get_by_role('button',name='账号与规则',exact=True).click()
  async with page.expect_response('**/api/status'):pass
  await page.locator('[data-global="reply_wait_seconds"]').fill('7')
  save_btn=page.get_by_role('button',name='保存所有配置',exact=True)
  await click_api(page,save_btn,'/api/config')
  await page.wait_for_timeout(120)
  assert not await save_btn.is_disabled()
  status.pop('update_status',None)

  # v1.14.5 & v1.16.1: 无草稿修改时点击「重新载入」直接刷新最新配置（不误弹放弃草稿确认框），且已停用账号的「账号签到」保持禁用
  cfg['accounts'][0]['enabled']=False
  status['accounts'][0]['enabled']=False
  await page.get_by_role('button',name='签到工作台',exact=True).click()
  await page.get_by_role('button',name='账号与规则',exact=True).click()
  await page.get_by_role('button',name='重新载入',exact=True).click()
  assert not await page.locator('#modal').is_visible()
  await page.locator('.toast').filter(has_text='已重新载入最新配置').wait_for(state='visible')
  async with page.expect_response('**/api/status'):pass
  acc_run_btn=page.locator('[data-action="run-account"][data-account="主账号"]')
  assert await acc_run_btn.is_disabled()
  # 有未保存草稿修改时点击「重新载入」仍弹出放弃确认框
  await page.locator('[data-global="reply_wait_seconds"]').fill('9')
  await page.get_by_role('button',name='重新载入',exact=True).click()
  await page.get_by_role('button',name='放弃草稿并载入',exact=True).click()
  await page.locator('#modal').wait_for(state='hidden')
  cfg['accounts'][0]['enabled']=True
  status['accounts'][0]['enabled']=True

  # v1.15.0 & v1.16.1: 1) 点击顶部「已完成」KPI 卡片筛选 + 整行点击任务表切换右侧详情检查器
  await page.get_by_role('button',name='签到工作台',exact=True).click()
  await page.locator('#metric-success').click()
  succ_rows=await page.locator('tbody tr[data-row-key]').count()
  assert await page.locator('tr[data-row-key=\'["主账号","-909"]\']').count()==0
  assert succ_rows==2,succ_rows
  await page.locator('#metric-success').click()
  row_cnt=await page.locator('tbody tr[data-row-key]').count()
  if row_cnt>=2:
   target_tr=page.locator('tbody tr[data-row-key]').nth(1)
   target_key=await target_tr.get_attribute('data-row-key')
   await target_tr.locator('.result-cell').click()
   assert await page.locator('.inspector').get_attribute('data-inspected-key')==target_key

  # 2) v1.19.0 零动效与清晰静态层级校验：无 SVG 折射滤镜、无滑动透镜、全页无 CSS 动画/过渡/背景模糊，导航与主题激活态清晰可见
  static_info=await page.evaluate(r'''() => {
   const offenders = [];
   for (const el of document.querySelectorAll('*')) {
    const cs = getComputedStyle(el);
    if (cs.display === 'none') continue;
    const anim = cs.animationName || 'none';
    const trans = cs.transitionDuration || '0s';
    const bf = cs.backdropFilter || cs.webkitBackdropFilter || 'none';
    if (anim !== 'none' || !/^0m?s(?:,\s*0m?s)*$/.test(trans.trim()) || (bf && bf !== 'none')) {
     offenders.push({tag: el.tagName, cls: el.className, anim, trans, bf});
     if (offenders.length >= 5) break;
    }
   }
   const navCur = document.querySelector('#navigation button[aria-current="page"]');
   const themeCur = document.querySelector('.theme-btn[aria-pressed="true"]');
   return {
    opticalDefs: document.querySelectorAll('#lg-optical-defs').length,
    lensCount: document.querySelectorAll('.lg-lens').length,
    refractReady: document.documentElement.classList.contains('lg-refract-ready'),
    offenders,
    navCurBg: navCur ? getComputedStyle(navCur).backgroundColor : '',
    themeCurBg: themeCur ? getComputedStyle(themeCur).backgroundColor : '',
   };
  }''')
  assert static_info['opticalDefs']==0 and static_info['lensCount']==0 and not static_info['refractReady'] and not static_info['offenders'],static_info
  assert static_info['navCurBg'] not in ('','transparent','rgba(0, 0, 0, 0)'),static_info
  assert static_info['themeCurBg'] not in ('','transparent','rgba(0, 0, 0, 0)'),static_info

  # 3) 退出令牌立即清敏并渲染「工作台已锁定」空态，关闭弹窗后点导航在免令牌环境下自动恢复
  await page.evaluate("() => { localStorage.setItem('checkin_gui_token','demo-tok'); const b=document.querySelector('#logout-token-btn'); if(b)b.hidden=false; }")
  await page.locator('#logout-token-btn').click()
  await page.locator('#token-dialog').wait_for(state='visible')
  assert '工作台已锁定' in await page.locator('#main').inner_text()
  assert await page.locator('tbody tr[data-row-key]').count()==0
  await page.evaluate("() => { const d=document.querySelector('#token-dialog'); if(d?.open)d.close(); }")
  await page.get_by_role('button',name='账号与规则',exact=True).click()
  await page.get_by_role('textbox',name='账号名称',exact=True).wait_for(state='visible')

  # v1.17.0 / v1.19.0: 1) 相邻筛选按钮连切稳定可靠；2) .metric-card 无厚重按压方框阴影；3) 规则编辑器改 chat 后还原保留原话题
  await page.get_by_role('button',name='签到工作台',exact=True).click()
  all_btn=page.locator('.task-surface > .filters button[data-filter="all"]')
  att_btn=page.locator('.task-surface > .filters button[data-filter="attention"]')
  fail_btn=page.locator('.task-surface > .filters button[data-filter="failed"]')
  await att_btn.click()
  assert await att_btn.get_attribute('aria-pressed')=='true'
  await fail_btn.click()
  assert await fail_btn.get_attribute('aria-pressed')=='true'
  await all_btn.click()
  assert await all_btn.get_attribute('aria-pressed')=='true'
  metric_press_shadow=await page.evaluate('''() => {
   const m = document.querySelector('#metric-success');
   return m ? getComputedStyle(m).boxShadow : '';
  }''')
  assert 'rgba(12, 38, 86' not in metric_press_shadow, metric_press_shadow
  await page.get_by_role('button',name='账号与规则',exact=True).click()
  await page.locator('[data-action="edit-group"][data-index="0"]').click()
  orig_chat_val=await page.locator('[data-editor="chat"]').input_value()
  orig_topic_val=await page.get_by_role('textbox',name='论坛话题',exact=True).input_value()
  await page.locator('[data-editor="chat"]').fill('-999111')
  await page.locator('[data-editor="chat"]').fill(orig_chat_val)
  assert await page.get_by_role('textbox',name='论坛话题',exact=True).input_value()==orig_topic_val
  await page.locator('#modal [data-action="close-modal"]').first.click()
  await page.locator('#modal').wait_for(state='hidden')

  # v1.16.0: 首屏 401 锁屏不被冲掉、历史首次失败展示「重新加载」重试按钮、非轮询动作 401 立即锁屏清敏
  page2=await browser.new_page(viewport={'width':1440,'height':900})
  page2.on('pageerror',lambda e:errors.append(str(e)))
  await page2.route('**/api/**',intercept)
  force_401=True
  await page2.goto(BASE_URL)
  await page2.locator('#token-dialog').wait_for(state='visible')
  assert '工作台已锁定' in await page2.locator('#main').inner_text()
  assert await page2.locator('tbody tr[data-row-key]').count()==0
  force_401=False
  await page2.evaluate("() => { const d=document.querySelector('#token-dialog'); if(d?.open)d.close(); }")
  history_fail_once=True
  await page2.goto(BASE_URL+'/#history')
  await page2.locator('[data-action="reload-history"]').wait_for(state='visible')
  await page2.locator('[data-action="reload-history"]').click()
  await page2.locator('.history-entry').first.wait_for(state='visible')
  # 非轮询动作遭遇 401 立即锁定工作台清敏
  force_401=True
  await page2.locator('#history-filters button[type="submit"]').click()
  await page2.locator('#token-dialog').wait_for(state='visible')
  assert '工作台已锁定' in await page2.locator('#main').inner_text()
  force_401=False
  await page2.close()

  # v1.18.0 / v1.19.0: 1) 规则编辑器手输 chat 实时切换 #load-topics 可用态；2) 静态高清晰顶栏零折射零模糊；3) 首屏 /api/status 500 显示错误重试卡而非 0 账号空态
  await page.get_by_role('button',name='账号与规则',exact=True).click()
  await page.locator('[data-action="edit-group"][data-index="0"]').click()
  chat_inp=page.locator('[data-editor="chat"]')
  load_topics_btn=page.locator('#load-topics')
  await chat_inp.fill('')
  assert await load_topics_btn.is_disabled()
  await chat_inp.fill('123456789')
  assert '机器人或私聊' in await page.locator('.topic-field').inner_text()
  await chat_inp.fill('-100888777')
  assert not await load_topics_btn.is_disabled()
  await page.locator('#modal [data-action="close-modal"]').first.click()
  await page.locator('#modal').wait_for(state='hidden')

  await page.get_by_role('button',name='签到工作台',exact=True).click()
  static_desk=await page.evaluate('''() => {
   const topbar = document.querySelector('.topbar');
   return {
    refractReady: document.documentElement.classList.contains('lg-refract-ready'),
    topbarBackdrop: topbar ? (getComputedStyle(topbar).backdropFilter || getComputedStyle(topbar).webkitBackdropFilter || 'none') : 'none',
    lensCount: document.querySelectorAll('.lg-lens').length,
   };
  }''')
  assert (not static_desk['refractReady']) and static_desk['topbarBackdrop'] in ('','none') and static_desk['lensCount']==0, static_desk

  page3=await browser.new_page(viewport={'width':1440,'height':900})
  page3.on('pageerror',lambda e:errors.append(str(e)))
  await page3.route('**/api/**',intercept)
  status_fail_once=True
  await page3.goto(BASE_URL)
  await page3.locator('[data-action="retry-connect"]').wait_for(state='visible')
  assert '模拟状态服务暂不可用' in await page3.locator('#main').inner_text()
  await page3.locator('[data-action="retry-connect"]').click()
  await page3.locator('tbody tr[data-row-key]').first.wait_for(state='visible')
  await page3.close()

  # v1.20.0: 1) 日夜主题切换无 JS 错；2) 暗色四级表面层级不反转、已勾选 checkbox/switch 不变黑底或灰蓝；3) 搜索筛选态「移出系统」不误清隐藏行
  await page.locator('#theme-dark').click()
  await page.wait_for_timeout(120)
  assert await page.locator('.toast.error').count()==0
  await page.screenshot(path=str(OUT/'overview-desktop-dark.png'),full_page=True)
  await page.get_by_role('button',name='账号与规则',exact=True).click()
  await page.locator('.global-settings summary').click()
  await page.wait_for_timeout(120)
  await page.screenshot(path=str(OUT/'accounts-desktop-dark.png'),full_page=True)
  dark_visual=await page.evaluate('''() => {
   const lum = (str) => {
    const m = String(str || '').match(/\\d+/g);
    if (!m || m.length < 3) return -1;
    return Number(m[0]) * 0.299 + Number(m[1]) * 0.587 + Number(m[2]) * 0.114;
   };
   const probe = (v) => {
    const d = document.createElement('div');
    d.style.color = `var(${v})`;
    document.body.appendChild(d);
    const c = getComputedStyle(d).color;
    d.remove();
    return {color: c, lum: lum(c)};
   };
   const soft = probe('--soft');
   const panel = probe('--panel');
   const raised = probe('--raised');
   const cb = document.querySelector('[data-global="reply_second_pass"]');
   if (cb && !cb.checked) cb.checked = true;
   const cbBg = cb ? getComputedStyle(cb).backgroundColor : '';
   const sw = document.querySelector('.account-card .switch-toggle input:checked');
   const swBeforeBg = sw ? getComputedStyle(sw, '::before').backgroundColor : '';
   return {soft, panel, raised, cbBg, swBeforeBg};
  }''')
  assert dark_visual['soft']['lum'] < dark_visual['panel']['lum'] < dark_visual['raised']['lum'], dark_visual
  assert dark_visual['cbBg'] not in ('', 'rgb(17, 24, 39)', 'rgba(0, 0, 0, 0)'), dark_visual
  if dark_visual['swBeforeBg']:
   assert dark_visual['swBeforeBg'] not in ('rgb(43, 57, 84)', 'rgb(17, 24, 39)'), dark_visual

  # 搜索过滤态全选后「移出系统」不得误清隐藏行（开发者社区）的 share_group
  await page.get_by_role('button',name='管理会话：主账号').click()
  await page.locator('#group-search').fill('')
  await page.get_by_role('checkbox',name='选择全部群',exact=True).check()
  await page.locator('#group-search').fill('摄影')
  assert '已选 1 个会话' in await page.locator('.bulk-bar').inner_text()
  await page.locator('[data-action="clear-system"]').click()
  await page.locator('#group-search').fill('')
  first_row_text=await page.locator('.config-table tbody tr').first.inner_text()
  assert '社区积分' in first_row_text, first_row_text
  await page.locator('#theme-light').click()
  await page.wait_for_timeout(80)

  await browser.close()
 assert not errors,errors
 result={'passed':True,'js_errors':errors,'tested':['filters','search','filtered_inspector','progress_without_repaint','live_row_stage','single_chat_probe','row_feedback_recheck','evidence_expansion_preserved','completion_summary','scalar_delay','draft_preservation','group_field_roundtrip','multilevel_buttons','random_messages','quoted_chat_title','account_card_checkin','filtered_account_checkin','config_single_chat','successful_chat_recheck_send','processed_account_no_send','busy_execution_buttons','run_preview','cancel','history_filter','stats','logs','responsive_1024_736_390_320','theme_persistence','mobile_inspector_return'],'writes_intercepted':len(posts)}
 (OUT/'results.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
 print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__':asyncio.run(main())
