"""Real Chromium DOM tests, with local fixtures only and no Telegram connection."""
import asyncio
import time
import tempfile
import json
from pathlib import Path
import unittest
import sys
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace

from playwright.async_api import async_playwright, ElementHandle
import web_engine
from web_engine import WebEngine, SEL_COMPOSER
from core.logic import judge_replies


class NavigationRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_transient_connection_close_retries_navigation_only(self):
        engine=WebEngine({'name':'Fixture'}, {})
        engine.page=SimpleNamespace(goto=AsyncMock(side_effect=[RuntimeError('net::ERR_CONNECTION_CLOSED'),None]))
        engine._looks_logged_in_now=AsyncMock(return_value=True)
        with patch('web_engine.asyncio.sleep',AsyncMock()):
            self.assertTrue(await engine.is_logged_in())
        self.assertEqual(engine.page.goto.await_count,2)

    async def test_nontransient_navigation_error_is_not_retried(self):
        engine=WebEngine({'name':'Fixture'}, {})
        engine.page=SimpleNamespace(goto=AsyncMock(side_effect=RuntimeError('net::ERR_CERT_AUTHORITY_INVALID')))
        with self.assertRaisesRegex(RuntimeError,'本次未发送'):
            await engine.is_logged_in()
        self.assertEqual(engine.page.goto.await_count,1)

    async def test_connection_retry_has_a_fixed_limit(self):
        engine=WebEngine({'name':'Fixture'}, {})
        engine.page=SimpleNamespace(goto=AsyncMock(side_effect=RuntimeError('net::ERR_CONNECTION_CLOSED')))
        with patch('web_engine.asyncio.sleep',AsyncMock()),self.assertRaisesRegex(RuntimeError,'本次未发送'):
            await engine.is_logged_in()
        self.assertEqual(engine.page.goto.await_count,3)


class _SharedChromiumTestCase(unittest.TestCase):
    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        for name, attr in list(cls.__dict__.items()):
            if name.startswith('test_') and asyncio.iscoroutinefunction(attr):
                def _wrap(coro_fn):
                    def _sync(self):
                        return self._run_browser_test(coro_fn(self))
                    return _sync
                setattr(cls, name, _wrap(attr))

    @classmethod
    def setUpClass(cls):
        cls._runner = asyncio.Runner()
        async def _boot():
            pw = await async_playwright().start()
            launch_opts = {'headless': True}
            if not Path(pw.chromium.executable_path).is_file() and sys.platform == 'win32':
                launch_opts['channel'] = 'msedge'
            browser = await pw.chromium.launch(**launch_opts)
            return pw, browser
        cls._pw, cls._browser = cls._runner.run(_boot())

    @classmethod
    def tearDownClass(cls):
        async def _stop():
            try:
                await cls._browser.close()
            finally:
                await cls._pw.stop()
        try:
            cls._runner.run(_stop())
        finally:
            cls._runner.close()

    def _run_browser_test(self, coro):
        async def _execute():
            self.context = await self._browser.new_context()
            self.page = await self.context.new_page()
            try:
                await self.asyncSetUp()
                try:
                    return await coro
                finally:
                    await self.asyncTearDown()
            finally:
                await self.context.close()
        return self._runner.run(_execute())


class EngineDOMTests(_SharedChromiumTestCase):
    async def asyncSetUp(self):
        self.draft_directory=tempfile.TemporaryDirectory(prefix='draft-test-',dir=Path(__file__).resolve().parents[1]/'audit')
        profiles_root=Path(self.draft_directory.name)/'profiles'
        profiles_root.mkdir(parents=True,exist_ok=True)
        self._profiles_patch=patch.object(web_engine,'PROFILES_DIR',profiles_root)
        self._profiles_patch.start()
        await self.page.set_content('''<div class="chat-info"><span class="peer-title" data-peer-id="-101">Target</span></div>
            <div contenteditable="true" class="input-message-input" data-peer-id="-101"></div><div class="bubbles"><div class="bubbles-inner no-messages"></div></div>''')
        self.engine=WebEngine({'name':'Fixture'}, {})
        self.engine.page=self.page
        self.engine._mids_chat='-101'
        self.engine._expected_peer='-101'
        self.engine.profile.mkdir(parents=True,exist_ok=True)

    async def asyncTearDown(self):
        try:
            self._profiles_patch.stop()
        finally:
            self.draft_directory.cleanup()

    async def test_dialog_scan_waits_for_active_list_after_login(self):
        self.engine.ensure_login = AsyncMock()
        await self.page.set_content('''
            <div class="folders-tabs-scrollable">
              <button data-filter-id="0" aria-selected="true" aria-controls="all-dialogs">All</button>
            </div>
            <div id="chatlist-container">
              <div id="all-dialogs" class="tabs-tab active scrollable-y">
                <canvas class="dialogs-placeholder-canvas"></canvas><ul class="chatlist"></ul>
              </div>
              <div class="tabs-tab inactive"><ul class="chatlist">
                <li class="chatlist-chat" data-peer-id="-999"><span class="peer-title">Wrong folder</span></li>
              </ul></div>
            </div>
            <script>
              const list=document.querySelector('#all-dialogs .chatlist');
              setTimeout(()=>list.innerHTML=
                '<li class="chatlist-chat" data-peer-id="-201"><span class="is-forum"></span><span class="peer-title">Forum</span></li>',3300);
              setTimeout(()=>list.insertAdjacentHTML('beforeend',
                '<li class="chatlist-chat" data-peer-id="-202"><span class="peer-title">Later group</span></li>'),5100);
            </script>
        ''')
        self.assertEqual(await self.engine.list_chats(), [
            {'id':'-201','title':'Forum','is_forum':True,'type':'论坛群 · 含话题'},
            {'id':'-202','title':'Later group','is_forum':False,'type':'群组/频道'}])

    async def test_dialog_scan_distinguishes_loading_from_explicit_empty_folder(self):
        await self.page.set_content('''<div id="chatlist-container"><div class="tabs-tab active chatlist-parts">
          <canvas class="dialogs-placeholder-canvas"></canvas><ul class="chatlist"></ul></div></div>''')
        with self.assertRaisesRegex(RuntimeError,'未返回会话列表'):
            await self.engine._wait_dialog_list(timeout=200)
        await self.page.locator('.chatlist-parts').evaluate('''el=>{
            el.dataset.placeholderType='folder';el.innerHTML+='<div class="empty-placeholder">Empty</div>';
        }''')
        self.engine.ensure_login = AsyncMock()
        self.assertEqual(await self.engine.list_chats(), [])

    async def test_dialog_scan_recovers_when_virtual_list_jumps_to_bottom(self):
        self.engine.ensure_login = AsyncMock()
        await self.page.set_content('''
            <div id="chatlist-container" class="scrollable-y" style="height:120px;overflow:auto">
              <ul class="chatlist" style="margin:0;height:480px;position:relative;list-style:none"></ul>
            </div>
            <script>
              const scroller=document.querySelector('.scrollable-y');
              const list=scroller.querySelector('ul');
              let jumped=false;
              function render(){
                if(!jumped&&scroller.scrollTop>=140){
                  jumped=true;
                  scroller.scrollTop=scroller.scrollHeight;
                }
                const first=Math.floor(scroller.scrollTop/20);
                list.replaceChildren();
                for(let i=first;i<Math.min(first+7,24);i++){
                  const row=document.createElement('li');
                  row.className='chatlist-chat';
                  row.dataset.peerId=String(-300-i);
                  row.style.cssText='position:absolute;height:20px;top:'+i*20+'px';
                  row.innerHTML='<span class="peer-title">Fixture Group</span>';
                  list.append(row);
                }
              }
              scroller.addEventListener('scroll',render);
              render();
            </script>
        ''')
        dialogs = await self.engine.list_chats()
        self.assertEqual({row['id'] for row in dialogs}, {str(-300-i) for i in range(24)})

    async def bubble(self,mid,text,reply=None,age=0,out=False):
        await self.page.evaluate('''({mid,text,reply,age,out})=>{
            const b=document.createElement('div');b.className='bubble '+(out?'is-out':'is-in');
            b.dataset.mid=mid;b.dataset.peerId='-101';b.dataset.timestamp=Math.floor(Date.now()/1000)-age;
            if(reply)b.dataset.replyToMid=reply;const m=document.createElement('div');m.className='message';m.textContent=text;b.append(m);
            const pane=document.querySelector('.bubbles-inner')||document.querySelector('.bubbles');pane.classList.remove('no-messages');pane.append(b);
        }''',{'mid':mid,'text':text,'reply':reply,'age':age,'out':out})

    async def test_button_only_clicks_newest_exact_button_and_reads_popup(self):
        self.engine._expected_peer = self.engine._mids_chat = '701'
        await self.page.set_content('''
          <div class="chat-info"><span class="peer-title" data-peer-id="701">Example</span></div>
          <div contenteditable="true" class="input-message-input" data-peer-id="701"></div>
          <div class="bubbles">
            <div class="bubble is-in" data-peer-id="701" data-mid="1"><button class="reply-markup-button" id="old">✅ 点我签到</button></div>
            <div class="bubble is-in" data-peer-id="701" data-mid="2">
              <button class="reply-markup-button" id="latest"><span class="reply-markup-button-text"><img alt="✅"> 点我签到</span></button>
              <button class="reply-markup-button" id="disable">关闭提醒</button>
            </div>
          </div>
          <script>
            const rows=[...document.querySelectorAll('.bubble')];
            const now=Math.floor(Date.now()/1000);
            rows[0].dataset.timestamp=now-10;
            rows[1].dataset.timestamp=now;
            window.clicked=[];
            document.querySelector('#old').onclick=()=>window.clicked.push('old');
            document.querySelector('#disable').onclick=()=>window.clicked.push('disable');
            document.querySelector('#latest').onclick=()=>{
              window.clicked.push('latest');
              setTimeout(()=>{
                const popup=document.createElement('div');
                popup.className='popup popup-confirmation';
                popup.innerHTML='<p class="popup-description">签到成功，获得 8 积分</p><div class="popup-buttons"><button>确定</button></div>';
                popup.querySelector('button').onclick=()=>popup.remove();
                document.body.append(popup);
              },80);
            };
          </script>
        ''')
        self.engine.before_send = AsyncMock()
        self.assertEqual(await self.engine.click_existing_button('✅ 点我签到', None, time.time()-3600), '2')
        self.engine.before_send.assert_awaited_once()
        self.assertEqual(await self.engine.read_button_popup(1.5), '签到成功，获得 8 积分')
        self.assertEqual(await self.page.evaluate('window.clicked'), ['latest'])
        self.assertEqual(await self.page.locator('.popup-confirmation').count(), 0)

    async def test_button_only_rejects_link_to_a_different_peer(self):
        with self.assertRaisesRegex(ValueError, '会话不符'):
            await self.engine.click_existing_button('Confirm', 'https://t.me/c/123/17', 0)

    async def test_hash_does_not_override_visible_peer_and_send_is_blocked(self):
        await self.page.evaluate("location.hash='-999'")
        self.assertFalse(await self.engine._wait_opened('-999',timeout=.02))
        self.engine._expected_peer='-999'
        with self.assertRaisesRegex(RuntimeError,'目标会话核对失败'):
            await self.engine.send_text('must not send')
        self.assertEqual(await self.page.locator('[contenteditable]').inner_text(),'')

    async def test_delayed_topic_render_registers_sent_id_without_resending(self):
        self.engine._capture_by_chat['-101']=await self.engine.snapshot_incoming()
        await self.page.evaluate('''()=>setTimeout(()=>{const b=document.createElement('div');b.className='bubble is-out';b.dataset.mid='999';b.dataset.peerId='-101';b.dataset.timestamp=Math.floor(Date.now()/1000);b.innerHTML='<span class="message">签到</span>';document.querySelector('.bubbles').append(b)},3200)''')
        started=time.monotonic()
        await self.engine._track_sent_mid(None)
        self.assertIn('999',self.engine.last_sent_mids)
        self.assertGreater(time.monotonic()-started,3)
        self.assertLess(time.monotonic()-started,6)
        self.assertEqual(await self.page.locator('.bubble.is-out').count(),1)

    async def test_temporary_id_waits_for_server_id_before_leaving_chat(self):
        self.engine._capture_by_chat['-101']=await self.engine.snapshot_incoming()
        await self.bubble('500.0001','签到',out=True)
        await self.page.evaluate('''()=>setTimeout(()=>{
            const b=document.querySelector('[data-mid="500.0001"]');b.dataset.mid='501';
            const reply=document.createElement('div');reply.className='bubble is-in';reply.dataset.mid='502';reply.dataset.peerId='-101';reply.dataset.replyToMid='501';reply.dataset.timestamp=Math.floor(Date.now()/1000);reply.innerHTML='<span class="message">签到成功</span>';document.querySelector('.bubbles').append(reply);
        },300)''')
        started=time.monotonic()
        await self.engine._track_sent_mid(None)
        self.assertGreater(time.monotonic()-started,.2)
        self.assertIn('501',self.engine.last_sent_mids)
        await self.engine.watch_new_incoming(self.engine._capture_by_chat['-101'],1.5,'reply_only',idle_after=.05)
        self.assertEqual(self.engine.last_replied,['签到成功'])

    async def test_hidden_stale_title_is_not_a_visible_peer(self):
        await self.page.evaluate('''()=>{const d=document.createElement('div');d.className='chat-info';d.hidden=true;d.innerHTML='<span class="peer-title" data-peer-id="-999">Stale</span>';document.body.prepend(d)}''')
        self.assertEqual(await self.engine._opened_peer(),'-101')

    async def test_header_and_composer_must_agree(self):
        await self.page.locator('[contenteditable]').evaluate("el=>el.dataset.peerId='-999'")
        self.assertIsNone(await self.engine._opened_peer())

    async def test_topic_match_is_exact_not_substring(self):
        self.engine._expected_topic='Daily'
        self.engine._current_topic=AsyncMock(return_value='Daily unrelated')
        with self.assertRaisesRegex(RuntimeError,'话题核对失败'):
            await self.engine.assert_destination()

    async def test_draft_is_not_appended_or_sent(self):
        await self.page.locator('[contenteditable]').fill('existing draft')
        with self.assertRaisesRegex(RuntimeError,'已有草稿'):
            await self.engine.send_text('new command')
        self.assertEqual(await self.page.locator('[contenteditable]').inner_text(),'existing draft')

    async def test_same_text_new_mid_is_captured_and_old_loaded_mid_is_excluded(self):
        await self.bubble('100','签到成功',age=100)
        boundary=await self.engine.snapshot_incoming()
        self.engine.last_sent_mids={'501'}
        await self.bubble('101','old newly loaded text',age=100)
        await self.bubble('502','签到成功',reply='501')
        found=await self.engine.watch_new_incoming(boundary,1.5,idle_after=.05)
        self.assertEqual(found,['签到成功'])
        self.assertEqual(self.engine.last_replied,['签到成功'])

    async def test_unrelated_success_is_not_a_trusted_result(self):
        boundary=await self.engine.snapshot_incoming()
        self.engine.last_sent_mids={'501'}
        await self.bubble('502','签到成功',reply='someone-else')
        found=await self.engine.watch_new_incoming(boundary,1.5,'after',idle_after=.05)
        self.assertEqual(judge_replies({}, {},found,self.engine.last_replied),'unconfirmed')

    async def test_reactions_and_delivery_status_are_not_part_of_message_text(self):
        await self.bubble('502','',reply='501')
        await self.page.locator('[data-mid="502"] .message').evaluate('''el=>el.innerHTML='<div data-message-text-source>签到成功</div><reactions-element>other user</reactions-element><span class="time">19:2219:22</span>' ''')
        data=await self.page.evaluate(self.engine._IN_COLLECT_JS,{'peer':'-101','reset':True})
        self.assertEqual(data['items'][0]['t'],'签到成功')

    async def test_same_text_is_promoted_when_reply_attribution_arrives_late(self):
        boundary=await self.engine.snapshot_incoming()
        await self.bubble('502','签到成功')
        await self.engine.watch_new_incoming(boundary,.1,'after',sent_mids=['501'])
        self.assertEqual(self.engine.last_replied,[])
        await self.page.locator('[data-mid="502"]').evaluate("el=>el.dataset.replyToMid='501'")
        await self.engine.watch_new_incoming(boundary,.3,'after',sent_mids=['501'],idle_after=.02)
        self.assertEqual(self.engine.last_replied,['签到成功'])
        self.assertEqual(self.engine.last_evidence[0]['source'],'reply_to_sent')

    async def test_readonly_history_loads_original_window_without_touching_draft(self):
        await self.page.locator('[contenteditable]').fill('keep this draft')
        cutoff=time.time()-600
        await self.bubble('900','latest unrelated')
        await self.page.evaluate('''cutoff=>{
            const sc=document.createElement('div');sc.className='bubbles-scrollable';sc.style='height:80px;overflow:auto';
            const space=document.createElement('div');space.style.height='500px';sc.append(space);
            document.querySelector('.bubbles').append(sc);
            sc.addEventListener('scroll',()=>{
                if(window.loadedHistory)return;window.loadedHistory=true;
                const b=document.createElement('div');b.className='bubble is-in';
                Object.assign(b.dataset,{mid:'499',peerId:'-101',timestamp:String(Math.floor(cutoff-10))});
                b.innerHTML='<div class="message">older history</div>';document.querySelector('.bubbles').append(b);
            });
        }''',cutoff)
        data=await self.engine.collect_feedback_history({'peer':'-101','cutoff':cutoff},seconds=1)
        self.assertIn('499',[item['mid'] for item in data['items']])
        self.assertEqual(await self.page.locator('[contenteditable]').inner_text(),'keep this draft')

    async def test_readonly_recovery_requires_unique_own_outgoing_text(self):
        known={'peer':'-101','cutoff':time.time()-2,'seen':['100']}
        await self.bubble('100','签到',out=True)
        await self.bubble('501','签到',out=True)
        recovery=await self.engine.recover_sent_mids(known,'签到')
        self.assertEqual(recovery['sent_mids'],['501'])
        await self.bubble('503','签到',out=True)
        self.assertEqual((await self.engine.recover_sent_mids(known,'签到'))['sent_mids'],[])

    async def test_recovery_rejects_other_accounts_old_replies_and_ambiguous_ids(self):
        self.engine._self_peer='777'
        cutoff=time.time()-5
        for mentions,reply,age,second in [('888','501',0,False),('777','100',0,False),('777','501',100,False),('777','501',0,True)]:
            with self.subTest(mentions=mentions,reply=reply,age=age,second=second):
                await self.page.locator('.bubbles').evaluate('el=>el.innerHTML=""')
                await self.page.evaluate(self.engine._IN_COLLECT_JS,{'peer':'-101','reset':True})
                await self.bubble('502','',reply=reply,age=age)
                await self.page.locator('[data-mid="502"] .message').evaluate('(el,peer)=>el.innerHTML=`<div data-message-text-source><a data-follow="${peer}">Fixture</a> 签到成功</div>`',mentions)
                if second:
                    await self.bubble('504','',reply='503')
                    await self.page.locator('[data-mid="504"] .message').evaluate('el=>el.innerHTML=\'<a data-follow="777">Fixture</a> 签到成功\'')
                result=await self.engine.recover_sent_mids({'peer':'-101','cutoff':cutoff,'seen':['100']},'签到')
                self.assertEqual(result['sent_mids'],[])

    async def test_deleted_command_can_be_recovered_from_reply_naming_current_account(self):
        self.engine._self_peer='777'
        known={'peer':'-101','cutoff':time.time()-2,'sent_at':time.time()-2,'seen':[]}
        await self.bubble('502','',reply='501')
        await self.page.locator('[data-mid="502"] .message').evaluate('el=>el.innerHTML=\'<div data-message-text-source><a data-follow="777">Fixture</a> 签到成功</div>\'')
        recovered=await self.engine.recover_sent_mids(known,'签到')
        self.assertEqual(recovered['sent_mids'],['501'])
        self.assertEqual(recovered['source'],'account_mention_reply')
        await self.engine.watch_new_incoming(known,.2,'after',sent_mids=[],idle_after=.02)
        self.assertEqual(self.engine.last_replied,['Fixture 签到成功'])
        self.assertEqual(self.engine.last_allowed_mids,['501'])

    async def test_current_account_is_read_from_active_menu_avatar_and_keeps_draft(self):
        await self.page.locator('[contenteditable]').fill('original draft')
        await self.page.evaluate('''()=>{
            const toggle=document.createElement('button');toggle.className='sidebar-tools-button';toggle.setAttribute('aria-expanded','false');
            const menu=document.createElement('div');menu.setAttribute('role','menu');menu.hidden=true;
            menu.innerHTML='<div class="avatar active" data-peer-id="777">Current</div><div class="avatar" data-peer-id="888">Other</div>';
            toggle.onclick=()=>{menu.hidden=false;toggle.setAttribute('aria-expanded','true')};
            document.addEventListener('keydown',e=>{if(e.key==='Escape'){menu.hidden=true;toggle.setAttribute('aria-expanded','false')}});
            document.body.append(toggle,menu);
        }''')
        self.assertEqual(await self.engine.current_user_peer(),'777')
        self.assertEqual(await self.page.locator('[contenteditable]').inner_text(),'original draft')
        self.assertEqual(await self.page.locator('.sidebar-tools-button').get_attribute('aria-expanded'),'false')

    async def test_reply_to_previous_action_does_not_confirm_current_action(self):
        boundary=await self.engine.snapshot_incoming()
        self.engine.last_sent_mids={'501','601'}
        await self.bubble('602','签到成功',reply='501')
        await self.engine.watch_new_incoming(boundary,1.5,'after',idle_after=.05,sent_mids=['601'])
        self.assertEqual(self.engine.last_replied,[])

    async def test_temporary_mid_alias_is_tracked_without_trusting_old_outgoing(self):
        boundary=await self.engine.snapshot_incoming()
        self.engine.last_sent_mids={'501.0001'}
        await self.bubble('501.0001','my command',out=True)
        await self.page.evaluate('''async()=>{await new Promise(r=>setTimeout(r,0));document.querySelector('[data-mid="501.0001"]').dataset.mid='501'}''')
        await self.bubble('502','签到成功',reply='501')
        found=await self.engine.watch_new_incoming(boundary,1.5,idle_after=.05,sent_mids=['501.0001'])
        self.assertEqual(found,['签到成功'])
        self.assertIn('501',self.engine.last_allowed_mids)

    async def test_old_outgoing_ids_are_not_registered_as_this_round(self):
        for mid in ['100','200','300']: await self.bubble(mid,'old command',age=100,out=True)
        boundary=await self.engine.snapshot_incoming()
        self.engine.last_sent_mids={'501'}
        await self.bubble('502','签到成功',reply='300')
        await self.engine.watch_new_incoming(boundary,1.5,'after',idle_after=.05)
        self.assertEqual(self.engine.last_sent_mids,{'501'})
        self.assertEqual(self.engine.last_replied,[])

    async def test_edited_new_reply_is_collected_again_by_message_version(self):
        boundary=await self.engine.snapshot_incoming()
        self.engine.last_sent_mids={'501'}
        await self.bubble('502','处理中',reply='501')
        await self.engine.watch_new_incoming(boundary,1.5,idle_after=.05)
        await self.page.locator('[data-mid="502"] .message').evaluate("el=>el.textContent='签到成功'")
        found=await self.engine.watch_new_incoming(boundary,1.5,idle_after=.05)
        self.assertEqual(found,['签到成功'])

    async def test_intermediate_reply_does_not_end_feedback_window_early(self):
        boundary=await self.engine.snapshot_incoming()
        self.engine.last_sent_mids={'501'}
        await self.bubble('502','正在处理请求',reply='501')
        await self.page.locator('[data-mid="502"] .message').evaluate("el=>setTimeout(()=>el.textContent='签到成功',350)")
        start=time.monotonic()
        found=await self.engine.watch_new_incoming(boundary,1.3,idle_after=.05,
                    is_complete=lambda trusted:judge_replies({}, {}, trusted, trusted)!='unconfirmed')
        self.assertIn('签到成功',found)
        self.assertGreaterEqual(time.monotonic()-start,.35)
        self.assertEqual(judge_replies({}, {},found,self.engine.last_replied),'success')

    async def test_final_feedback_still_ends_before_full_window(self):
        boundary=await self.engine.snapshot_incoming()
        self.engine.last_sent_mids={'501'}
        await self.bubble('502','签到成功',reply='501')
        start=time.monotonic()
        await self.engine.watch_new_incoming(boundary,2,idle_after=.05,
                    is_complete=lambda trusted:judge_replies({}, {}, trusted, trusted)!='unconfirmed')
        self.assertLess(time.monotonic()-start,1.5)

    async def test_observer_remembers_reply_removed_before_next_poll(self):
        boundary=await self.engine.snapshot_incoming()
        self.engine.last_sent_mids={'501'}
        await self.bubble('502','签到成功',reply='501')
        await self.page.evaluate('''async()=>{await new Promise(r=>setTimeout(r,0));document.querySelector('[data-mid="502"]').remove()}''')
        self.assertEqual(await self.engine.watch_new_incoming(boundary,1.5,idle_after=.05),['签到成功'])

    async def test_feedback_deadline_bounds_slow_dom_evaluation(self):
        boundary=await self.engine.snapshot_incoming()
        async def delayed(*_): await asyncio.sleep(10)
        original=self.engine.page
        self.engine.page=type('SlowPage',(),{'evaluate':staticmethod(delayed)})()
        start=time.monotonic()
        await self.engine.watch_new_incoming(boundary,.05)
        self.assertLess(time.monotonic()-start,.3)
        self.engine.page=original

    async def test_historical_button_is_not_clicked(self):
        await self.bubble('100','old prompt',reply='501',age=100)
        await self.page.locator('[data-mid="100"]').evaluate('''el=>{const b=document.createElement('button');b.className='reply-markup-button';b.textContent='Confirm';b.onclick=()=>window.wasClicked=true;el.append(b)}''')
        await self.engine.snapshot_incoming()
        self.engine.last_sent_mids={'501'}
        self.assertFalse(await self.engine.click_button('Confirm',timeout=.1))
        self.assertFalse(await self.page.evaluate('window.wasClicked===true'))

    async def test_deleted_outgoing_command_keeps_id_and_trusts_its_reply(self):
        boundary=await self.engine.snapshot_incoming()
        await self.page.evaluate('''()=>{
            const b=document.createElement('div');b.className='bubble is-out';
            b.dataset.mid='501';b.dataset.peerId='-101';b.dataset.timestamp=Math.floor(Date.now()/1000);
            b.textContent='签到';document.querySelector('.bubbles').append(b);b.remove();
        }''')
        self.assertIsNone(await self.engine._last_out_mid())
        await self.engine._track_sent_mid(None)
        self.assertEqual(self.engine.last_sent_mids,{'501'})
        await self.bubble('502','签到成功',reply='501')
        self.assertEqual(await self.engine.watch_new_incoming(boundary,1.5,idle_after=.05),['签到成功'])
        self.assertEqual(self.engine.last_replied,['签到成功'])

    async def test_reply_added_and_removed_in_same_dom_batch_is_retained(self):
        boundary=await self.engine.snapshot_incoming()
        self.engine.last_sent_mids={'501'}
        await self.page.evaluate('''()=>{
            const b=document.createElement('div');b.className='bubble is-in';
            Object.assign(b.dataset,{mid:'502',peerId:'-101',replyToMid:'501',timestamp:String(Math.floor(Date.now()/1000))});
            b.innerHTML='<div class="message">签到成功</div>';document.querySelector('.bubbles').append(b);b.remove();
        }''')
        self.assertEqual(await self.engine.watch_new_incoming(boundary,1.5,idle_after=.05),['签到成功'])

    async def test_navigation_closes_forum_drawer_before_clicking_chat(self):
        await self.page.evaluate('''()=>{
            document.querySelector('.peer-title').dataset.peerId='-999';document.querySelector('[contenteditable]').dataset.peerId='-999';
            const ul=document.createElement('ul');ul.className='chatlist';ul.innerHTML='<a class="chatlist-chat" data-peer-id="-101" href="#-101">Target</a>';
            ul.querySelector('a').onclick=()=>{document.querySelector('.peer-title').dataset.peerId='-101';document.querySelector('[contenteditable]').dataset.peerId='-101'};document.body.append(ul);
            const panel=document.createElement('div');panel.className='topics-slider';panel.style='position:fixed;inset:0;background:white;z-index:100';
            panel.innerHTML='<button class="sidebar-close-button">Back</button>';panel.querySelector('button').onclick=()=>panel.remove();document.body.append(panel);
        }''')
        await self.engine.open_chat('-101','Target')
        self.assertEqual(await self.engine._opened_peer(),'-101')
        self.assertEqual(await self.page.locator('.topics-slider').count(),0)

    async def test_different_chat_routes_before_waiting_for_its_identity(self):
        await self.page.evaluate('''()=>addEventListener('hashchange',()=>{
            document.querySelector('.peer-title').dataset.peerId='-102';
            document.querySelector('[contenteditable]').dataset.peerId='-102';
        })''')
        observed=[];original=self.engine._wait_opened
        async def wait(*args,**kwargs):
            observed.append(self.page.url.split('#')[-1])
            return await original(*args,**kwargs)
        with patch.object(self.engine,'_wait_opened',side_effect=wait):
            await self.engine.open_chat('-102','Other fixture')
        self.assertTrue(observed)
        self.assertTrue(all(fragment=='-102' for fragment in observed))
        self.assertEqual(await self.engine.assert_destination(),'-102')

    async def test_already_open_chat_keeps_its_draft_without_routing_again(self):
        await self.page.locator('[contenteditable]').fill('Fixture draft')
        previous=self.page.url
        await self.engine.open_chat('-101','Target')
        self.assertEqual(self.page.url,previous)
        self.assertEqual(await self.page.locator('[contenteditable]').inner_text(),'Fixture draft')

    async def _navigation_fallback_fixture(self, final_peer):
        await self.page.evaluate('''()=>{
            document.querySelector('.peer-title').dataset.peerId='-999';
            document.querySelector('[contenteditable]').dataset.peerId='-999';
        }''')
        original_wait=self.engine._wait_opened
        async def short_wait(ref, timeout=6):
            return await original_wait(ref,timeout=.02)
        calls=0
        async def search(*args):
            nonlocal calls
            calls+=1
            if calls==2:
                await self.page.evaluate('''peer=>{
                    document.querySelector('.peer-title').dataset.peerId=peer;
                    document.querySelector('[contenteditable]').dataset.peerId=peer;
                }''',final_peer)
            return False
        self.engine._wait_opened=short_wait
        self.engine._open_visible_chat=AsyncMock(return_value=False)
        self.engine._scroll_find=AsyncMock(return_value=None)
        self.engine._open_by_search=search
        self.page.reload=AsyncMock()

    async def test_chat_rendered_after_last_search_budget_is_verified_before_failing(self):
        await self._navigation_fallback_fixture('-101')
        await self.engine.open_chat('-101','Late fixture')
        self.assertEqual(await self.engine.assert_destination(),'-101')
        self.assertEqual(await self.page.locator('[contenteditable]').inner_text(),'')

    async def test_final_navigation_check_rejects_a_different_peer(self):
        await self._navigation_fallback_fixture('-998')
        with self.assertRaisesRegex(RuntimeError,'目标 -101，当前 -998；未发送'):
            await self.engine.open_chat('-101','Same title')
        self.assertEqual(self.engine._last_actual_peer,'-998')
        self.assertEqual(await self.page.locator('[contenteditable]').inner_text(),'')

    async def test_opened_peer_without_ready_composer_reports_input_problem(self):
        await self._navigation_fallback_fixture('-101')
        original_first=self.engine._first
        async def missing_composer(selectors,*args,**kwargs):
            if selectors==SEL_COMPOSER:
                raise RuntimeError('Fixture composer unavailable')
            return await original_first(selectors,*args,**kwargs)
        self.engine._first=missing_composer
        with self.assertRaisesRegex(RuntimeError,'发送输入框尚未就绪或不可用；本次未发送'):
            await self.engine.open_chat('-101','Late fixture')
        self.assertEqual(self.engine._last_actual_peer,'-101')
        self.assertEqual(await self.page.locator('[contenteditable]').inner_text(),'')

    async def test_exact_active_sidebar_row_is_clicked_before_hash_fallback(self):
        await self.page.evaluate('''()=>{
            document.querySelector('.peer-title').dataset.peerId='-999';document.querySelector('[contenteditable]').dataset.peerId='-999';
            const rows=document.createElement('div');rows.innerHTML='<div class="tabs-tab"><button class="chatlist-chat" data-peer-id="-101">Cached</button></div><div class="tabs-tab active"><button class="chatlist-chat" data-peer-id="-999">Same title</button><button class="chatlist-chat" data-peer-id="-101">Same title</button></div>';
            rows.querySelector('.tabs-tab:not(.active) button').onclick=()=>window.wrongRow=true;
            rows.querySelector('[data-peer-id="-999"]').onclick=()=>window.wrongRow=true;
            rows.querySelector('.active [data-peer-id="-101"]').onclick=()=>{window.exactRow=true;document.querySelector('.peer-title').dataset.peerId='-101';document.querySelector('[contenteditable]').dataset.peerId='-101'};
            document.body.append(rows);
        }''')
        previous=self.page.url
        await self.engine.open_chat('-101','Same title')
        self.assertTrue(await self.page.evaluate('!!window.exactRow'))
        self.assertFalse(await self.page.evaluate('!!window.wrongRow'))
        self.assertEqual(self.page.url,previous)
        self.assertEqual(await self.engine.assert_destination(),'-101')

    async def media_fixture(self,send=True,hide_on_send=True):
        image=self.engine.profile/'fixture.png'
        import base64
        image.write_bytes(base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl2nGAAAAAASUVORK5CYII='))
        await self.page.evaluate('''({send,hide})=>{
            window.imagesSent=0;window.previewCloses=0;
            const old=document.createElement('div');old.className='popup popup-new-media';old.style.display='none';
            old.innerHTML='<button class="simple-message-input-confirm">Old cached send</button>';
            old.querySelector('button').onclick=()=>window.wrongPreviewSent=true;document.body.append(old);
            const input=document.createElement('input');input.type='file';input.style.display='none';document.body.append(input);
            const menu=document.createElement('button');menu.className='btn-menu-item';menu.textContent='Photo or Video';menu.hidden=true;
            menu.onclick=()=>input.click();document.body.append(menu);
            const attach=document.createElement('button');attach.className='attach-file';attach.textContent='Attach';
            attach.onclick=()=>menu.hidden=false;document.body.append(attach);
            input.onchange=()=>{
                menu.hidden=true;
                const popup=document.createElement('div');popup.className='popup popup-send-photo popup-new-media active';
                popup.innerHTML='<button class="popup-close" aria-label="Close">Close</button><div contenteditable="true" class="fixture-caption"></div>';
                popup.querySelector('.popup-close').onclick=()=>{window.previewCloses++;popup.remove()};
                if(send){const button=document.createElement('button');button.className='btn-primary simple-message-input-confirm';button.textContent='Send';
                    button.onclick=()=>{window.imagesSent++;window.sentCaption=popup.querySelector('.fixture-caption').textContent;if(hide)popup.remove()};popup.append(button)}
                document.body.append(popup);
            };
        }''',{'send':send,'hide':hide_on_send})
        return image

    async def test_modern_media_button_sends_owned_preview_without_fixed_waits(self):
        image=await self.media_fixture();start=time.monotonic()
        with patch.object(self.engine,'_track_sent_mid',AsyncMock()):
            await self.engine.send_image(image,'Fixture caption')
        self.assertEqual(await self.page.evaluate('imagesSent'),1)
        self.assertEqual(await self.page.evaluate('sentCaption'),'Fixture caption')
        self.assertFalse(await self.page.evaluate('!!window.wrongPreviewSent'))
        self.assertLess(time.monotonic()-start,3)
        self.assertIsNone(self.engine.last_draft_warning)

    async def test_failed_media_preparation_closes_preview_before_next_navigation(self):
        image=await self.media_fixture(send=False)
        with self.assertRaisesRegex(RuntimeError,'发送按钮不可用'):
            await self.engine.send_image(image,None)
        self.assertEqual(await self.page.evaluate('imagesSent'),0)
        self.assertEqual(await self.page.locator(self.engine.MEDIA_PREVIEW_SELECTOR).count(),0)
        self.assertIsNone(self.engine.send_started_at)
        await self.page.evaluate('''()=>addEventListener('hashchange',()=>{
            document.querySelector('.peer-title').dataset.peerId='-102';document.querySelector('.input-message-input').dataset.peerId='-102';
        })''')
        await self.engine.open_chat('-102','Next fixture')
        self.assertEqual(await self.engine.assert_destination(),'-102')

    async def test_cancelled_media_attempt_closes_preview_and_restores_original_draft(self):
        image=await self.media_fixture();composer=self.page.locator('.input-message-input');await composer.fill('Original fixture draft')
        self.engine.before_send=AsyncMock(side_effect=asyncio.CancelledError)
        with self.assertRaises(asyncio.CancelledError):
            async with self.engine.preserve_draft():
                await self.engine.send_image(image,'Fixture caption')
        self.assertEqual(await self.page.evaluate('imagesSent'),0)
        self.assertEqual(await self.page.locator(self.engine.MEDIA_PREVIEW_SELECTOR).count(),0)
        self.assertEqual(await composer.inner_text(),'Original fixture draft')
        self.assertFalse(list(self.engine.profile.glob('checkin-drafts/*.json')))

    async def test_existing_user_media_preview_is_preserved_and_navigation_fails_fast(self):
        image=await self.media_fixture()
        await self.page.evaluate("()=>{const p=document.createElement('div');p.className='popup popup-new-media active';p.id='user-preview';p.textContent='User attachment';document.body.append(p)}")
        with self.assertRaisesRegex(RuntimeError,'未关闭的图片预览'):
            await self.engine.send_image(image,None)
        with self.assertRaisesRegex(RuntimeError,'未关闭的图片预览'):
            await self.engine.open_chat('-102','Next fixture')
        self.assertEqual(await self.page.locator('#user-preview').count(),1)
        self.assertEqual(await self.page.evaluate('imagesSent'),0)

    async def test_media_click_without_acknowledgement_remains_sent_but_uncertain(self):
        image=await self.media_fixture(hide_on_send=False)
        with self.assertRaisesRegex(RuntimeError,'图片发送结果待核对') as caught:
            await self.engine.send_image(image,None)
        self.assertTrue(caught.exception.sent)
        self.assertTrue(caught.exception.uncertain)
        self.assertEqual(await self.page.evaluate('imagesSent'),1)
        self.assertEqual(await self.page.locator(self.engine.MEDIA_PREVIEW_SELECTOR).count(),0)

    async def test_chat_search_uses_exact_peer_instead_of_matching_title(self):
        await self.page.evaluate('''()=>{
            document.querySelector('.peer-title').dataset.peerId='-999';document.querySelector('[contenteditable]').dataset.peerId='-999';
            const d=document.createElement('div');d.innerHTML='<input class="input-search-input"><div class="search-super"><div class="row" data-peer-id="-999">Same title</div><div class="row" data-peer-id="-101">Same title</div></div>';
            d.querySelector('[data-peer-id="-999"]').onclick=()=>window.wrongClicked=true;
            d.querySelector('[data-peer-id="-101"]').onclick=()=>{document.querySelector('.peer-title').dataset.peerId='-101';document.querySelector('[contenteditable]').dataset.peerId='-101'};document.body.append(d);
        }''')
        self.assertTrue(await self.engine._open_by_search('Same title',-101))
        self.assertFalse(await self.page.evaluate('window.wrongClicked===true'))

    async def forum(self, rows=None, peer='-101', delay=0):
        rows=rows or [{'id':'4294967297','title':'讨论区'}]
        await self.page.evaluate('''({rows,peer,delay})=>{
            document.querySelector('.chat-info .peer-title').textContent='Forum';
            document.querySelector('.chat-info .peer-title').dataset.threadId='0';
            const drawer=document.createElement('div');drawer.className='topics-slider';
            drawer.style='margin-left:500px';drawer.innerHTML='<div class="topics-container"><div class="sidebar-header__title"><span class="peer-title"></span></div></div>';
            drawer.querySelector('.sidebar-header__title .peer-title').dataset.peerId=peer;
            window.topicClicks=[];
            for(const row of rows){
                const a=document.createElement('a');a.dataset.peerId=peer;a.dataset.threadId=row.id;
                a.innerHTML='<div class="row-title"><span class="peer-title"></span></div>';a.querySelector('span').textContent=row.title;
                a.onmousedown=()=>{window.topicClicks.push(row.id);setTimeout(()=>{
                    const title=document.querySelector('.chat-info .peer-title');title.dataset.peerId=peer;title.dataset.threadId=row.id;title.textContent=row.title;
                    document.querySelector('[contenteditable]').dataset.peerId=peer;
                },delay)};drawer.querySelector('.topics-container').append(a);
            }
            document.body.append(drawer);
        }''',{'rows':rows,'peer':peer,'delay':delay})

    async def test_topic_selection_is_exact_and_not_based_on_screen_coordinates(self):
        await self.forum([{'id':'20','title':'讨论区2'},{'id':'21','title':'讨论区'}])
        self.engine._expected_topic='讨论区'
        started=time.monotonic()
        self.assertTrue(await self.engine._enter_topic('讨论区'))
        self.assertLess(time.monotonic()-started,1)
        self.assertEqual(await self.page.evaluate('window.topicClicks'),['21'])
        self.assertEqual(self.engine._expected_topic_id,'21')
        self.assertEqual(await self.engine.assert_destination(),'-101')

    async def test_topic_drawer_can_switch_before_old_chat_peer_changes(self):
        await self.forum()
        await self.page.locator('.chat-info .peer-title').evaluate("el=>el.dataset.peerId='-999'")
        await self.page.locator('[contenteditable]').evaluate("el=>el.dataset.peerId='-999'")
        started=time.monotonic()
        await self.engine.open_chat('-101','Forum','讨论区','签到')
        self.assertLess(time.monotonic()-started,1)
        self.assertEqual(await self.page.evaluate('window.topicClicks'),['4294967297'])

    async def test_topic_waits_for_real_header_instead_of_fixed_sleep(self):
        await self.forum(delay=180)
        started=time.monotonic()
        self.assertTrue(await self.engine._enter_topic('讨论区'))
        elapsed=time.monotonic()-started
        self.assertGreaterEqual(elapsed,.16)
        self.assertLess(elapsed,1)

    async def test_same_topic_title_in_other_peer_is_never_clicked(self):
        await self.forum(peer='-999')
        self.assertFalse(await self.engine._enter_topic('讨论区',timeout=.12))
        self.assertEqual(await self.page.evaluate('window.topicClicks'),[])

    async def test_duplicate_topic_names_fail_without_clicking(self):
        await self.forum([{'id':'20','title':'讨论区'},{'id':'21','title':'讨论区'}])
        with self.assertRaisesRegex(RuntimeError,'同名话题'):
            await self.engine._enter_topic('讨论区')
        self.assertEqual(await self.page.evaluate('window.topicClicks'),[])

    async def test_saved_topic_id_selects_exact_duplicate_name(self):
        await self.forum([{'id':'20','title':'讨论区'},{'id':'21','title':'讨论区'}])
        await self.engine.open_chat('-101','Forum','讨论区',None,'21')
        self.assertEqual(await self.page.evaluate('window.topicClicks'),['21'])
        self.assertEqual(self.engine._expected_topic_id,'21')

    async def test_deleted_saved_id_never_falls_back_to_same_topic_name(self):
        await self.forum([{'id':'22','title':'讨论区'}])
        self.engine._configured_topic_id='21'
        with self.assertRaisesRegex(RuntimeError,'话题 ID 已不可用'):
            await self.engine._enter_topic('讨论区')
        self.assertEqual(await self.page.evaluate('window.topicClicks'),[])

    async def test_topic_listing_preserves_draft_and_never_enters_a_topic(self):
        await self.forum([{'id':'20','title':'讨论区'},{'id':'21','title':'讨论区'}])
        await self.page.locator('[contenteditable]').fill('existing draft')
        with patch.object(self.engine,'ensure_login',AsyncMock()):
            result=await self.engine.list_topics('-101')
        self.assertTrue(result['is_forum'])
        self.assertEqual([t['id'] for t in result['topics']],['20','21'])
        self.assertEqual(await self.page.locator('[contenteditable]').inner_text(),'existing draft')
        self.assertEqual(await self.page.evaluate('window.topicClicks'),[])

    async def test_stale_topic_cache_is_resolved_against_live_exact_row(self):
        await self.forum()
        self.engine._topic_ids={'-101':{'讨论区':'old-id'}}
        self.assertTrue(await self.engine._enter_topic('讨论区'))
        self.assertEqual(self.engine._topic_ids['-101']['讨论区'],'4294967297')

    async def test_same_title_with_wrong_thread_id_cannot_be_sent(self):
        await self.forum()
        self.engine._expected_topic='讨论区';self.engine._expected_topic_id='21'
        await self.page.locator('.chat-info .peer-title').evaluate("el=>{el.textContent='讨论区';el.dataset.threadId='22'}")
        with self.assertRaisesRegex(RuntimeError,'话题 ID 核对失败'):
            await self.engine.send_text('must not send')
        self.assertEqual(await self.page.locator('[contenteditable]').inner_text(),'')

    async def test_topic_title_without_thread_id_is_not_a_verified_destination(self):
        await self.page.locator('.chat-info .peer-title').evaluate("el=>el.textContent='讨论区'")
        self.assertFalse(await self.engine._enter_topic('讨论区',timeout=.12))

    async def test_verified_open_topic_does_not_click_or_wait_again(self):
        await self.forum()
        await self.engine.open_chat('-101','Forum','讨论区')
        started=time.monotonic()
        await self.engine.open_chat('-101','Forum','讨论区')
        self.assertLess(time.monotonic()-started,.5)
        self.assertEqual(await self.page.evaluate('window.topicClicks'),['4294967297'])

    async def test_conflicting_composer_and_header_topic_ids_are_rejected(self):
        await self.page.locator('.chat-info .peer-title').evaluate("el=>el.dataset.threadId='21'")
        await self.page.locator('[contenteditable]').evaluate("el=>el.dataset.threadId='22'")
        self.assertIsNone(await self.engine._opened_peer())

    async def test_topic_virtual_row_replacement_keeps_same_identity_and_one_click(self):
        await self.forum()
        await self.page.evaluate('''()=>{
            const row=document.querySelector('.topics-container a');
            row.animate([{transform:'translateX(0px)'},{transform:'translateX(30px)'}],{duration:200});
            setTimeout(()=>{const replacement=row.cloneNode(true);replacement.onmousedown=row.onmousedown;row.replaceWith(replacement)},20);
        }''')
        self.assertTrue(await self.engine._enter_topic('讨论区'))
        self.assertEqual(await self.page.evaluate('window.topicClicks'),['4294967297'])

    async def test_active_topic_in_visible_nested_slider_is_selectable(self):
        await self.forum()
        await self.page.evaluate('''()=>{
            const outer=document.createElement('div');outer.className='tabs-tab';
            const drawer=document.querySelector('.topics-slider');drawer.before(outer);outer.append(drawer);
            drawer.querySelector('.topics-container').classList.add('tabs-tab','active');
        }''')
        self.assertTrue(await self.engine._enter_topic('讨论区'))
        self.assertEqual(await self.page.evaluate('window.topicClicks'),['4294967297'])

    async def test_topic_drawer_disappearing_during_close_does_not_abort_navigation(self):
        await self.page.evaluate('''()=>{const p=document.createElement('div');p.className='topics-slider';p.innerHTML='<button class="sidebar-close-button">Back</button>';document.body.append(p)}''')
        original=ElementHandle.click
        async def click_then_detach(locator,*args,**kwargs):
            if 'sidebar-close-button' in (await locator.get_attribute('class') or ''):
                await locator.evaluate("el=>el.closest('.topics-slider').remove()")
                raise RuntimeError('Element was detached from the DOM')
            return await original(locator,*args,**kwargs)
        with patch.object(ElementHandle,'click',click_then_detach):
            await self.engine._close_topic_panel()
        self.assertEqual(await self.page.locator('.topics-slider').count(),0)

    async def test_offscreen_cached_drawer_does_not_block_closing_active_drawer(self):
        await self.page.evaluate('''()=>{
            for(const offscreen of [false,true]){
                const p=document.createElement('div');p.className='topics-slider';p.dataset.cached=String(offscreen);
                if(offscreen)p.style='position:absolute;left:-2000px;top:0';
                p.innerHTML='<button class="sidebar-close-button">Back</button>';
                p.querySelector('button').onclick=()=>p.remove();document.body.append(p);
            }
        }''')
        await self.engine._close_topic_panel()
        self.assertEqual(await self.page.locator('[data-cached="false"]').count(),0)
        self.assertEqual(await self.page.locator('[data-cached="true"]').count(),1)

    async def test_latest_button_loads_new_view_before_message_snapshot(self):
        await self.bubble('100','old message',age=100)
        await self.page.evaluate('''()=>{
            const button=document.createElement('button');button.className='bubbles-go-down';button.textContent='Latest';
            button.onclick=()=>setTimeout(()=>{
                document.querySelector('.bubbles').innerHTML='<div class="bubble is-in" data-mid="200" data-peer-id="-101"><div class="message">latest message</div></div>';
                document.querySelector('[data-mid="200"]').dataset.timestamp=Math.floor(Date.now()/1000);button.remove();
            },80);document.body.append(button);
        }''')
        boundary=await self.engine.snapshot_incoming()
        self.assertIn('200',boundary['seen'])
        self.assertNotIn('100',boundary['seen'])

    async def test_transparent_latest_button_does_not_block_ready_history(self):
        await self.bubble('100','existing message',age=100)
        await self.page.evaluate('''()=>{
            const b=document.createElement('button');b.className='bubbles-go-down';b.textContent='Latest';b.style.opacity='0';
            b.onclick=()=>{window.hiddenArrowClicked=true};document.body.append(b);
        }''')
        start=time.monotonic();boundary=await self.engine.snapshot_incoming()
        self.assertIn('100',boundary['seen'])
        self.assertFalse(await self.page.evaluate('!!window.hiddenArrowClicked'))
        self.assertLess(time.monotonic()-start,1.5)

    async def test_latest_arrow_retries_then_accepts_faded_button(self):
        await self.page.evaluate('''()=>{
            document.querySelector('.bubbles').innerHTML='<div class="bubbles-inner"></div>';
            const b=document.createElement('button');b.className='bubbles-go-down';b.textContent='Latest';window.arrowClicks=0;
            b.onclick=()=>{if(++window.arrowClicks===2){
                document.querySelector('.bubbles-inner').innerHTML='<div class="bubble is-in" data-mid="200" data-peer-id="-101"><div class="message">latest</div></div>';
                b.style.opacity='0';
            }};document.body.append(b);
        }''')
        boundary=await self.engine.snapshot_incoming()
        self.assertIn('200',boundary['seen'])
        self.assertEqual(await self.page.evaluate('window.arrowClicks'),2)

    async def test_feedback_clock_starts_at_send_instead_of_preparation(self):
        boundary=await self.engine.snapshot_incoming()
        prepared=boundary['cutoff'];await asyncio.sleep(.2)
        await self.page.locator('[contenteditable]').evaluate("el=>el.addEventListener('keydown',e=>{if(e.key==='Enter')window.sentEventAt=Date.now()/1000})")
        with patch.object(self.engine,'_composer_text',AsyncMock(return_value='')),patch.object(self.engine,'_track_sent_mid',AsyncMock()):
            await self.engine.send_text('签到')
        self.assertGreater(self.engine.send_started_at-prepared,.2)
        self.assertLessEqual(boundary['cutoff'],self.engine.send_started_at)
        self.assertGreaterEqual(self.engine.send_started_at+.01,await self.page.evaluate('window.sentEventAt'))
        self.assertEqual(boundary['sent_at'],self.engine.send_started_at)

    async def test_latest_arrow_uses_real_pointer_events(self):
        await self.bubble('100','existing message',age=100)
        await self.page.evaluate('''()=>{
            const b=document.createElement('button');b.className='bubbles-go-down';b.textContent='Latest';
            b.addEventListener('mousedown',e=>{window.trustedArrow=e.isTrusted;b.style.opacity='0'});document.body.append(b);
        }''')
        await self.engine.snapshot_incoming()
        self.assertTrue(await self.page.evaluate('window.trustedArrow'))

    async def test_latest_jump_recovers_empty_virtualized_viewport(self):
        await self.page.locator('.bubbles').evaluate('''el=>{
            el.innerHTML='<div class="bubbles-scrollable" style="height:100px;overflow:auto"><div style="height:900px"></div></div>';
            const viewport=el.querySelector('.bubbles-scrollable');
            const b=document.createElement('button');b.className='bubbles-go-down';b.textContent='Latest';
            b.onmousedown=()=>window.latestRequested=true;
            viewport.onscroll=()=>{if(window.latestRequested&&viewport.scrollTop>700){
                viewport.innerHTML='<div class="bubble is-in" data-mid="200" data-peer-id="-101"><div class="message">latest</div></div>';b.style.opacity='0';
            }};document.body.append(b);
        }''')
        boundary=await self.engine.snapshot_incoming()
        self.assertIn('200',boundary['seen'])

    async def test_latest_arrow_waits_for_initial_history_loading(self):
        await self.page.locator('.bubbles').evaluate('''el=>{
            el.innerHTML='<div class="bubbles-scrollable" style="height:100px;overflow:auto"></div>';
            const viewport=el.querySelector('.bubbles-scrollable');window.historyLoading=true;
            const b=document.createElement('button');b.className='bubbles-go-down';b.textContent='Latest';
            b.onmousedown=()=>{window.clickedBeforeLoad=window.historyLoading;b.style.opacity='0'};document.body.append(b);
            setTimeout(()=>{viewport.innerHTML='<div class="bubble is-in" data-mid="200" data-peer-id="-101"><div class="message">latest</div></div>';window.historyLoading=false},400);
        }''')
        boundary=await self.engine.snapshot_incoming()
        self.assertIn('200',boundary['seen'])
        self.assertFalse(await self.page.evaluate('window.clickedBeforeLoad'))

    async def test_feedback_arriving_during_send_ack_is_read_after_window_elapsed(self):
        boundary=await self.engine.snapshot_incoming()
        await self.bubble('502','签到成功',reply='501')
        start=time.monotonic()
        await self.engine.watch_new_incoming(boundary,.05,sent_mids=['501'],started_at=start-.5)
        self.assertEqual(self.engine.last_replied,['签到成功'])
        self.assertLess(time.monotonic()-start,.4)

    async def test_group_history_initial_render_finishes_before_baseline(self):
        await self.page.locator('.bubbles').evaluate('''el=>{
            el.innerHTML='<div class="bubbles-inner"></div>';
            setTimeout(()=>{const b=document.createElement('div');b.className='bubble is-in';b.dataset.mid='100';b.dataset.peerId='-101';b.dataset.timestamp=Math.floor(Date.now()/1000);b.textContent='existing message';el.querySelector('.bubbles-inner').append(b)},80);
        }''')
        boundary=await self.engine.snapshot_incoming()
        self.assertIn('100',boundary['seen'])

    async def test_explicit_empty_topic_can_establish_empty_baseline(self):
        await self.page.locator('.bubbles').evaluate("el=>el.innerHTML='<div class=\"bubbles-inner no-messages\"></div>'")
        boundary=await self.engine.snapshot_incoming()
        self.assertEqual(boundary['seen'],[])

    async def test_latest_button_is_used_when_history_has_not_rendered(self):
        await self.page.locator('.bubbles').evaluate('''el=>{
            el.innerHTML='<div class="bubbles-inner"></div>';
            const b=document.createElement('button');b.className='bubbles-go-down';b.textContent='Latest';
            b.onclick=()=>{setTimeout(()=>{
                el.querySelector('.bubbles-inner').innerHTML='<div class="bubble is-in" data-mid="200" data-peer-id="-101"><div class="message">latest</div></div>';
                el.querySelector('[data-mid="200"]').dataset.timestamp=Math.floor(Date.now()/1000);b.remove();
            },80)};document.body.append(b);
        }''')
        started=time.monotonic()
        boundary=await self.engine.snapshot_incoming()
        self.assertIn('200',boundary['seen'])
        self.assertLess(time.monotonic()-started,1.5)

    async def test_capture_boundary_remains_json_serializable_during_recheck(self):
        boundary=await self.engine.snapshot_incoming()
        json.dumps(boundary)
        self.engine.last_sent_mids={'501'}
        await self.bubble('502','签到成功',reply='501')
        await self.engine.watch_new_incoming(boundary,1.5,idle_after=.05)
        self.assertIn('502',boundary['seen'])
        json.dumps({'_last':{'actions':[{'boundary':boundary}]}})

    async def test_original_draft_is_cleared_for_action_and_restored_without_send(self):
        composer=self.page.locator('[contenteditable]')
        await composer.fill('原草稿\n第二行🙂')
        original=await composer.inner_text()
        async with self.engine.preserve_draft():
            self.assertEqual((await composer.inner_text()).strip(),'')
        self.assertEqual(await composer.inner_text(),original)
        self.assertFalse(list(self.engine.profile.glob('checkin-drafts/*.json')))
        self.assertIsNone(self.engine.last_draft_warning)

    async def test_draft_is_restored_when_action_raises(self):
        composer=self.page.locator('[contenteditable]');await composer.fill('原草稿')
        with self.assertRaisesRegex(RuntimeError,'send failed'):
            async with self.engine.preserve_draft():
                self.engine._automation_text='签到';await composer.fill('签到')
                raise RuntimeError('send failed')
        self.assertEqual(await composer.inner_text(),'原草稿')

    async def test_cancellation_waits_for_original_draft_restore(self):
        composer=self.page.locator('[contenteditable]');await composer.fill('取消也要恢复')
        ready=asyncio.Event()
        async def work():
            async with self.engine.preserve_draft():
                ready.set();await asyncio.sleep(10)
        task=asyncio.create_task(work());await ready.wait();task.cancel()
        with self.assertRaises(asyncio.CancelledError):await task
        self.assertEqual(await composer.inner_text(),'取消也要恢复')

    async def test_new_user_draft_is_not_overwritten_and_backup_is_retained(self):
        composer=self.page.locator('[contenteditable]');await composer.fill('原草稿')
        async with self.engine.preserve_draft():await composer.fill('用户新输入')
        self.assertEqual(await composer.inner_text(),'用户新输入')
        backup=list(self.engine.profile.glob('checkin-drafts/*.json'))
        self.assertEqual(len(backup),1)
        self.assertEqual(json.loads(backup[0].read_text(encoding='utf8'))['text'],'原草稿')
        self.assertIn('恢复需核对',self.engine.last_draft_warning)

    async def test_rich_draft_uses_editor_paste_handler(self):
        composer=self.page.locator('[contenteditable]')
        await composer.evaluate('''el=>{el.innerHTML='<strong>重点</strong> 草稿';el.addEventListener('paste',event=>{event.preventDefault();el.innerHTML=event.clipboardData.getData('text/html')})}''')
        async with self.engine.preserve_draft():pass
        self.assertEqual(await composer.locator('strong').inner_text(),'重点')
        self.assertIsNone(self.engine.last_draft_warning)

    async def test_changed_destination_never_receives_original_draft(self):
        composer=self.page.locator('[contenteditable]');await composer.fill('原草稿')
        async with self.engine.preserve_draft():
            await composer.evaluate("el=>el.dataset.peerId='-999'")
            await self.page.locator('.chat-info .peer-title').evaluate("el=>el.dataset.peerId='-999'")
        self.assertEqual((await composer.inner_text()).strip(),'')
        self.assertTrue(list(self.engine.profile.glob('checkin-drafts/*.json')))
        self.assertIn('恢复需核对',self.engine.last_draft_warning)

    async def test_private_chat_temp_mid_confirmed_immediately_when_bot_deletes_and_replies(self):
        self.engine._expected_peer = '701'
        self.engine._mids_chat = '701'
        await self.page.set_content('''
          <div class="chat-info"><span class="peer-title" data-peer-id="701">Bot</span></div>
          <div class="bubbles"><div class="bubbles-scrollable"><div class="bubbles-inner">
            <div class="bubble is-in" data-mid="100" data-peer-id="701" data-timestamp="1700000000"><span class="message">old</span></div>
          </div></div></div>
          <div contenteditable="true" class="input-message-input" data-peer-id="701"></div>
          <script>
            document.querySelector('[contenteditable]').addEventListener('keydown', e => {
              if (e.key !== 'Enter') return;
              e.preventDefault();
              e.target.textContent = '';
              const inner = document.querySelector('.bubbles-inner');
              const now = Math.floor(Date.now() / 1000);
              const out = document.createElement('div');
              out.className = 'bubble is-out is-sending';
              out.dataset.mid = '100.0001'; out.dataset.peerId = '701'; out.dataset.timestamp = String(now);
              out.innerHTML = '<span class="message">/checkin</span>';
              inner.append(out);
              setTimeout(() => {
                out.remove();
                const rep = document.createElement('div');
                rep.className = 'bubble is-in';
                rep.dataset.mid = '200'; rep.dataset.peerId = '701'; rep.dataset.timestamp = String(now + 1);
                rep.innerHTML = '<span class="message">请选择按钮</span>';
                inner.append(rep);
              }, 120);
            });
          </script>
        ''')
        await self.engine.snapshot_incoming()
        started = time.monotonic()
        await self.engine.send_text('/checkin')
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 3.0)
        self.assertTrue(self.engine._last_send_confirmed_by_reply)
        self.assertIn('100.0001', self.engine.last_sent_mids)

    async def test_button_only_reports_older_matching_message_clearly(self):
        self.engine._expected_peer = '701'
        self.engine._mids_chat = '701'
        yesterday = int(time.time()) - 86400
        await self.page.set_content(f'''
          <div class="chat-info"><span class="peer-title" data-peer-id="701">Bot</span></div>
          <div class="bubbles"><div class="bubbles-scrollable"><div class="bubbles-inner">
            <div class="bubble is-in" data-mid="50" data-peer-id="701" data-timestamp="{yesterday}">
              <span class="message">昨日推送</span>
              <div class="reply-markup"><button class="reply-markup-button"><span class="reply-markup-button-text">一键签到</span></button></div>
            </div>
          </div></div></div>
        ''')
        with self.assertRaisesRegex(RuntimeError, '今天尚未收到包含按钮「一键签到」的新消息.*最近匹配消息时间'):
            await self.engine.click_existing_button('一键签到', None, time.time() - 60)

    async def test_collect_feedback_history_exits_quickly_on_empty_nonscrollable_chat(self):
        self.engine._expected_peer = '-101'
        self.engine._mids_chat = '-101'
        await self.page.set_content('''
          <div class="chat-info"><span class="peer-title" data-peer-id="-101">Topic</span></div>
          <div class="bubbles"><div class="bubbles-scrollable" style="height:200px;overflow:auto"><div class="bubbles-inner no-messages"></div></div></div>
        ''')
        started = time.monotonic()
        res = await self.engine.collect_feedback_history({'peer': '-101', 'cutoff': time.time() - 100, 'seen': []}, seconds=6)
        elapsed = time.monotonic() - started
        self.assertEqual(res['items'], [])
        self.assertLess(elapsed, 2.5)

    async def test_open_by_search_uses_primary_segment_before_separator(self):
        await self.page.evaluate('''()=>{
            document.querySelector('.peer-title').dataset.peerId='-999';document.querySelector('[contenteditable]').dataset.peerId='-999';
            const d=document.createElement('div');d.innerHTML='<input class="input-search-input"><div class="search-super"></div>';
            const box=d.querySelector('input');const res=d.querySelector('.search-super');
            box.addEventListener('input',()=>{
                res.innerHTML=box.value==='AlphaBot'?'<div class="row" data-peer-id="701">AlphaBot | Long Subtitle</div>':'';
                const row=res.querySelector('.row');
                if(row)row.onclick=()=>{document.querySelector('.peer-title').dataset.peerId='701';document.querySelector('[contenteditable]').dataset.peerId='701'};
            });
            document.body.append(d);
        }''')
        self.assertTrue(await self.engine._open_by_search('AlphaBot | Long Subtitle', 701))

    async def test_watch_new_incoming_accepts_exclusive_self_mention_and_ignores_other_mention(self):
        self.engine._expected_peer = '-101'
        self.engine._mids_chat = '-101'
        self.engine._self_peer = '555001'
        now = int(time.time())
        await self.page.set_content(f'''
          <div class="chat-info"><span class="peer-title" data-peer-id="-101">Group</span></div>
          <div class="bubbles"><div class="bubbles-scrollable"><div class="bubbles-inner">
            <div class="bubble is-in" data-mid="10" data-peer-id="-101" data-timestamp="{now - 60}"><span class="message">old</span></div>
          </div></div></div>
        ''')
        known = await self.engine.snapshot_incoming()
        await self.page.evaluate(f'''()=>{{
            const inner=document.querySelector('.bubbles-inner');
            const other=document.createElement('div');
            other.className='bubble is-in'; other.dataset.mid='11'; other.dataset.peerId='-101'; other.dataset.timestamp='{now}';
            other.innerHTML='<span class="message"><a data-follow="999999">Other</a> 签到失败</span>';
            const mine=document.createElement('div');
            mine.className='bubble is-in'; mine.dataset.mid='12'; mine.dataset.peerId='-101'; mine.dataset.timestamp='{now + 1}';
            mine.innerHTML='<span class="message"><a data-follow="555001">Me</a> 签到成功 +5</span>';
            inner.append(other, mine);
        }}''')
        await self.engine.watch_new_incoming(known, 0.5, mode='reply_only', idle_after=0.1, sent_mids=['9'])
        self.assertEqual(self.engine.last_replied, ['Me 签到成功 +5'])
        self.assertEqual([e['source'] for e in self.engine.last_evidence], ['mention_self'])

    async def test_click_button_refreshes_send_started_monotonic_for_reply_wait(self):
        self.engine._expected_peer = '701'
        self.engine._mids_chat = '701'
        self.engine.send_started_monotonic = 1.0
        now = int(time.time())
        await self.page.set_content(f'''
          <div class="chat-info"><span class="peer-title" data-peer-id="701">Bot</span></div>
          <div class="bubbles"><div class="bubbles-scrollable"><div class="bubbles-inner">
            <div class="bubble is-in" data-mid="20" data-peer-id="701" data-timestamp="{now}">
              <span class="message">请选择</span>
              <div class="reply-markup"><button class="reply-markup-button"><span class="reply-markup-button-text">确认签到</span></button></div>
            </div>
          </div></div></div>
        ''')
        self.engine._capture_by_chat['701'] = {'peer': '701', 'cutoff': now - 5, 'seen': set()}
        self.engine._active_mids = {'19'}
        before = time.monotonic()
        self.assertTrue(await self.engine.click_button('确认签到', timeout=2))
        self.assertGreaterEqual(self.engine.send_started_monotonic, before)

    async def test_scroll_chat_bottom_recovers_when_go_down_stuck_without_clickable_button(self):
        self.engine._expected_peer = '-101'
        await self.page.set_content('''
          <div class="chat is-go-down-visible">
            <div class="chat-info"><span class="peer-title" data-peer-id="-101">Busy</span></div>
            <div class="bubbles"><div class="bubbles-scrollable" style="height:120px;overflow:auto">
              <div class="bubbles-inner" style="height:900px;display:flex;flex-direction:column;justify-content:flex-end">
                <div class="bubble is-in" data-mid="100" data-peer-id="-101"><span class="message">hi</span></div>
              </div>
            </div></div>
          </div>
          <script>
            const sc = document.querySelector('.bubbles-scrollable');
            sc.addEventListener('scroll', () => {
              if (sc.scrollTop + sc.clientHeight >= sc.scrollHeight - 20) {
                document.querySelector('.chat').classList.remove('is-go-down-visible');
              }
            });
          </script>
        ''')
        started = time.monotonic()
        await self.engine._scroll_chat_bottom()
        self.assertLess(time.monotonic() - started, 2.0)

    async def test_button_only_clicks_unclicked_older_reminder_and_captures_transient_toast(self):
        self.engine._expected_peer = self.engine._mids_chat = '701'
        three_days_ago = int(time.time()) - 3 * 86400
        await self.page.set_content(f'''
          <div class="chat active">
            <div class="chat-info"><span class="peer-title" data-peer-id="701">Bot</span></div>
            <div class="bubbles"><div class="bubbles-inner">
              <div class="bubble is-in" data-peer-id="701" data-mid="50" data-timestamp="{three_days_ago}">
                <div class="message"><div data-message-text-source="">发现您今日未签到，请问是否需要签到呢。</div><span class="time">00:56</span></div>
                <div class="reply-markup">
                  <button class="reply-markup-button" id="act"><span class="reply-markup-button-text">\ue918 ✅ 点我一键签到</span></button>
                  <button class="reply-markup-button" id="mute">关闭提醒</button>
                </div>
              </div>
            </div></div>
          </div>
          <div class="toast" id="stale-toast" style="height:24px">旧通知</div>
          <script>
            document.querySelector('#act').onclick = () => {{
              document.querySelector('.reply-markup').remove();
              const t = document.createElement('div');
              t.className = 'toast';
              t.style.height = '28px';
              t.textContent = '\ue901 签到成功！积分 +10';
              document.body.append(t);
              setTimeout(() => t.remove(), 25);
            }};
          </script>
        ''')
        boundary = await self.engine.snapshot_incoming()
        mid = await self.engine.click_existing_button('点我一键签到', None, 0)
        self.assertEqual(mid, '50')
        await asyncio.sleep(0.06)  # Simulate checkpoint disk write after transient toast already vanished
        found = await self.engine.watch_new_incoming(
            boundary, 1.0, 'reply_only', idle_after=0.05,
            watch_button_mid=mid,
            button_initial_text=self.engine._last_button_initial_text,
            button_initial_buttons=self.engine._last_button_initial_buttons,
            check_popup=True,
        )
        self.assertEqual(found, ['签到成功！积分 +10'])
        self.assertEqual(self.engine.last_replied, ['签到成功！积分 +10'])
        self.assertEqual(self.engine.last_evidence[0]['source'], 'button_popup')

    async def test_popup_with_link_is_dismissed_and_button_label_edit_is_captured(self):
        self.engine._expected_peer = self.engine._mids_chat = '701'
        now = int(time.time())
        await self.page.set_content(f'''
          <div class="chat active">
            <div class="chat-info"><span class="peer-title" data-peer-id="701">Bot</span></div>
            <div contenteditable="true" class="input-message-input" data-peer-id="701"></div>
            <div class="bubbles"><div class="bubbles-inner">
              <div class="bubble is-in" data-peer-id="701" data-mid="60" data-timestamp="{now}">
                <div class="message">菜单面板</div>
                <div class="reply-markup"><button class="reply-markup-button" id="b1">✅ 点我签到</button></div>
              </div>
            </div></div>
          </div>
          <script>
            document.querySelector('#b1').onclick = () => {{
              const p = document.createElement('div');
              p.className = 'popup popup-confirmation';
              p.innerHTML = '<div class="popup-description">今日已签到，访问 <a href="https://example.invalid">示例链接</a></div><div class="popup-buttons"><button>好</button></div>';
              p.querySelector('button').onclick = () => p.remove();
              document.body.append(p);
            }};
          </script>
        ''')
        await self.engine.click_existing_button('✅ 点我签到', None, 0)
        text = await self.engine.read_button_popup(1.5)
        self.assertIn('今日已签到', text)
        self.assertEqual(await self.page.locator('.popup-confirmation').count(), 0)

        # Now verify button-label-only edit without popup or message body change
        await self.page.evaluate('''() => {
          document.querySelector('#b1').onclick = () => {
            document.querySelector('#b1').textContent = '🎉 今日已签到';
          };
        }''')
        boundary = await self.engine.snapshot_incoming()
        mid = await self.engine.click_existing_button('✅ 点我签到', None, 0)
        found = await self.engine.watch_new_incoming(
            boundary, 1.0, 'reply_only', idle_after=0.05,
            watch_button_mid=mid,
            button_initial_text=self.engine._last_button_initial_text,
            button_initial_buttons=self.engine._last_button_initial_buttons,
            check_popup=True,
        )
        self.assertEqual(found, ['🎉 今日已签到'])
        self.assertEqual(self.engine.last_evidence[0]['source'], 'button_popup')

    async def test_scroll_chat_bottom_clicks_go_down_when_unread_slice_stays_empty(self):
        self.engine._expected_peer = '-101'
        await self.page.set_content('''
          <div class="chat tabs-tab is-go-down-visible" style="display:none">
            <div class="chat-info"><span class="peer-title" data-peer-id="-999">Cached</span></div>
            <div class="bubbles"><div class="bubbles-scrollable" style="height:200px"><div class="bubbles-inner"></div></div></div>
            <button class="bubbles-go-down">99</button>
          </div>
          <div class="chat tabs-tab active is-go-down-visible">
            <div class="chat-info"><span class="peer-title" data-peer-id="-101">UnreadGroup</span></div>
            <div class="bubbles"><div class="bubbles-scrollable" style="height:200px;overflow:auto"><div class="bubbles-inner"></div></div></div>
            <button class="bubbles-go-down" id="active-jump" style="width:40px;height:40px">999</button>
          </div>
          <script>
            document.querySelector('#active-jump').onclick = () => {
              const chat = document.querySelector('.chat.active');
              chat.classList.remove('is-go-down-visible');
              document.querySelector('#active-jump').style.opacity = '0';
              chat.querySelector('.bubbles-inner').innerHTML =
                '<div class="bubble is-in" data-mid="300" data-peer-id="-101" data-timestamp="' + Math.floor(Date.now()/1000) + '"><div class="message">latest</div></div>';
            };
          </script>
        ''')
        started = time.monotonic()
        boundary = await self.engine.snapshot_incoming()
        self.assertLess(time.monotonic() - started, 3.0)
        self.assertIn('300', boundary['seen'])

    async def test_scroll_chat_bottom_waits_for_go_down_when_sidebar_shows_unread_badge(self):
        self.engine._expected_peer = '-101'
        await self.page.set_content('''
          <div class="chatlist-container">
            <a class="chatlist-chat" data-peer-id="-101">
              <span class="dialog-subtitle-badge-unread unread" id="badge">50</span>
            </a>
          </div>
          <div class="chat tabs-tab active">
            <div class="chat-info"><span class="peer-title" data-peer-id="-101">BusyGroup</span></div>
            <div class="bubbles"><div class="bubbles-scrollable" style="height:200px;overflow:auto"><div class="bubbles-inner">
              <div class="bubble is-in" data-mid="100" data-peer-id="-101" data-timestamp="1700000000"><div class="message">stale cached</div></div>
            </div></div></div>
          </div>
          <script>
            setTimeout(() => {
              const chat = document.querySelector('.chat.active');
              chat.classList.add('is-go-down-visible');
              const btn = document.createElement('button');
              btn.className = 'bubbles-go-down';
              btn.style.cssText = 'width:40px;height:40px';
              btn.textContent = '50';
              btn.onclick = () => {
                document.querySelector('#badge').remove();
                chat.classList.remove('is-go-down-visible');
                btn.remove();
                chat.querySelector('.bubbles-inner').innerHTML =
                  '<div class="bubble is-in" data-mid="9000" data-peer-id="-101" data-timestamp="' + Math.floor(Date.now()/1000) + '"><div class="message">latest</div></div>';
              };
              chat.append(btn);
            }, 300);
          </script>
        ''')
        boundary = await self.engine.snapshot_incoming()
        self.assertIn('9000', boundary['seen'])
        self.assertNotIn('100', boundary['seen'])

    async def test_watch_new_incoming_recovers_server_mid_when_only_temporary_mid_present(self):
        self.engine._expected_peer = self.engine._mids_chat = '-101'
        self.engine._automation_text = '签到'
        now = int(time.time())
        known = {'peer': '-101', 'cutoff': now - 2, 'sent_at': now - 2, 'seen': []}
        await self.bubble('501', '签到', out=True)
        await self.bubble('502', '签到成功', reply='501')
        await self.engine.watch_new_incoming(known, 0.3, 'reply_only', idle_after=0.05, sent_mids=['100.0001'])
        self.assertEqual(self.engine.last_replied, ['签到成功'])
        self.assertIn('501', self.engine.last_allowed_mids)

    async def test_collect_feedback_history_targets_active_peer_scroller_and_mention_variants(self):
        self.engine._expected_peer = '-101'
        self.engine._mids_chat = '-101'
        self.engine._self_peer = '555001'
        cutoff = time.time() - 600
        await self.page.set_content('''
          <div class="chat tabs-tab">
            <div class="chat-info" style="display:none"><span class="peer-title" data-peer-id="-999">Other</span></div>
            <div class="bubbles"><div class="bubbles-scrollable" style="height:80px;overflow:auto"><div style="height:500px"></div></div></div>
          </div>
          <div class="chat tabs-tab active" id="target-chat">
            <div class="chat-info"><span class="peer-title" data-peer-id="-101">Target</span></div>
            <div class="bubbles"><div class="bubbles-scrollable" id="target-sc" style="height:80px;overflow:auto"><div style="height:500px"></div></div></div>
          </div>
        ''')
        await self.page.evaluate('''cutoff => {
            const sc = document.querySelector('#target-sc');
            sc.scrollTop = 300;
            const latest = document.createElement('div');
            latest.className = 'bubble is-in';
            Object.assign(latest.dataset, {mid: '900', peerId: '-101', timestamp: String(Math.floor(Date.now()/1000))});
            latest.innerHTML = '<div class="message"><div data-message-text-source><a class="mention" data-peer-id="555001">Me</a> 签到成功</div></div>';
            sc.append(latest);
            sc.addEventListener('scroll', () => {
                if (window.loadedTargetHistory) return;
                window.loadedTargetHistory = true;
                const old = document.createElement('div');
                old.className = 'bubble is-in';
                Object.assign(old.dataset, {mid: '499', peerId: '-101', timestamp: String(Math.floor(cutoff - 10))});
                old.innerHTML = '<div class="message"><div data-message-text-source><a href="tg://user?id=555001">Me</a> older</div></div>';
                sc.append(old);
            });
        }''', cutoff)
        res = await self.engine.collect_feedback_history({'peer': '-101', 'cutoff': cutoff}, seconds=1)
        by_mid = {item['mid']: item for item in res['items']}
        self.assertIn('499', by_mid)
        self.assertEqual(by_mid['900']['mentions'], ['555001'])
        self.assertEqual(by_mid['499']['mentions'], ['555001'])

    async def test_scroll_chat_bottom_waits_for_go_down_on_stale_cached_slice_without_sidebar_badge(self):
        self.engine._expected_peer = '-101'
        stale_ts = int(time.time()) - 7200
        await self.page.set_content(f'''
          <div class="chat tabs-tab active">
            <div class="chat-info"><span class="peer-title" data-peer-id="-101">BusyGroup</span></div>
            <div class="bubbles"><div class="bubbles-scrollable" style="height:200px;overflow:auto"><div class="bubbles-inner">
              <div class="bubble is-in" data-mid="100" data-peer-id="-101" data-timestamp="{stale_ts}"><div class="message">yesterday cached</div></div>
            </div></div></div>
          </div>
          <script>
            setTimeout(() => {{
              const chat = document.querySelector('.chat.active');
              chat.classList.add('is-go-down-visible');
              const btn = document.createElement('button');
              btn.className = 'bubbles-go-down';
              btn.style.cssText = 'width:40px;height:40px';
              btn.textContent = '1200';
              btn.onclick = () => {{
                chat.classList.remove('is-go-down-visible');
                btn.remove();
                chat.querySelector('.bubbles-inner').innerHTML =
                  '<div class="bubble is-in" data-mid="9001" data-peer-id="-101" data-timestamp="' + Math.floor(Date.now()/1000) + '"><div class="message">latest</div></div>';
              }};
              chat.append(btn);
            }}, 350);
          </script>
        ''')
        boundary = await self.engine.snapshot_incoming()
        self.assertIn('9001', boundary['seen'])
        self.assertNotIn('100', boundary['seen'])

    async def test_open_by_search_closes_search_panel_and_restores_chatlist_visibility(self):
        await self.page.set_content('''
          <div class="sidebar">
            <div class="sidebar-header">
              <button class="sidebar-close-button" style="display:none">Back</button>
              <input class="input-search-input">
            </div>
            <ul class="chatlist"><li class="chatlist-chat" data-peer-id="-202">Other</li></ul>
            <div class="search-super" style="display:none"></div>
          </div>
          <div class="chat-info"><span class="peer-title" data-peer-id="-999">Old</span></div>
          <div contenteditable="true" class="input-message-input" data-peer-id="-999"></div>
          <script>
            const box = document.querySelector('.input-search-input');
            const list = document.querySelector('ul.chatlist');
            const sup = document.querySelector('.search-super');
            const closeBtn = document.querySelector('.sidebar-close-button');
            closeBtn.onclick = () => {
              sup.style.display = 'none';
              closeBtn.style.display = 'none';
              list.style.display = '';
              box.value = '';
            };
            box.addEventListener('input', () => {
              list.style.display = 'none';
              sup.style.display = 'block';
              closeBtn.style.display = 'inline-block';
              sup.innerHTML = box.value === 'Target' ? '<div class="row" data-peer-id="-101">Target</div>' : '';
              const row = sup.querySelector('.row');
              if (row) row.onclick = () => {
                document.querySelector('.peer-title').dataset.peerId = '-101';
                document.querySelector('[contenteditable]').dataset.peerId = '-101';
              };
            });
          </script>
        ''')
        self.assertTrue(await self.engine._open_by_search('Target', -101))
        self.assertTrue(await self.page.locator('ul.chatlist').is_visible())
        self.assertFalse(await self.page.locator('.search-super').is_visible())

        self.assertFalse(await self.engine._open_by_search('Missing', -303))
        self.assertTrue(await self.page.locator('ul.chatlist').is_visible())
        self.assertEqual(await self.page.locator('.input-search-input').input_value(), '')

    async def test_readonly_forum_topic_allows_missing_composer_when_not_sending(self):
        await self.forum()
        await self.page.locator('[contenteditable]').evaluate('el => el.remove()')
        await self.engine.open_chat('-101', 'Forum', '讨论区', require_composer=False)
        self.assertEqual(await self.engine.assert_destination(), '-101')
        with self.assertRaisesRegex(RuntimeError, '话题 ID 核对失败'):
            await self.engine.assert_destination(require_composer=True)
        with self.assertRaisesRegex(RuntimeError, '话题 ID 核对失败'):
            await self.engine.send_text('must not send')

    async def test_in_collect_strips_reactions_element_zero_width_and_non_message_chrome(self):
        await self.page.evaluate('''() => {
            const pane = document.querySelector('.bubbles');
            const b1 = document.createElement('div');
            b1.className = 'bubble is-in'; b1.dataset.mid = '601'; b1.dataset.peerId = '-101';
            b1.innerHTML = '<div class="message">\u200b签到\uFEFF成功<reactions-element>👍 3</reactions-element><span class="time">09:00</span></div>';
            const b2 = document.createElement('div');
            b2.className = 'bubble is-in'; b2.dataset.mid = '602'; b2.dataset.peerId = '-101';
            b2.innerHTML = '<span class="avatar">AB</span><span class="bubble-name">User</span>打卡完成<span class="time">09:01</span>';
            const b3 = document.createElement('div');
            b3.className = 'bubble is-in'; b3.dataset.mid = '603'; b3.dataset.peerId = '-101';
            b3.innerHTML = '<div class="message"><div data-message-text-source="">下次可签到时间 08:00</div><span class="time">09:02</span></div>';
            pane.append(b1, b2, b3);
        }''')
        data = await self.page.evaluate(self.engine._IN_COLLECT_JS, {'peer': '-101', 'reset': True})
        by_mid = {item['mid']: item['t'] for item in data['items']}
        self.assertEqual(by_mid['601'], '签到成功')
        self.assertEqual(by_mid['602'], '打卡完成')
        self.assertEqual(by_mid['603'], '下次可签到时间 08:00')

    async def test_username_navigation_closes_search_overlay_and_login_writes_marker(self):
        await self.page.set_content('''
          <div class="sidebar">
            <div class="sidebar-header">
              <button class="sidebar-close-button" style="display:none">Back</button>
              <input class="input-search-input">
            </div>
            <ul class="chatlist"><li class="chatlist-chat" data-peer-id="-202">Other</li></ul>
            <div class="search-super" style="display:none"></div>
          </div>
          <div class="chat-info"><span class="peer-title" data-peer-id="-999">Old</span></div>
          <div contenteditable="true" class="input-message-input" data-peer-id="-999"></div>
          <script>
            const box = document.querySelector('.input-search-input');
            const list = document.querySelector('ul.chatlist');
            const sup = document.querySelector('.search-super');
            const closeBtn = document.querySelector('.sidebar-close-button');
            closeBtn.onclick = () => {
              sup.style.display = 'none';
              closeBtn.style.display = 'none';
              list.style.display = '';
            };
            box.addEventListener('input', () => {
              list.style.display = 'none';
              sup.style.display = 'block';
              closeBtn.style.display = 'inline-block';
              sup.innerHTML = box.value === '@demo_bot'
                ? '<div class="row" data-peer-id="705" data-username="demo_bot">@demo_bot DemoBot</div>'
                : '';
              const row = sup.querySelector('.row');
              if (row) row.onclick = () => {
                document.querySelector('.peer-title').dataset.peerId = '705';
                document.querySelector('[contenteditable]').dataset.peerId = '705';
              };
            });
          </script>
        ''')
        await self.engine.open_chat('@demo_bot', 'DemoBot')
        self.assertEqual(self.engine._expected_peer, '705')
        self.assertTrue(await self.page.locator('ul.chatlist').is_visible())
        self.assertFalse(await self.page.locator('.search-super').is_visible())

        import web_engine
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(web_engine, 'PROFILES_DIR', Path(directory)):
                eng = WebEngine({'name': 'MarkerAcc'}, {})
                eng.profile.mkdir(parents=True, exist_ok=True)
                eng.page = SimpleNamespace(goto=AsyncMock(return_value=None))
                eng._looks_logged_in_now = AsyncMock(return_value=True)
                self.assertFalse(eng.marker().exists())
                self.assertTrue(await eng.is_logged_in())
                self.assertTrue(eng.marker().is_file())

    async def test_click_button_prefers_exact_label_skips_disabled_and_disarms_observer(self):
        self.engine._expected_peer = '701'
        self.engine._mids_chat = '701'
        now = int(time.time())
        await self.page.set_content('''
          <div class="chat active"><div class="chat-info"><span class="peer-title" data-peer-id="701">Bot</span></div>
          <div contenteditable="true" class="input-message-input" data-peer-id="701"></div>
          <div class="bubbles"><div class="bubbles-inner no-messages"></div></div></div>
        ''')
        boundary = await self.engine.snapshot_incoming()
        await self.page.evaluate(f'''() => {{
            const inner = document.querySelector('.bubbles-inner');
            inner.classList.remove('no-messages');
            inner.innerHTML = `
              <div class="bubble is-in" data-mid="30" data-peer-id="701" data-timestamp="{now}">
                <span class="message">请选择</span>
                <div class="reply-markup">
                  <button class="reply-markup-button" disabled id="b-disabled">签到</button>
                  <button class="reply-markup-button" id="b-sub">签到排行</button>
                  <button class="reply-markup-button" id="b-exact">签到</button>
                </div>
              </div>
            `;
            window.clickedIds = [];
            for (const id of ['b-disabled', 'b-sub', 'b-exact']) {{
              document.getElementById(id).onclick = () => {{
                window.clickedIds.push(id);
                if (id === 'b-exact') {{
                  const t = document.createElement('div');
                  t.className = 'toast';
                  t.style.height = '24px';
                  t.textContent = '签到成功 +5';
                  document.body.append(t);
                }}
              }};
            }}
        }}''')
        self.engine._active_mids = {'29'}
        self.assertTrue(await self.engine.click_button('签到', timeout=2))
        self.assertEqual(await self.page.evaluate('window.clickedIds'), ['b-exact'])
        self.assertTrue(await self.page.evaluate('Boolean(window.__checkinPopupCapture?.observer)'))
        self.engine.send_started_monotonic = time.monotonic() - 1.0  # Expired budget still reads captured toast on first read
        found = await self.engine.watch_new_incoming(
            boundary, 0.1, 'reply_only', idle_after=0.05,
            sent_mids=['29', '30'], check_popup=True, watch_button_mid='30',
        )
        self.assertEqual(found, ['签到成功 +5'])
        self.assertIsNone(await self.page.evaluate('window.__checkinPopupCapture?.observer'))

    async def test_scroll_chat_bottom_settles_on_cleared_chat_and_stale_go_down_and_covered_button(self):
        self.engine._expected_peer = '-101'
        # 1) Cleared chat with date separator only (no data-mid bubbles, no .no-messages)
        await self.page.set_content('''
          <div class="chat tabs-tab active">
            <div class="chat-info"><span class="peer-title" data-peer-id="-101">Cleared</span></div>
            <div class="bubbles"><div class="bubbles-scrollable" style="height:200px;overflow:auto">
              <div class="bubbles-inner"><div class="service-msg">今天</div></div>
            </div></div>
          </div>
        ''')
        started = time.monotonic()
        await self.engine._scroll_chat_bottom()
        self.assertLess(time.monotonic() - started, 3.0)

        # 2) Stale .is-go-down-visible class at bottom without clickable button
        await self.page.set_content('''
          <div class="chat tabs-tab active is-go-down-visible">
            <div class="chat-info"><span class="peer-title" data-peer-id="-101">StaleClass</span></div>
            <div class="bubbles"><div class="bubbles-scrollable" style="height:200px;overflow:auto">
              <div class="bubbles-inner"><div class="bubble is-in" data-mid="100" data-peer-id="-101" data-timestamp="9999999999"><div class="message">ok</div></div></div>
            </div></div>
          </div>
        ''')
        started = time.monotonic()
        await self.engine._scroll_chat_bottom()
        self.assertLess(time.monotonic() - started, 3.0)

        # 3) Covered button.bubbles-go-down triggers forceClick after 1.2s
        await self.page.set_content('''
          <div class="chat tabs-tab active is-go-down-visible">
            <div class="chat-info"><span class="peer-title" data-peer-id="-101">Covered</span></div>
            <div class="bubbles"><div class="bubbles-scrollable" style="height:200px;overflow:auto">
              <div class="bubbles-inner"></div>
            </div></div>
            <button class="bubbles-go-down" id="jump" style="position:fixed;right:20px;bottom:20px;width:44px;height:44px">5</button>
          </div>
          <div class="toast" style="position:fixed;right:20px;bottom:20px;width:44px;height:44px;z-index:99">遮挡</div>
          <script>
            document.getElementById('jump').onclick = () => {
              const chat = document.querySelector('.chat.active');
              chat.classList.remove('is-go-down-visible');
              document.getElementById('jump').remove();
              chat.querySelector('.bubbles-inner').innerHTML =
                '<div class="bubble is-in" data-mid="200" data-peer-id="-101" data-timestamp="' + Math.floor(Date.now()/1000) + '"><div class="message">latest</div></div>';
            };
          </script>
        ''')
        started = time.monotonic()
        boundary = await self.engine.snapshot_incoming()
        self.assertLess(time.monotonic() - started, 3.5)
        self.assertIn('200', boundary['seen'])

    async def test_current_user_peer_cooldown_and_ensure_login_warmup(self):
        # Missing sidebar toggle triggers 30s cooldown instead of repeated DOM probing
        self.assertIsNone(await self.engine.current_user_peer())
        first_checked = self.engine._self_peer_checked_at
        self.assertIsNotNone(first_checked)
        await self.page.evaluate('''()=>{
            const toggle=document.createElement('button');toggle.className='sidebar-tools-button';toggle.setAttribute('aria-expanded','false');
            const menu=document.createElement('div');menu.setAttribute('role','menu');menu.hidden=true;
            menu.innerHTML='<div class="avatar active" data-peer-id="777">Current</div>';
            toggle.onclick=()=>{menu.hidden=false;toggle.setAttribute('aria-expanded','true')};
            document.addEventListener('keydown',e=>{if(e.key==='Escape'){menu.hidden=true;toggle.setAttribute('aria-expanded','false')}});
            document.body.append(toggle,menu);
        }''')
        # Still inside cooldown -> returns None without probing menu
        self.assertIsNone(await self.engine.current_user_peer())
        self.assertEqual(self.engine._self_peer_checked_at, first_checked)

        # ensure_login pre-warms _self_peer on a fresh engine
        self.engine._self_peer_checked_at = None
        self.engine._login_verified = False
        self.engine.is_logged_in = AsyncMock(return_value=True)
        await self.engine.ensure_login()
        self.assertEqual(self.engine._self_peer, '777')

    async def test_existing_button_diag_distinguishes_exact_unsafe_from_historical_matches(self):
        now = int(time.time())
        old = now - 86400
        await self.page.set_content(f'''
          <div class="chat active">
            <div class="chat-info"><span class="peer-title" data-peer-id="701">Bot</span></div>
            <div class="bubbles"><div class="bubbles-inner">
              <div class="bubble is-in" data-mid="10" data-peer-id="701" data-timestamp="{old}">
                <div class="reply-markup"><button class="reply-markup-button">签到</button></div>
              </div>
              <div class="bubble is-in" data-mid="20" data-peer-id="701" data-timestamp="{now}">
                <div class="reply-markup"><button class="reply-markup-button"><span class="reply-markup-button-icon">↗</span>签到</button></div>
              </div>
              <div class="bubble is-in" data-mid="21" data-peer-id="701" data-timestamp="{now}">
                <div class="reply-markup"><button class="reply-markup-button">每日签到排行</button></div>
              </div>
            </div></div>
          </div>
        ''')
        diag = await self.page.evaluate(self.engine._EXISTING_BUTTON_DIAG_JS, {
            'peer': '701', 'mid': None, 'label': '签到', 'earliest': now - 60, 'selectors': '.reply-markup-button',
        })
        self.assertFalse(diag['duplicateSafe'])
        self.assertEqual(diag['unsafeCount'], 1)

    async def test_detect_send_restriction_distinguishes_healthy_hidden_text_frozen_and_errors(self):
        from web_engine import AccountFrozenError, ChatRestrictedError
        # 1) Healthy TipTap composer with hidden i18n strings inside .chat-input-control must NOT false-positive
        await self.page.set_content('''
          <div class="chat active">
            <div class="chat-info"><span class="peer-title" data-peer-id="-101">Healthy</span></div>
            <div class="chat-input-container">
              <div contenteditable="true" data-peer-id="-101" class="tiptap input-message-input ProseMirror" data-chat-input-editor="tiptap"></div>
              <div class="chat-input-control">
                <span hidden>开始取消屏蔽加入静音您的账号已被冻结</span>
              </div>
            </div>
            <div class="bubbles"><div class="bubbles-inner"></div></div>
          </div>
        ''')
        self.assertIsNone(await self.engine.detect_send_restriction(since_ts=time.time() - 5, check_popups=True))

        # 2) Frozen composer (.chat-input-container.is-centering + contenteditable="false") immediately fails fast in open_chat
        await self.page.set_content('''
          <div class="chat active">
            <div class="chat-info"><span class="peer-title" data-peer-id="-101">FrozenGroup</span></div>
            <div class="chat-input-container is-centering">
              <div contenteditable="false" data-peer-id="-101" class="tiptap input-message-input"></div>
              <div class="chat-input-control">
                <span>您的账号已被冻结</span><span style="display:none">其他隐藏词</span>
              </div>
            </div>
            <div class="bubbles"><div class="bubbles-inner"></div></div>
          </div>
        ''')
        self.engine.page.reload = AsyncMock()
        with self.assertRaisesRegex(AccountFrozenError, '冻结'):
            await self.engine.open_chat('-101', title='FrozenGroup', require_composer=True)
        self.engine.page.reload.assert_not_awaited()

        # 3) Muted/restricted chat throws ChatRestrictedError immediately when composer is required
        await self.page.set_content('''
          <div class="chat active">
            <div class="chat-info"><span class="peer-title" data-peer-id="-101">MutedGroup</span></div>
            <div class="chat-input-container is-centering">
              <div contenteditable="false" data-peer-id="-101" class="tiptap input-message-input"></div>
              <div class="chat-input-control"><span>管理员已开启全员禁言</span></div>
            </div>
            <div class="bubbles"><div class="bubbles-inner"></div></div>
          </div>
        ''')
        with self.assertRaisesRegex(ChatRestrictedError, '禁言'):
            await self.engine.open_chat('-101', title='MutedGroup', require_composer=True)

        # 4) Old is-error bubbles ignored; new is-error bubble and FloodWait toast detected
        now = int(time.time())
        await self.page.set_content(f'''
          <div class="chat active">
            <div class="chat-info"><span class="peer-title" data-peer-id="-101">Active</span></div>
            <div contenteditable="true" data-peer-id="-101" class="tiptap input-message-input"></div>
            <div class="bubbles"><div class="bubbles-inner">
              <div class="bubble is-out is-error" data-peer-id="-101" data-mid="10" data-timestamp="{now - 3600}"><div class="message">old err</div></div>
            </div></div>
          </div>
        ''')
        self.assertIsNone(await self.engine.detect_send_restriction(since_ts=now, check_popups=True))

        await self.page.evaluate(f'''() => {{
            const b = document.createElement('div');
            b.className = 'bubble is-out is-error';
            b.dataset.peerId = '-101';
            b.dataset.mid = '55';
            b.dataset.timestamp = '{now}';
            b.innerHTML = '<div class="message">blocked</div>';
            document.querySelector('.bubbles-inner').append(b);
        }}''')
        err = await self.engine.detect_send_restriction(since_ts=now, check_popups=False)
        self.assertEqual(err['kind'], 'send_error')

        await self.page.evaluate('''() => {
            document.querySelector('[data-mid="55"]').remove();
            const toast = document.createElement('div');
            toast.className = 'toast';
            toast.textContent = 'Too Many Requests: FLOOD_WAIT_60';
            document.body.append(toast);
        }''')
        popup_err = await self.engine.detect_send_restriction(since_ts=now, check_popups=True)
        self.assertEqual(popup_err['kind'], 'flood_or_restricted')
        self.assertEqual(popup_err['subkind'], 'official_flood')
        self.assertTrue(popup_err['official_risk'])
        self.assertEqual(popup_err['wait_seconds'], 60)
        self.assertIn('FLOOD_WAIT_60', popup_err['reason'])

        # 5) Visible slow-mode countdown in .chat-input triggers pre-send block (since_ts=None)
        #    while post-send checks (since_ts set) do not confuse newly-triggered countdowns with send errors.
        await self.page.set_content('''
          <div class="chat active">
            <div class="chat-info"><span class="peer-title" data-peer-id="-101">SlowGroup</span></div>
            <div class="chat-input">
              <div class="chat-input-container">
                <div contenteditable="true" data-peer-id="-101" class="tiptap input-message-input"></div>
                <span class="slow-mode-counter">04:58</span>
              </div>
            </div>
            <div class="bubbles"><div class="bubbles-inner"></div></div>
          </div>
        ''')
        slow = await self.engine.detect_send_restriction(check_popups=True)
        self.assertEqual(slow['kind'], 'slow_mode')
        self.assertEqual(slow['subkind'], 'slow_mode')
        self.assertFalse(slow['official_risk'])
        self.assertEqual(slow['wait_seconds'], 298)
        self.assertIn('04:58', slow['reason'])
        self.assertIsNone(await self.engine.detect_send_restriction(since_ts=now, check_popups=True))

    async def test_slash_command_autocomplete_swallowing_enter_dispatches_once_via_send_button(self):
        self.engine._expected_peer = self.engine._mids_chat = '701'
        now = int(time.time())
        await self.page.set_content(f'''
          <div class="chat active">
            <div class="chat-info"><span class="peer-title" data-peer-id="701">Bot</span></div>
            <div class="bubbles"><div class="bubbles-scrollable"><div class="bubbles-inner">
              <div class="bubble is-in" data-mid="100" data-peer-id="701" data-timestamp="{now - 60}"><span class="message">hi</span></div>
            </div></div></div>
            <div class="chat-input">
              <div class="autocomplete-helper commands-helper"><div>/checkin</div></div>
              <div class="chat-input-container">
                <div contenteditable="true" class="input-message-input" data-peer-id="701"></div>
              </div>
              <button type="button" class="btn-send record" aria-label="Voice">Mic</button>
              <button type="button" class="btn-send send" aria-label="Send">Send</button>
            </div>
          </div>
          <script>
            window.micClicked = 0;
            window.sendClicked = 0;
            window.enterCount = 0;
            document.querySelector('.btn-send.record').onclick = () => {{ window.micClicked++; }};
            const composer = document.querySelector('[contenteditable]');
            composer.addEventListener('keydown', e => {{
              if (e.key === 'Enter') {{
                // Simulate Telegram Web K slash-command autocomplete intercepting Enter without sending.
                e.preventDefault();
                window.enterCount++;
              }}
            }});
            document.querySelector('.btn-send.send').onclick = () => {{
              window.sendClicked++;
              const txt = composer.textContent.trim();
              if (!txt) return;
              composer.textContent = '';
              const b = document.createElement('div');
              b.className = 'bubble is-out';
              b.dataset.mid = String(990 + window.sendClicked);
              b.dataset.peerId = '701';
              b.dataset.timestamp = String(Math.floor(Date.now() / 1000));
              b.innerHTML = `<span class="message">${{txt}}</span>`;
              document.querySelector('.bubbles-inner').append(b);
            }};
          </script>
        ''')
        await self.engine.snapshot_incoming()
        await self.engine.send_text('/checkin')
        self.assertEqual(await self.page.evaluate('window.micClicked'), 0)
        self.assertEqual(await self.page.evaluate('window.sendClicked'), 1)
        self.assertEqual(await self.page.locator('.bubble.is-out').count(), 1)
        self.assertIn('991', self.engine.last_sent_mids)

    async def test_delayed_send_button_recovers_after_autocomplete_eats_enter(self):
        self.engine._expected_peer = self.engine._mids_chat = '701'
        now = int(time.time())
        await self.page.set_content(f'''
          <div class="chat active">
            <div class="chat-info"><span class="peer-title" data-peer-id="701">Bot</span></div>
            <div class="bubbles"><div class="bubbles-scrollable"><div class="bubbles-inner">
              <div class="bubble is-in" data-mid="100" data-peer-id="701" data-timestamp="{now - 60}"><span class="message">hi</span></div>
            </div></div></div>
            <div class="chat-input">
              <div contenteditable="true" class="input-message-input" data-peer-id="701"></div>
              <button type="button" class="btn-send record">Mic</button>
            </div>
          </div>
          <script>
            window.sendClicked = 0;
            const composer = document.querySelector('[contenteditable]');
            const btn = document.querySelector('.btn-send');
            composer.addEventListener('input', () => {{
              // Simulate async Web K toggle from .record -> .send slightly after typing starts.
              setTimeout(() => {{
                btn.className = 'btn-send send';
                btn.textContent = 'Send';
              }}, 300);
            }});
            composer.addEventListener('keydown', e => {{
              if (e.key === 'Enter') e.preventDefault();
            }});
            btn.addEventListener('click', () => {{
              if (!btn.classList.contains('send')) return;
              window.sendClicked++;
              const txt = composer.textContent.trim();
              composer.textContent = '';
              const b = document.createElement('div');
              b.className = 'bubble is-out';
              b.dataset.mid = '995';
              b.dataset.peerId = '701';
              b.dataset.timestamp = String(Math.floor(Date.now() / 1000));
              b.innerHTML = `<span class="message">${{txt}}</span>`;
              document.querySelector('.bubbles-inner').append(b);
            }});
          </script>
        ''')
        await self.engine.snapshot_incoming()
        await self.engine.send_text('/checkin')
        self.assertEqual(await self.page.evaluate('window.sendClicked'), 1)
        self.assertEqual(await self.page.locator('.bubble.is-out').count(), 1)
        self.assertIn('995', self.engine.last_sent_mids)

    async def test_failed_precheck_in_empty_composer_cleans_up_unsent_automation_text(self):
        composer = self.page.locator('[contenteditable]')
        async def abort_before_send():
            raise RuntimeError('destination changed mid-flight')
        self.engine.before_send = abort_before_send
        with self.assertRaisesRegex(RuntimeError, 'destination changed'):
            async with self.engine.preserve_draft():
                await self.engine.send_text('/checkin')
        self.assertEqual((await composer.inner_text()).strip(), '')

    async def test_scroll_chat_bottom_ignores_mention_jump_and_recovers_stale_bottom_class(self):
        self.engine._expected_peer = self.engine._mids_chat = '-100777'
        now = int(time.time())
        await self.page.set_content(f'''
          <div class="chat active is-go-down-visible">
            <div class="chat-info"><span class="peer-title" data-peer-id="-100777">Group</span></div>
            <div class="bubbles">
              <div class="bubbles-scrollable" style="height:120px;overflow:auto">
                <div class="bubbles-inner" style="height:100px">
                  <div class="bubble is-in" data-mid="10" data-peer-id="-100777" data-timestamp="{now}">hi</div>
                </div>
              </div>
              <button type="button" class="bubbles-go-down bubbles-go-down-mention" style="width:32px;height:32px">@</button>
            </div>
            <div class="chat-input">
              <div contenteditable="true" class="input-message-input" data-peer-id="-100777"></div>
            </div>
          </div>
        ''')
        await self.engine._scroll_chat_bottom()
        # Even with a persistent visible non-mention go-down button while already scrolled to bottom,
        # stale_jump_class settles within ~2s instead of timing out at 18s.
        await self.page.evaluate('''() => {
            const btn = document.querySelector('button.bubbles-go-down');
            btn.className = 'bubbles-go-down';
            btn.textContent = 'v';
        }''')
        await self.engine._scroll_chat_bottom()

    async def test_dialog_list_and_search_strip_pua_glyphs_and_click_active_send_btn(self):
        self.engine._expected_peer = self.engine._mids_chat = '888'
        await self.page.set_content('''
          <ul class="chatlist">
            <li class="chatlist-chat" data-peer-id="-100888">
              <span class="peer-title">Demo Group\ueb34</span>
            </li>
          </ul>
          <div class="chat">
            <div class="chat-info"><span class="peer-title" data-peer-id="777">Other</span></div>
            <div class="chat-input">
              <div contenteditable="true" class="input-message-input" data-peer-id="777"></div>
              <button type="button" class="btn-send send" onclick="window.wrongClick=(window.wrongClick||0)+1">Send</button>
            </div>
          </div>
          <div class="chat active">
            <div class="chat-info"><span class="peer-title" data-peer-id="888">Target</span></div>
            <div class="chat-input">
              <div contenteditable="true" class="input-message-input" data-peer-id="888"></div>
              <button type="button" class="btn-send send" onclick="window.rightClick=(window.rightClick||0)+1">Send</button>
            </div>
          </div>
        ''')
        data = await self.page.evaluate(self.engine._DIALOG_LIST_JS, {})
        self.assertEqual(data['items'][0]['title'], 'Demo Group')
        clicked = await self.engine._click_send_button()
        self.assertTrue(clicked)
        self.assertEqual(await self.page.evaluate('window.rightClick || 0'), 1)
        self.assertEqual(await self.page.evaluate('window.wrongClick || 0'), 0)

    async def test_pinned_message_peer_title_and_pua_do_not_corrupt_topic_check(self):
        self.engine._expected_peer = '-100201'
        self.engine._expected_topic = '交流大厅'
        self.engine._expected_topic_id = '31'
        self.engine._mids_chat = '-100201'
        await self.page.set_content('''
          <div class="chat active">
            <div class="topbar">
              <div class="chat-info"><span class="peer-title" data-peer-id="-100201" data-thread-id="31">交流大厅\ue105</span></div>
              <div class="pinned-container">
                <div class="pinned-message">
                  <span class="peer-title" data-peer-id="-100201" data-thread-id="99">置顶公告话题</span>
                  <div class="pinned-message-subtitle">pinned text</div>
                </div>
              </div>
            </div>
            <div class="bubbles"><div class="bubbles-inner"></div></div>
            <div class="chat-input"><div contenteditable="true" class="input-message-input" data-peer-id="-100201"></div></div>
          </div>
        ''')
        info = await self.engine.opened_chat_info()
        self.assertEqual(info['title'], '交流大厅')
        self.assertEqual(info['topic_id'], '31')
        await self.engine.assert_destination(require_composer=True)

    async def test_enter_topic_waits_for_async_rendered_topic_rows(self):
        self.engine._expected_peer = '-100201'
        self.engine._configured_topic_id = '31'
        self.engine._require_composer = True
        await self.page.set_content('''
          <div class="topics-slider">
            <div class="topics-container tabs-tab active" style="width:320px;height:240px;overflow:auto">
              <div class="sidebar-header"><span class="peer-title" data-peer-id="-100201">匿名论坛群</span></div>
              <div class="scrollable scrollable-y" style="height:200px;overflow:auto"></div>
            </div>
          </div>
          <script>
            window.topicClicks = [];
            setTimeout(() => {
              const sc = document.querySelector('.topics-container .scrollable-y');
              const row = document.createElement('a');
              row.className = 'chatlist-chat rp';
              row.dataset.peerId = '-100201';
              row.dataset.threadId = '31';
              row.style.display = 'block';
              row.style.height = '48px';
              row.innerHTML = '<div class="row-title"><span class="peer-title">日常交流区\ue102</span></div>';
              row.onclick = () => {
                window.topicClicks.push('31');
                document.querySelector('.topics-slider').remove();
                const chat = document.createElement('div');
                chat.className = 'chat active';
                chat.innerHTML = '<div class="chat-info"><span class="peer-title" data-peer-id="-100201" data-thread-id="31">日常交流区</span></div><div class="chat-input"><div contenteditable="true" class="input-message-input" data-peer-id="-100201"></div></div>';
                document.body.append(chat);
              };
              sc.append(row);
            }, 220);
          </script>
        ''')
        self.assertTrue(await self.engine._enter_topic('日常交流区'))
        self.assertEqual(await self.page.evaluate('window.topicClicks'), ['31'])

    async def test_scroll_chat_bottom_ignores_media_attachment_preloaders(self):
        self.engine._expected_peer = self.engine._mids_chat = '-100778'
        now = int(time.time())
        await self.page.set_content(f'''
          <div class="chat active">
            <div class="chat-info"><span class="peer-title" data-peer-id="-100778">BusyGroup</span></div>
            <div class="bubbles">
              <div class="bubbles-scrollable" style="height:120px;overflow:auto">
                <div class="bubbles-inner" style="height:100px">
                  <div class="bubble is-in" data-mid="11" data-peer-id="-100778" data-timestamp="{now}">
                    <div class="attachment"><div class="preloader-container" style="width:32px;height:32px">loading</div></div>
                  </div>
                </div>
              </div>
            </div>
            <div class="chat-input"><div contenteditable="true" class="input-message-input" data-peer-id="-100778"></div></div>
          </div>
        ''')
        start = time.monotonic()
        await self.engine._scroll_chat_bottom()
        self.assertLess(time.monotonic() - start, 2.0)

    async def test_delete_own_message_eight_locks_positive_and_negative(self):
        self.engine._expected_peer = self.engine._mids_chat = '-100301'
        now = int(time.time())
        await self.page.set_content(f'''
          <div class="chat active">
            <div class="topbar"><div class="chat-info"><span class="peer-title" data-peer-id="-100301">SafeGroup</span></div></div>
            <div class="bubbles"><div class="bubbles-scrollable" style="height:300px;overflow:auto"><div class="bubbles-inner">
              <div class="bubble is-in" data-mid="880" data-peer-id="-100301" data-timestamp="{now}"><div class="bubble-content"><span class="message">别人的消息<span class="time">12:00</span></span></div></div>
              <div class="bubble is-out" data-mid="881" data-peer-id="-100301" data-timestamp="{now}"><div class="bubble-content"><span class="message">晚上买点水果吃<span class="time">12:01</span></span></div></div>
              <div class="bubble is-out" data-mid="882" data-peer-id="-100301" data-timestamp="{now}"><div class="bubble-content"><span class="message">原文不一样了<span class="time">12:02</span></span></div></div>
              <div class="bubble is-out" data-mid="883" data-peer-id="-100301" data-timestamp="{now}"><div class="bubble-content"><div class="attachment">photo</div><span class="message">附带图片消息<span class="time">12:03</span></span></div></div>
              <div class="bubble is-out" data-mid="884" data-peer-id="-100301" data-timestamp="{now}"><div class="bubble-content"><span class="message">触发群管弹窗检查<span class="time">12:04</span></span></div></div>
              <div class="bubble is-out" data-mid="885" data-peer-id="-100301" data-timestamp="{now}"><div class="bubble-content"><span class="message">☀&#xfe0f;早安&#xfe0e;<span class="time">12:05</span></span></div></div>
            </div></div></div>
            <div class="chat-input"><div contenteditable="true" class="input-message-input" data-peer-id="-100301"></div></div>
          </div>
          <script>
            window.deletedRecords = [];
            const escClose = e => {{
              if (e.key === 'Escape') {{
                document.querySelectorAll('.btn-menu,.popup').forEach(el => el.remove());
                document.querySelectorAll('.bubble.menu-open').forEach(el => el.classList.remove('menu-open'));
              }}
            }};
            document.addEventListener('keydown', escClose);
            document.querySelectorAll('.bubble').forEach(bubble => {{
              bubble.addEventListener('contextmenu', e => {{
                e.preventDefault();
                document.querySelectorAll('.btn-menu,.popup').forEach(el => el.remove());
                document.querySelectorAll('.bubble.menu-open').forEach(el => el.classList.remove('menu-open'));
                bubble.classList.add('menu-open');
                const menu = document.createElement('div');
                menu.className = 'btn-menu contextmenu active';
                menu.innerHTML = '<button type="button" class="btn-menu-item danger"><span class="tgico-delete"></span>Delete</button>';
                menu.querySelector('button').onclick = () => {{
                  menu.remove();
                  bubble.classList.remove('menu-open');
                  const mid = bubble.dataset.mid;
                  const popup = document.createElement('div');
                  if (mid === '884') {{
                    popup.className = 'popup popup-peer popup-delete-chat popup-delete-megagroup-messages active';
                    popup.innerHTML = '<p>管理员删除确认</p><div class="popup-buttons"><button type="button" class="popup-button btn danger">Delete</button></div>';
                  }} else {{
                    popup.className = 'popup popup-peer popup-delete-chat active';
                    popup.innerHTML = '<p>Delete selected message?</p><label class="checkbox-field popup-peer-checkbox-row"><input type="checkbox"><span>为所有人删除</span></label><div class="popup-buttons"><button type="button" class="popup-button btn danger">Delete</button></div>';
                  }}
                  popup.querySelector('.popup-button.danger').onclick = () => {{
                    const cb = popup.querySelector('input[type="checkbox"]');
                    window.deletedRecords.push({{mid, checkedAll: cb ? cb.checked : null}});
                    popup.remove();
                    bubble.remove();
                  }};
                  document.body.append(popup);
                }};
                document.body.append(menu);
              }});
            }});
          </script>
        ''')

        # 1) Negative: temp mid rejected immediately
        r_temp = await self.engine.delete_own_message('881.1', '晚上买点水果吃', sent_ts=now)
        self.assertFalse(r_temp['ok'])
        self.assertEqual(r_temp['status'], 'skipped_mismatch')

        # 2) Negative: incoming message (.is-in) blocked
        r_in = await self.engine.delete_own_message('880', '别人的消息', sent_ts=now)
        self.assertFalse(r_in['ok'])
        self.assertEqual(r_in['status'], 'skipped_mismatch')
        self.assertEqual(await self.page.locator('[data-mid="880"]').count(), 1)

        # 3) Negative: text mismatch blocked even by 1 char
        r_diff = await self.engine.delete_own_message('882', '原文完全一致', sent_ts=now)
        self.assertFalse(r_diff['ok'])
        self.assertEqual(r_diff['status'], 'skipped_mismatch')
        self.assertEqual(await self.page.locator('[data-mid="882"]').count(), 1)

        # 4) Negative: media attachment bubble blocked
        r_att = await self.engine.delete_own_message('883', '附带图片消息', sent_ts=now)
        self.assertFalse(r_att['ok'])
        self.assertEqual(r_att['status'], 'skipped_mismatch')
        self.assertEqual(await self.page.locator('[data-mid="883"]').count(), 1)

        # 5) Negative: megagroup admin delete popup aborted and closed cleanly
        r_mega = await self.engine.delete_own_message('884', '触发群管弹窗检查', sent_ts=now)
        self.assertFalse(r_mega['ok'])
        self.assertEqual(r_mega['status'], 'skipped_mismatch')
        self.assertEqual(await self.page.locator('[data-mid="884"]').count(), 1)

        # 6) Negative: missing mid reports already_gone without touching neighbors
        r_missing = await self.engine.delete_own_message('999', '不存在的消息', sent_ts=now)
        self.assertTrue(r_missing['ok'])
        self.assertEqual(r_missing['status'], 'already_gone')

        # 7) Positive: exact mid + .is-out + matching text deletes and ticks DeleteForAll checkbox
        r_ok = await self.engine.delete_own_message('881', '晚上买点水果吃', sent_ts=now)
        self.assertTrue(r_ok['ok'])
        self.assertEqual(r_ok['status'], 'deleted')
        self.assertEqual(await self.page.locator('[data-mid="881"]').count(), 0)
        self.assertEqual(await self.page.evaluate('window.deletedRecords'), [{'mid': '881', 'checkedAll': True}])
        # Adjacent bubbles remain completely intact (880, 882, 883, 884, 885)
        self.assertEqual(await self.page.locator('.bubble').count(), 5)

        # 8) Variation selectors (\uFE0E/\uFE0F) normalize identically during text verification
        r_vs = await self.engine.delete_own_message('885', '☀早安', sent_ts=now)
        self.assertTrue(r_vs['ok'])
        self.assertEqual(r_vs['status'], 'deleted')
        self.assertEqual(await self.page.locator('[data-mid="885"]').count(), 0)

    async def test_send_text_fast_fails_on_is_error_bubble_with_sent_false(self):
        self.engine._expected_peer = self.engine._mids_chat = '-100302'
        self.engine.last_sent_mids.clear()
        await self.page.set_content('''
          <div class="chat active">
            <div class="chat-info"><span class="peer-title" data-peer-id="-100302">ErrGroup</span></div>
            <div class="bubbles"><div class="bubbles-inner no-messages"></div></div>
            <div class="chat-input">
              <div class="chat-input-container">
                <div contenteditable="true" class="input-message-input" data-peer-id="-100302"></div>
              </div>
              <button type="button" class="btn-send send" aria-label="Send">Send</button>
            </div>
          </div>
          <script>
            const composer = document.querySelector('[contenteditable]');
            document.querySelector('.btn-send.send').onclick = () => {
              const txt = composer.textContent.trim();
              if (!txt) return;
              composer.textContent = '';
              const b = document.createElement('div');
              b.className = 'bubble is-out is-sending';
              b.dataset.mid = '-100302.001';
              b.dataset.peerId = '-100302';
              b.dataset.timestamp = String(Math.floor(Date.now() / 1000));
              b.innerHTML = `<span class="message">${txt}</span>`;
              document.querySelector('.bubbles-inner').append(b);
              setTimeout(() => {
                b.classList.add('is-error');
                const toast = document.createElement('div');
                toast.className = 'toast';
                toast.textContent = 'FLOOD_WAIT_10';
                document.body.append(toast);
              }, 120);
            };
          </script>
        ''')
        await self.engine.snapshot_incoming()
        started = time.monotonic()
        with self.assertRaises(RuntimeError) as ctx:
            await self.engine.send_text('hi')
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 5.0)
        self.assertIs(getattr(ctx.exception, 'sent', None), False)
        self.assertIs(getattr(ctx.exception, 'uncertain', None), False)
        self.assertNotIn('-100302.001', self.engine.last_sent_mids)
        self.assertIn('FLOOD_WAIT_10', str(ctx.exception))

    async def test_send_text_and_preserve_draft_dismiss_leftover_btn_menu_overlay(self):
        self.engine._expected_peer = self.engine._mids_chat = '-100303'
        self.engine.last_sent_mids.clear()
        await self.page.set_content('''
          <div class="chat active">
            <div class="chat-info"><span class="peer-title" data-peer-id="-100303">OverlayGroup</span></div>
            <div class="bubbles"><div class="bubbles-inner no-messages"></div></div>
            <div class="chat-input">
              <div class="chat-input-container">
                <div contenteditable="true" class="input-message-input" data-peer-id="-100303">原有草稿内容</div>
              </div>
              <button type="button" class="btn-send send" aria-label="Send">Send</button>
            </div>
          </div>
          <div class="btn-menu-overlay" style="position:fixed;inset:0;z-index:999"></div>
          <div class="btn-menu contextmenu active" style="position:fixed;top:20px;left:20px;z-index:1000">
            <button type="button" class="btn-menu-item danger" onclick="window.dangerClicked=true">Delete All</button>
          </div>
          <script>
            window.dangerClicked = false;
            window.sentPayloads = [];
            document.addEventListener('keydown', e => {
              if (e.key === 'Escape') {
                document.querySelectorAll('.btn-menu, .btn-menu-overlay').forEach(el => el.remove());
              }
            });
            const composer = document.querySelector('[contenteditable]');
            document.querySelector('.btn-send.send').onclick = () => {
              const txt = composer.innerText.trim();
              if (!txt) return;
              window.sentPayloads.push(txt);
              composer.innerText = '';
              const b = document.createElement('div');
              b.className = 'bubble is-out';
              b.dataset.mid = '910';
              b.dataset.peerId = '-100303';
              b.dataset.timestamp = String(Math.floor(Date.now() / 1000));
              b.innerHTML = `<span class="message">${txt}</span>`;
              document.querySelector('.bubbles-inner').append(b);
            };
          </script>
        ''')
        await self.engine.snapshot_incoming()
        started = time.monotonic()
        async with self.engine.preserve_draft():
            # Overlay blocking before preserve_draft was dismissed without clicking .danger
            self.assertEqual(await self.page.locator('.btn-menu-overlay:visible').count(), 0)
            self.assertFalse(await self.page.evaluate('window.dangerClicked'))
            # Simulate a leftover contextmenu overlay reappearing right before send_text
            await self.page.evaluate('''() => {
                const ov = document.createElement('div');
                ov.className = 'btn-menu-overlay';
                ov.style.cssText = 'position:fixed;inset:0;z-index:999';
                document.body.append(ov);
            }''')
            await self.engine.send_text('测试防遮罩发言')
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 6.0)
        self.assertIsNone(self.engine.last_draft_warning)
        self.assertEqual(await self.page.evaluate('window.sentPayloads'), ['测试防遮罩发言'])
        self.assertEqual(await self.page.evaluate('document.querySelector("[contenteditable]").innerText.trim()'), '原有草稿内容')
        self.assertFalse(await self.page.evaluate('window.dangerClicked'))
        self.assertEqual(await self.page.locator('.btn-menu-overlay:visible').count(), 0)

    async def test_delete_own_message_cleans_overlay_on_error_and_falls_back_when_click_times_out(self):
        self.engine._expected_peer = self.engine._mids_chat = '-100304'
        now = int(time.time())
        await self.page.set_content(f'''
          <div class="chat active">
            <div class="topbar"><div class="chat-info"><span class="peer-title" data-peer-id="-100304">OverlayDelGroup</span></div></div>
            <div class="bubbles"><div class="bubbles-inner">
              <div class="bubble is-out" data-mid="891" data-peer-id="-100304" data-timestamp="{now}"><div class="bubble-content"><span class="message">多删除项中止<span class="time">12:01</span></span></div></div>
              <div class="bubble is-out" data-mid="892" data-peer-id="-100304" data-timestamp="{now}"><div class="bubble-content"><span class="message">抖动兜底删除<span class="time">12:02</span></span></div></div>
            </div></div>
            <div class="chat-input"><div contenteditable="true" class="input-message-input" data-peer-id="-100304"></div></div>
          </div>
          <script>
            window.deletedMids = [];
            document.querySelectorAll('.bubble').forEach(bubble => {{
              bubble.addEventListener('contextmenu', e => {{
                e.preventDefault();
                bubble.classList.add('menu-open');
                const ov = document.createElement('div');
                ov.className = 'btn-menu-overlay';
                ov.style.cssText = 'position:fixed;inset:0;z-index:999';
                ov.onclick = () => {{
                  ov.remove();
                  document.querySelectorAll('.btn-menu').forEach(m => m.remove());
                  bubble.classList.remove('menu-open');
                }};
                const menu = document.createElement('div');
                menu.className = 'btn-menu contextmenu active';
                if (bubble.dataset.mid === '891') {{
                  // Deliberately render 2 Delete buttons to fail uniqueness lock without pressing Escape handler
                  menu.innerHTML = '<button type="button" class="btn-menu-item danger">Delete</button><button type="button" class="btn-menu-item danger">Delete</button>';
                }} else {{
                  menu.innerHTML = '<button type="button" class="btn-menu-item danger"><span class="tgico-delete"></span>Delete</button>';
                  menu.querySelector('button').onclick = () => {{
                    ov.remove();
                    menu.remove();
                    bubble.classList.remove('menu-open');
                    const popup = document.createElement('div');
                    popup.className = 'popup popup-peer popup-delete-chat active';
                    popup.innerHTML = '<p>Delete selected message?</p><div class="popup-buttons"><button type="button" class="popup-button btn danger">Delete</button></div>';
                    popup.querySelector('.popup-button.danger').onclick = () => {{
                      window.deletedMids.push(bubble.dataset.mid);
                      popup.remove();
                      bubble.remove();
                    }};
                    document.body.append(popup);
                  }};
                }}
                document.body.append(ov, menu);
              }});
            }});
          </script>
        ''')
        # 1) Aborting delete_own_message must dismiss .btn-menu-overlay in finally even if Escape doesn't remove it
        r_abort = await self.engine.delete_own_message('891', '多删除项中止', sent_ts=now)
        self.assertFalse(r_abort['ok'])
        self.assertEqual(r_abort['status'], 'skipped_mismatch')
        self.assertEqual(await self.page.locator('.btn-menu-overlay:visible').count(), 0)
        self.assertEqual(await self.page.locator('.btn-menu.active:visible').count(), 0)

        # 2) Simulated click stability timeout on ElementHandle falls back safely after recheck
        from playwright.async_api import TimeoutError as PlaywrightTimeoutError
        orig_click = ElementHandle.click

        async def _flaky_click(handle_self, *args, **kwargs):
            cls_name = await handle_self.evaluate('n => n.className || ""')
            if 'btn-menu-item' in cls_name or 'popup-button' in cls_name:
                raise PlaywrightTimeoutError('waiting for element to be stable')
            return await orig_click(handle_self, *args, **kwargs)

        with patch.object(ElementHandle, 'click', new=_flaky_click):
            r_ok = await self.engine.delete_own_message('892', '抖动兜底删除', sent_ts=now)
        self.assertTrue(r_ok['ok'])
        self.assertEqual(r_ok['status'], 'deleted')
        self.assertEqual(await self.page.evaluate('window.deletedMids'), ['892'])
        self.assertEqual(await self.page.locator('.btn-menu-overlay:visible').count(), 0)

    async def test_collect_feedback_history_restores_bottom_view_after_scroll_up(self):
        self.engine._expected_peer = self.engine._mids_chat = '-101'
        cutoff = time.time() - 600
        now = int(time.time())
        await self.page.set_content(f'''
          <div class="chat tabs-tab active">
            <div class="chat-info"><span class="peer-title" data-peer-id="-101">ScrollBack</span></div>
            <div class="bubbles"><div class="bubbles-scrollable" id="sc" style="height:100px;overflow:auto">
              <div class="bubbles-inner" style="height:600px">
                <div class="bubble is-in" data-mid="499" data-peer-id="-101" data-timestamp="{int(cutoff - 10)}"><div class="message">old</div></div>
                <div style="height:480px"></div>
                <div class="bubble is-in" data-mid="510" data-peer-id="-101" data-timestamp="{now}"><div class="message">latest</div></div>
              </div>
            </div></div>
          </div>
          <script>
            const sc = document.getElementById('sc');
            sc.scrollTop = sc.scrollHeight;
          </script>
        ''')
        await self.engine.collect_feedback_history({'peer': '-101', 'cutoff': cutoff}, seconds=0.5)
        pos = await self.page.evaluate('''() => {
            const sc = document.getElementById('sc');
            return {top: sc.scrollTop, max: sc.scrollHeight - sc.clientHeight};
        }''')
        self.assertGreaterEqual(pos['top'], pos['max'] - 48)

    async def test_scroll_chat_bottom_ignores_exiting_preloader_and_handles_empty_history(self):
        self.engine._expected_peer = '-101'
        now = int(time.time())
        # 1) Preloader animating backwards should not block convergence
        await self.page.set_content(f'''
          <div class="chat tabs-tab active">
            <div class="chat-info"><span class="peer-title" data-peer-id="-101">ExitingLoader</span></div>
            <div class="bubbles scrolled-down">
              <div class="bubbles-scrollable" style="height:200px"><div class="bubbles-inner">
                <div class="bubble is-in" data-mid="501" data-peer-id="-101" data-timestamp="{now}"><div class="message">ok</div></div>
              </div></div>
              <div class="preloader-container is-visible animating backwards" style="width:40px;height:40px"></div>
            </div>
          </div>
        ''')
        started = time.monotonic()
        await self.engine._scroll_chat_bottom()
        self.assertLess(time.monotonic() - started, 2.5)

        # 2) Stuck preloader without unread triggers chatlist row click recovery around 2.5s
        await self.page.set_content('''
          <ul class="chatlist">
            <li class="chatlist-chat" id="row-wake" data-peer-id="-101" style="width:200px;height:40px">
              <span class="user-last-message"></span>
            </li>
          </ul>
          <div class="chat tabs-tab active">
            <div class="chat-info"><span class="peer-title" data-peer-id="-101">WakeGroup</span></div>
            <div class="bubbles">
              <div class="bubbles-scrollable" style="height:200px"><div class="bubbles-inner"></div></div>
              <div class="preloader-container is-visible forwards" id="stuck-loader" style="width:40px;height:40px"></div>
            </div>
          </div>
          <script>
            document.getElementById('row-wake').onclick = () => {
              document.getElementById('stuck-loader').remove();
              document.querySelector('.bubbles-inner').innerHTML =
                '<div class="bubble is-in" data-mid="701" data-peer-id="-101" data-timestamp="' + Math.floor(Date.now()/1000) + '"><div class="message">loaded</div></div>';
            };
          </script>
        ''')
        started = time.monotonic()
        boundary = await self.engine.snapshot_incoming()
        self.assertLess(time.monotonic() - started, 5.0)
        self.assertIn('701', boundary['seen'])

        # 3) Empty-history group with scrolled-down and persistent preloader settles after 4.5s without timing out at 18s
        await self.page.set_content('''
          <ul class="chatlist">
            <li class="chatlist-chat" data-peer-id="-101" style="width:200px;height:40px">
              <span class="user-last-message"></span>
            </li>
          </ul>
          <div class="chat tabs-tab active">
            <div class="chat-info"><span class="peer-title" data-peer-id="-101">EmptyHistory</span></div>
            <div class="bubbles scrolled-down">
              <div class="bubbles-scrollable" style="height:200px"><div class="bubbles-inner"></div></div>
              <div class="preloader-container is-visible forwards" style="width:40px;height:40px"></div>
            </div>
          </div>
        ''')
        started = time.monotonic()
        await self.engine._scroll_chat_bottom()
        elapsed = time.monotonic() - started
        self.assertGreaterEqual(elapsed, 4.3)
        self.assertLess(elapsed, 8.0)

    def test_wait_seconds_parser_and_strict_peer_checks(self):
        import web_engine
        self.assertEqual(web_engine.WebEngine._parse_wait_seconds('30秒后可再次发送'), 30)
        self.assertEqual(web_engine.WebEngine._parse_wait_seconds('Try again in 30s at 14:20'), 30)
        self.assertIsNone(web_engine.WebEngine._parse_wait_seconds('You can send again at 14:20'))
        self.assertEqual(web_engine.WebEngine._parse_wait_seconds('Slowmode enabled. Try again in 2m 30s'), 150)
        self.assertEqual(web_engine.WebEngine._parse_wait_seconds('需要等待 1小时20分'), 4800)
        self.assertEqual(web_engine.WebEngine._parse_wait_seconds('01:30'), 90)
        self.assertTrue(web_engine._is_int_peer('-10012345'))
        self.assertFalse(web_engine._is_int_peer('--123'))
        self.assertFalse(web_engine._is_int_peer('١٢٣'))

    async def test_send_image_rejects_non_image_extension(self):
        bad_file = self.engine.profile / 'payload.txt'
        bad_file.write_text('not an image', encoding='utf-8')
        await self.engine.open_chat('-101', 'DemoGroup')
        with self.assertRaisesRegex(ValueError, '不支持的图片格式'):
            await self.engine.send_image(bad_file, None)

    async def test_v151_ephemeral_quiet_group_reply_supergroup_offset_and_retry_after(self):
        import web_engine
        self.assertEqual(web_engine.WebEngine._parse_wait_seconds('Too Many Requests: retry after 45'), 45)

        # 1) Removed ephemeral command + quiet-mode notice + adjacent reply without data-reply-to-mid
        self.engine._expected_peer = self.engine._mids_chat = '-100123456'
        now = int(time.time())
        await self.page.set_content(f'''
          <div class="chat active">
            <div class="chat-info"><span class="peer-title" data-peer-id="-100123456">Quiet Notice Group</span></div>
            <div contenteditable="true" class="input-message-input" data-peer-id="-100123456"></div>
            <div class="bubbles"><div class="bubbles-inner">
              <div class="bubble is-in" data-mid="4295459601" data-peer-id="-100123456" data-timestamp="{now - 120}"><div class="message">早安</div></div>
            </div></div>
          </div>
        ''')
        boundary = await self.engine.snapshot_incoming('after')
        self.engine._start_send_clock(now)
        self.engine.last_sent_mids.add('4295459610')
        await self.page.evaluate(f'''() => {{
          const inner = document.querySelector('.bubbles-inner');
          const outB = document.createElement('div');
          outB.className = 'bubble is-out';
          outB.setAttribute('data-mid', '4295459610');
          outB.setAttribute('data-peer-id', '-100123456');
          outB.setAttribute('data-timestamp', '{now}');
          outB.innerHTML = '<div class="message">签到</div>';
          inner.append(outB);

          const modB = document.createElement('div');
          modB.className = 'bubble is-in';
          modB.setAttribute('data-mid', '8609308648');
          modB.setAttribute('data-peer-id', '-100123456');
          modB.setAttribute('data-timestamp', '{now}');
          modB.innerHTML = '<div class="message">群组已处于静默模式，因此无法发送消息。您的消息已被删除。</div>';

          const replyB = document.createElement('div');
          replyB.className = 'bubble is-in';
          replyB.setAttribute('data-mid', '4295459611');
          replyB.setAttribute('data-peer-id', '-100123456');
          replyB.setAttribute('data-timestamp', '{now}');
          replyB.innerHTML = '<div class="message">签到成功<br>获得积分 5</div>';
          outB.remove();
          inner.append(modB, replyB);
        }}''')
        found = await self.engine.watch_new_incoming(boundary, 0.8, 'after', idle_after=0.05, sent_mids=['4295459610'])
        self.assertTrue(any('签到成功' in item for item in found), found)
        self.assertEqual(len(self.engine.last_replied), 1)
        self.assertIn('签到成功\n获得积分 5', self.engine.last_replied[0])
        self.assertFalse(any('无法发送消息' in r for r in self.engine.last_replied))

        # 2) Ephemeral incoming bubble removed from DOM preserves text & btns via MutationObserver
        await self.page.evaluate(f'''async () => {{
          const inner = document.querySelector('.bubbles-inner');
          const fastB = document.createElement('div');
          fastB.className = 'bubble is-in';
          fastB.setAttribute('data-mid', '4295459621');
          fastB.setAttribute('data-reply-to-mid', '4295459620');
          fastB.setAttribute('data-peer-id', '-100123456');
          fastB.setAttribute('data-timestamp', '{now + 1}');
          fastB.innerHTML = '<div class="message">闪现打卡成功</div><div class="reply-markup"><button class="reply-markup-button">领取</button></div>';
          inner.append(fastB);
          await new Promise(r => setTimeout(r, 0));
          fastB.remove();
          await new Promise(r => setTimeout(r, 0));
        }}''')
        collected = await self.page.evaluate(self.engine._IN_COLLECT_JS, {'peer': '-100123456', 'reset': False})
        fast_rec = next((it for it in collected['items'] if it['mid'] == '4295459621'), None)
        self.assertIsNotNone(fast_rec)
        self.assertEqual(fast_rec['t'], '闪现打卡成功')
        self.assertEqual(fast_rec['btns'], ['领取'])
        self.assertTrue(fast_rec['removed'])

        # 3) click_existing_button matches supergroup +4294967296 offset mid and topic_id
        self.engine._expected_topic_id = str(4294967296 + 7)
        await self.page.set_content(f'''
          <div class="chat active">
            <div class="chat-info"><span class="peer-title" data-peer-id="-100123456">Forum<span class="topic-name">Daily</span></span></div>
            <div class="bubbles"><div class="bubbles-inner">
              <div class="bubble is-in" data-peer-id="-100123456" data-mid="{4294967296 + 42}" data-timestamp="{now}">
                <div class="message">面板</div>
                <div class="reply-markup"><button class="reply-markup-button" id="sg-btn">点我打卡</button></div>
              </div>
            </div></div>
          </div>
        ''')
        clicked_mid = await self.engine.click_existing_button('点我打卡', 'https://t.me/c/100123456/7/42', 0)
        self.assertEqual(clicked_mid, str(4294967296 + 42))

    async def test_cloud_delete_supergroup_hash_jump_ligature_icon_async_menu_and_unloaded_guard(self):
        self.engine._expected_peer = self.engine._mids_chat = '-100555'
        self.engine._expected_topic_id = ''
        now = int(time.time())
        sg_mid = str(4294967296 + 125)

        # 1) Empty .bubbles-inner before cloud history finishes loading must NOT report already_gone
        await self.page.set_content('''
          <div class="chat active">
            <div class="topbar"><div class="chat-info"><span class="peer-title" data-peer-id="-100555">CloudSupergroup</span></div></div>
            <div class="bubbles"><div class="bubbles-scrollable" style="height:300px;overflow:auto"><div class="bubbles-inner"></div></div></div>
            <div class="chat-input"><div contenteditable="true" class="input-message-input" data-peer-id="-100555"></div></div>
          </div>
        ''')
        r_unloaded = await self.engine.delete_own_message(sg_mid, '云端慢加载待删消息', sent_ts=now, allow_hash_jump=True)
        self.assertFalse(r_unloaded['ok'])
        self.assertEqual(r_unloaded['status'], 'error')

        # 2) Supergroup +4294967296 hash jump (?message=125) + Web K 2.0 ligature icon + async menu items + webpage preview media
        await self.page.set_content(f'''
          <div class="chat active">
            <div class="topbar"><div class="chat-info"><span class="peer-title" data-peer-id="-100555">CloudSupergroup</span></div></div>
            <div class="bubbles"><div class="bubbles-scrollable" style="height:300px;overflow:auto"><div class="bubbles-inner">
              <div class="bubble is-in" data-mid="{4294967296 + 200}" data-peer-id="-100555" data-timestamp="{now}"><div class="bubble-content"><span class="message">最新群友消息<span class="time">12:10</span></span></div></div>
            </div></div></div>
            <div class="chat-input"><div contenteditable="true" class="input-message-input" data-peer-id="-100555"></div></div>
          </div>
          <script>
            window.observedHashes = [];
            window.cloudDeleted = [];
            const bindBubbleMenu = bubble => {{
              bubble.addEventListener('contextmenu', e => {{
                e.preventDefault();
                document.querySelectorAll('.btn-menu,.popup').forEach(el => el.remove());
                bubble.classList.add('menu-open');
                const menu = document.createElement('div');
                menu.className = 'btn-menu contextmenu active';
                document.body.append(menu);
                // Simulate Web K async permission check populating ligature-icon menu items after 100ms
                setTimeout(() => {{
                  menu.innerHTML = `
                    <div class="btn-menu-item rp-overflow"><span class="tgico btn-menu-item-icon">reply</span><span class="btn-menu-item-text"><span class="i18n">回复</span></span></div>
                    <div class="btn-menu-item rp-overflow danger"><span class="tgico btn-menu-item-icon">delete</span><span class="btn-menu-item-text"><span class="i18n">删除</span></span><span class="btn-menu-item-shortcut">Del</span></div>
                  `;
                  menu.querySelector('.btn-menu-item.danger').onclick = () => {{
                    menu.remove();
                    bubble.classList.remove('menu-open');
                    const popup = document.createElement('div');
                    popup.className = 'popup popup-peer popup-delete-messages active';
                    document.body.append(popup);
                    setTimeout(() => {{
                      popup.innerHTML = '<div class="popup-header">删除消息</div><p>确定要删除这条消息吗？</p><div class="popup-buttons"><button type="button" class="popup-button btn primary-text">取消</button><button type="button" class="popup-button btn danger"><span class="i18n">删除</span><div class="c-ripple"></div></button></div>';
                      popup.querySelector('.popup-button.danger').onclick = () => {{
                        window.cloudDeleted.push(bubble.dataset.mid);
                        popup.remove();
                        bubble.remove();
                      }};
                    }}, 80);
                  }};
                }}, 100);
              }});
            }};
            window.addEventListener('hashchange', () => {{
              window.observedHashes.push(location.hash);
              if (location.hash === '#-100555?message=125') {{
                const b = document.createElement('div');
                b.className = 'bubble is-out';
                b.dataset.mid = '{sg_mid}';
                b.dataset.peerId = '-100555';
                b.dataset.timestamp = '{now}';
                b.innerHTML = '<div class="bubble-content"><span class="message">云端链接交流 https://example.org<div class="webpage"><media-photo></media-photo></div><span class="time">12:05</span></span></div>';
                document.querySelector('.bubbles-inner').prepend(b);
                bindBubbleMenu(b);
              }}
            }});
          </script>
        ''')
        r_del = await self.engine.delete_own_message(sg_mid, '云端链接交流 https://example.org', sent_ts=now, allow_hash_jump=True)
        self.assertTrue(r_del['ok'], r_del)
        self.assertEqual(r_del['status'], 'deleted')
        self.assertIn('#-100555?message=125', await self.page.evaluate('window.observedHashes'))
        self.assertEqual(await self.page.evaluate('window.cloudDeleted'), [sg_mid])

    async def test_v166_parse_wait_seconds_and_preserve_draft_edit_mode(self):
        # Stripped clock time preserves MM:SS wait while avoiding arbitrary dates, "在 HH:MM" wall clocks, or empty captures
        self.assertEqual(WebEngine._parse_wait_seconds('01:30'), 90)
        self.assertEqual(WebEngine._parse_wait_seconds('剩余 01:30 后重试'), 90)
        self.assertEqual(WebEngine._parse_wait_seconds('发送时间 12:34:56，请等待 45 秒'), 45)
        self.assertIsNone(WebEngine._parse_wait_seconds('请在 14:20 后重试'))
        self.assertIsNone(WebEngine._parse_wait_seconds('今天 2026-12-08 消息正常'))

        await self.page.set_content('''
          <div class="chat active">
            <div class="topbar"><div class="chat-info"><span class="peer-title" data-peer-id="-100101">Demo</span></div></div>
            <div class="chat-input">
              <div contenteditable="true" class="input-message-input" data-peer-id="-100101">正在编辑旧消息</div>
              <button type="button" class="btn-send edit" style="width:32px;height:32px;display:inline-block">Save</button>
            </div>
          </div>
        ''')
        self.engine._expected_peer = '-100101'
        self.engine._expected_topic = None
        self.engine._expected_topic_id = None
        with self.assertRaisesRegex(RuntimeError, '编辑历史消息'):
            async with self.engine.preserve_draft():
                pass

    async def test_v168_uncertain_click_send_and_reply_preview_delete_guard(self):
        # 1) Timeout/exception after dispatching click returns 'uncertain' instead of triggering fallback Enter
        self.engine._expected_peer = '-100888'
        await self.page.set_content('''
          <div class="chat active">
            <div class="topbar"><div class="chat-info"><span class="peer-title" data-peer-id="-100888">ClickTest</span></div></div>
            <div class="bubbles"><div class="bubbles-inner"><div class="bubble is-out" data-mid="10" data-peer-id="-100888" data-timestamp="100"><div class="bubble-content"><span class="message">old</span></div></div></div></div>
            <div class="chat-input">
              <div contenteditable="true" class="input-message-input" data-peer-id="-100888"></div>
              <button type="button" class="btn-send send" style="width:32px;height:32px;display:inline-block">Send</button>
            </div>
          </div>
        ''')
        with patch.object(ElementHandle, 'click', side_effect=RuntimeError('click dispatch timed out')):
            click_res = await self.engine._click_send_button()
        self.assertEqual(click_res, 'uncertain')

        # 2) Other user's message replying to someone else does not count as self-message deletion target in _track_sent_mid
        self.engine._mids_chat = '-100888'
        await self.page.set_content('''
          <div class="chat active">
            <div class="bubbles"><div class="bubbles-inner">
              <div class="bubble is-out" data-mid="100" data-peer-id="-100888" data-timestamp="1000"><div class="bubble-content"><span class="message">签到</span></div></div>
              <div class="bubble is-in" data-mid="101" data-peer-id="-100888" data-timestamp="1001"><div class="bubble-content"><div class="reply" data-mid="99">Other</div><span class="message">bot reply to 99</span></div></div>
            </div></div>
          </div>
        ''')
        self.engine.last_sent_mids = set()
        await self.engine._track_sent_mid(99)
        self.assertIn('100', self.engine.last_sent_mids)
        self.assertNotIn('99', self.engine.last_sent_mids)

    async def test_v169_auth_transition_and_collapsed_reply_wrapper_regression(self):
        # 1) Body having leftover `has-auth-pages` during login hydration must not misclassify user as logged out
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / 'profiles' / 'AuthHydrate'
            pdir.mkdir(parents=True)
            self.engine.profile = pdir
            marker = self.engine.marker()
            marker.write_text('ok', encoding='utf-8')
            auth_html = '''<!doctype html><html><body class="has-auth-pages">
              <div class="sidebar">
                <div class="chatlist-chat" data-peer-id="1001"><span>Saved Messages</span></div>
              </div>
              <div id="auth-pages"></div>
            </body></html>'''
            async def _serve_tg(route):
                await route.fulfill(status=200, content_type='text/html; charset=utf-8', body=auth_html)
            await self.page.route('https://web.telegram.org/**', _serve_tg)
            try:
                await self.page.goto('https://web.telegram.org/k/')
                await self.page.evaluate("""() => {
                    localStorage.setItem('user_auth', '{"dcID":5,"id":123456}');
                }""")
                with patch.object(self.page, 'goto', AsyncMock(return_value=None)):
                    self.assertTrue(await self.engine.is_logged_in())
                self.assertTrue(marker.exists())
            finally:
                await self.page.unroute('https://web.telegram.org/**')

        # 2) Collapsed zero-height .reply-wrapper containing only PUA close icon (\ue956) must not block draft preservation
        self.engine._expected_peer = '-100888'
        self.engine._expected_topic = None
        self.engine._expected_topic_id = None
        await self.page.set_content('''
          <div class="chat active">
            <div class="topbar"><div class="chat-info"><span class="peer-title" data-peer-id="-100888">CollapsedReply</span></div></div>
            <div class="chat-input">
              <div class="reply-wrapper rows-wrapper-row" style="height:0;overflow:hidden;display:flex">
                <button type="button" class="btn-icon reply-cancel">&#xe956;</button>
              </div>
              <div contenteditable="true" class="input-message-input" data-peer-id="-100888"></div>
              <button type="button" class="btn-send send" style="width:32px;height:32px;display:inline-block">Send</button>
            </div>
          </div>
        ''')
        async with self.engine.preserve_draft():
            pass

        # Real visible reply banner with visible text still blocks sending cleanly
        await self.page.evaluate("""() => {
            const rw = document.querySelector('.reply-wrapper');
            rw.style.height = '44px';
            rw.style.overflow = 'visible';
            rw.innerHTML = '<span class="reply-title">Alice</span><button type="button" class="btn-icon reply-cancel">&#xe956;</button>';
        }""")
        with self.assertRaisesRegex(RuntimeError, '未发送的回复引用'):
            async with self.engine.preserve_draft():
                pass

    async def test_v1610_hidden_auth_overlays_and_multiaccount_storage_regression(self):
        auth_route = '''<!doctype html><html><body class="has-auth-pages">
          <div class="sidebar">
            <div class="chatlist-chat" data-peer-id="2002"><span>Pinned Chat</span></div>
          </div>
          <div id="auth-pages">
            <div class="page-signQR" style="opacity:0;width:240px;height:240px;"><canvas width="180" height="180"></canvas></div>
            <div class="page-sign" style="visibility:hidden;width:240px;height:120px;"><div class="input-field-phone"></div></div>
            <div class="page-password" style="position:fixed;left:-2000px;top:0;width:240px;height:120px;"><input type="password" value="x"></div>
          </div>
        </body></html>'''

        async def _serve(route):
            await route.fulfill(status=200, content_type='text/html; charset=utf-8', body=auth_route)

        await self.page.route('https://web.telegram.org/**', _serve)
        try:
            await self.page.goto('https://web.telegram.org/k/')
            await self.page.evaluate("""() => {
                localStorage.clear();
                localStorage.setItem('account1', JSON.stringify({userId: 9001, dcId: 5}));
            }""")
            state = await self.engine._page_auth_state()
            self.assertIsNotNone(state)
            self.assertTrue(state['has_user_auth'])
            self.assertFalse(state['has_real_auth_form'])
            self.assertTrue(state['has_chat_ui'])
            self.assertTrue(await self.engine._looks_logged_in_now())
        finally:
            await self.page.unroute('https://web.telegram.org/**')


class AuthStateAndReloadTests(unittest.IsolatedAsyncioTestCase):
    async def test_reload_recovery_preserves_marker_and_redirects_web_a_and_ensure_login_raises(self):
        import web_engine

        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(web_engine, 'PROFILES_DIR', Path(tmp)):
                # 1) When local credentials stay intact through skeleton auth page, auto-reload recovers chat UI cleanly
                eng = WebEngine({'name': 'ReloadOk'}, {})
                eng.profile.mkdir(parents=True, exist_ok=True)
                eng.marker().write_text('ok', encoding='utf-8')
                reloaded = [False]
                clock = [0.0]

                async def _reload(**kw):
                    reloaded[0] = True

                async def _auth_state():
                    return {'has_user_auth': True, 'has_chat_ui': False, 'has_real_auth_form': True}

                async def _looks():
                    return reloaded[0]

                async def _fast_sleep(_sec):
                    clock[0] += 3.0

                eng.page = SimpleNamespace(url='https://web.telegram.org/k/', goto=AsyncMock(return_value=None), reload=AsyncMock(side_effect=_reload))
                eng._page_auth_state = _auth_state
                eng._looks_logged_in_now = _looks
                with (
                    patch('web_engine.time.monotonic', side_effect=lambda: clock[0]),
                    patch('web_engine.asyncio.sleep', side_effect=_fast_sleep),
                ):
                    self.assertTrue(await eng.is_logged_in())
                self.assertTrue(reloaded[0])
                self.assertTrue(eng.marker().is_file())

                # 2) If local credentials remain valid after reload, NEVER unlink .loggedin or raise LoginRequiredError
                eng2 = WebEngine({'name': 'KeepMarker'}, {})
                eng2.profile.mkdir(parents=True, exist_ok=True)
                eng2.marker().write_text('ok', encoding='utf-8')
                clock2 = [0.0]

                async def _fast_sleep2(_sec):
                    clock2[0] += 3.0

                eng2.page = SimpleNamespace(url='https://web.telegram.org/k/', goto=AsyncMock(return_value=None), reload=AsyncMock(return_value=None))
                eng2._page_auth_state = _auth_state
                eng2._looks_logged_in_now = AsyncMock(return_value=False)
                with (
                    patch('web_engine.time.monotonic', side_effect=lambda: clock2[0]),
                    patch('web_engine.asyncio.sleep', side_effect=_fast_sleep2),
                    self.assertRaises(RuntimeError) as ctx_err,
                ):
                    await eng2.is_logged_in()
                self.assertNotIsInstance(ctx_err.exception, web_engine.LoginRequiredError)
                self.assertIn('本地 Telegram 登录凭证仍存在', str(ctx_err.exception))
                self.assertTrue(eng2.marker().is_file())

                # 3) URL drifted to web.telegram.org/a/ automatically sets kz_version='K' and returns to BASE_URL
                eng3 = WebEngine({'name': 'DriftWebA'}, {})
                eng3.profile.mkdir(parents=True, exist_ok=True)
                eval_calls = []

                async def _fake_eval(script):
                    eval_calls.append(script)

                async def _fake_goto(url, **kw):
                    if eng3.page.goto.await_count >= 2:
                        eng3.page.url = web_engine.BASE_URL

                eng3.page = SimpleNamespace(
                    url='https://web.telegram.org/a/',
                    goto=AsyncMock(side_effect=_fake_goto),
                    evaluate=AsyncMock(side_effect=_fake_eval),
                )
                eng3._looks_logged_in_now = AsyncMock(return_value=True)
                with patch('web_engine.asyncio.sleep', AsyncMock()):
                    self.assertTrue(await eng3.is_logged_in())
                self.assertEqual(eng3.page.goto.await_count, 2)
                self.assertTrue(any('kz_version' in s for s in eval_calls))

                # 4) Confirmed logged out causes ensure_login() to raise LoginRequiredError
                eng4 = WebEngine({'name': 'LoggedOut'}, {})
                eng4.profile.mkdir(parents=True, exist_ok=True)
                eng4.marker().write_text('ok', encoding='utf-8')
                eng4.page = SimpleNamespace(url='https://web.telegram.org/k/', goto=AsyncMock(return_value=None))
                eng4._looks_logged_in_now = AsyncMock(return_value=False)
                eng4._page_auth_state = AsyncMock(return_value={'has_user_auth': False, 'has_chat_ui': False, 'has_real_auth_form': True})
                with (
                    patch('web_engine.asyncio.sleep', AsyncMock()),
                    self.assertRaises(web_engine.LoginRequiredError),
                ):
                    await eng4.ensure_login()
                self.assertFalse(eng4.marker().exists())


class v171EngineDomAndRunnerRegressionTests(_SharedChromiumTestCase):
    async def asyncSetUp(self):
        self._v171_tmp = tempfile.TemporaryDirectory(prefix='v171-dom-')
        profiles_root = Path(self._v171_tmp.name) / 'profiles'
        profiles_root.mkdir(parents=True, exist_ok=True)
        self._v171_patch = patch.object(web_engine, 'PROFILES_DIR', profiles_root)
        self._v171_patch.start()
        await self.page.set_content('''<div class="chat-info"><span class="peer-title" data-peer-id="-101">Target</span></div>
            <div contenteditable="true" class="input-message-input" data-peer-id="-101"></div>''')
        self.engine = WebEngine({'name': 'Fixture'}, {})
        self.engine.page = self.page
        self.engine.profile.mkdir(parents=True, exist_ok=True)

    async def asyncTearDown(self):
        try:
            self._v171_patch.stop()
        finally:
            self._v171_tmp.cleanup()

    async def test_composer_residue_converts_emoji_img_alt(self):
        composer = self.page.locator('.input-message-input')
        await composer.evaluate('el => { el.innerHTML = \'<img alt="👍"> ok\'; }')
        raw, plain, non_emoji, total = await self.engine._composer_residue_info(composer)
        self.assertIn('👍', plain)
        self.assertEqual(non_emoji, 0)
        self.assertEqual(total, 1)


class v171EngineAndRunnerRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_is_logged_in_rejects_empty_shell_without_credentials_after_timeout(self):
        import web_engine

        eng = WebEngine({'name': 'EmptyShell'}, {})
        eng.page = SimpleNamespace(
            url=web_engine.BASE_URL,
            goto=AsyncMock(return_value=None),
            wait_for_function=AsyncMock(side_effect=RuntimeError('Timeout')),
        )
        eng._looks_logged_in_now = AsyncMock(return_value=True)
        eng._page_auth_state = AsyncMock(return_value={
            'has_user_auth': False,
            'has_real_auth_form': False,
            'has_chat_ui': True,
            'has_real_chat_content': False,
        })
        clock = [0.0]

        async def _fast_sleep(_sec):
            clock[0] += 10.0

        with (
            patch('web_engine.time.monotonic', side_effect=lambda: clock[0]),
            patch('web_engine.asyncio.sleep', side_effect=_fast_sleep),
            self.assertRaisesRegex(RuntimeError, '未能确认登录态'),
        ):
            await eng.is_logged_in()

    async def test_send_text_clicked_button_never_presses_enter(self):
        eng = WebEngine({'name': 'NoDoubleEnter'}, {})
        composer = SimpleNamespace(focus=AsyncMock(), press=AsyncMock(), inner_text=AsyncMock(return_value='签到'))
        press_mock = AsyncMock()
        eng.page = SimpleNamespace(keyboard=SimpleNamespace(press=press_mock, type=AsyncMock()), url='https://web.telegram.org/k/')
        eng._assert_media_clear = AsyncMock(return_value=None)
        eng.assert_destination = AsyncMock(return_value=None)
        eng._assert_pre_send_unrestricted = AsyncMock(return_value=None)
        eng._focus_composer = AsyncMock(return_value=composer)
        eng._last_out_mid = AsyncMock(return_value=10)
        eng._arm_popup_capture = AsyncMock(return_value=None)
        eng._track_sent_mid = AsyncMock(return_value=None)
        comp_texts = [''] + ['签到'] * 80
        eng._composer_text = AsyncMock(side_effect=lambda: comp_texts.pop(0) if comp_texts else '签到')
        eng._has_new_outgoing_since = AsyncMock(return_value=False)
        eng._raise_if_unsent_restricted = AsyncMock(return_value=None)
        eng._dismiss_transient_overlays = AsyncMock(return_value=None)
        eng.latest_peer_time = AsyncMock(return_value=100.0)
        eng._click_send_button = AsyncMock(side_effect=lambda on_dispatch=None: (on_dispatch(), 'clicked')[1])

        with patch('web_engine.asyncio.sleep', AsyncMock()), self.assertRaises(RuntimeError) as ctx:
            await eng.send_text('签到')
        self.assertTrue(getattr(ctx.exception, 'sent', False))
        self.assertTrue(getattr(ctx.exception, 'uncertain', False))
        press_mock.assert_not_awaited()

    async def test_delete_own_message_aborts_when_jumped_slice_still_ahead_of_target(self):
        eng = WebEngine({'name': 'DelBounds'}, {})
        eng.opened_chat_info = AsyncMock(return_value={'peer': '-100123'})
        eng.assert_destination = AsyncMock(return_value=None)
        eng._has_active_popup = AsyncMock(return_value=False)
        eng.page = SimpleNamespace(evaluate=AsyncMock(return_value={'found': False, 'chatReady': True, 'minMid': 900, 'maxMid': 950}))
        clock = [0.0]

        async def _fast_sleep(_sec):
            clock[0] += 5.0

        with patch('web_engine.time.monotonic', side_effect=lambda: clock[0]), patch('web_engine.asyncio.sleep', side_effect=_fast_sleep):
            res = await eng.delete_own_message('850', 'hello', allow_hash_jump=True)
        self.assertEqual(res['status'], 'error')
        self.assertFalse(res['ok'])

    async def test_runner_button_only_error_evidence_concurrency_and_checkin_today(self):
        import checkin
        from core import logic, migration, runner

        # 1) resolve_max_concurrency memory tiers & explicit override
        self.assertEqual(migration.resolve_max_concurrency({}, memory_total_mb=1500), 1)
        self.assertEqual(migration.resolve_max_concurrency({}, memory_total_mb=3500), 2)
        self.assertEqual(migration.resolve_max_concurrency({}, memory_total_mb=8192), 3)
        self.assertEqual(migration.resolve_max_concurrency({'messager_max_concurrency': 4}, memory_total_mb=1500), 4)

        # 2) recheck_eligible accepts button_only with button_mid
        self.assertTrue(logic.recheck_eligible({
            'confirm': 'unconfirmed',
            'sent': True,
            'actions': [{'method': 'button_only', 'button_only': True, 'sent': True, 'button_mid': '77', 'boundary': {'peer': '-101', 'cutoff': 100.0}}],
        }))
        self.assertFalse(logic.recheck_eligible({
            'confirm': 'unconfirmed',
            'sent': False,
            'actions': [{'method': 'button_only', 'button_only': True, 'sent': False, 'button_mid': '', 'boundary': {'peer': '-101', 'cutoff': 100.0}}],
        }))

        # 3) _execute_group_actions preserves button_mid & sets clicked=True when feedback hits success
        eng = SimpleNamespace(
            last_sent_mids=set(),
            last_replied=[],
            last_evidence=[],
            last_allowed_mids=[],
            _last_button_mid='77',
            _last_button_initial_text='点击领取',
            _last_button_initial_buttons=['签到'],
            _next_send_at=0.0,
            send_started_monotonic=None,
            send_started_at='12:00:00',
            opened_chat_info=AsyncMock(return_value={'title': 'BotGroup'}),
            snapshot_incoming=AsyncMock(return_value={}),
            click_existing_button=AsyncMock(side_effect=lambda *a, **kw: (_ for _ in ()).throw(self._uncertain_err())),
        )

        async def _watch(boundary, wait_seconds, mode, **kw):
            eng.last_replied = ['签到成功']
            eng.last_evidence = []
            eng.last_allowed_mids = []
            return ['签到成功']

        eng.watch_new_incoming = _watch
        group = {'chat': '-101', 'title': 'BotGroup', 'method': 'button_only', 'click_button': '签到'}
        st = {}
        with patch.object(runner, 'record_last'), patch.object(runner, 'record_title'):
            _, acts, err, _ = await runner._execute_group_actions(eng, st, 'Acc', group, {'accounts': []}, 0, 0, today='2026-12-13')
        self.assertIsNone(err)
        self.assertEqual(acts[0]['button_mid'], '77')
        self.assertTrue(acts[0]['clicked'])
        self.assertTrue(acts[0]['buttons_complete'])
        self.assertEqual(acts[0]['confirm'], 'success')

        # 4) checkin._round_accepts_today passes today when accepted and omits for legacy signature
        seen_today = []

        async def _with_today(cfg, st_obj, *, today=None, **kw):
            seen_today.append(today)
            return {}

        async def _without_today(cfg, st_obj, only=None, chats_by_account=None, accounts=None, recheck=False):
            seen_today.append('legacy')
            return {}

        self.assertTrue(checkin._round_accepts_today(_with_today))
        self.assertFalse(checkin._round_accepts_today(_without_today))
        with patch.object(checkin, 'load_state', return_value={}), patch.object(checkin, 'collect_unsent_retry_targets', return_value={'A': ['-101']}):
            await checkin.maybe_auto_retry_unsent(_with_today, {'schedule': {'auto_retry_delay_seconds': 0}}, {'A': ['-101']}, today='2026-12-13')
            await checkin.maybe_auto_retry_unsent(_without_today, {'schedule': {'auto_retry_delay_seconds': 0}}, {'A': ['-101']}, today='2026-12-13')
        self.assertEqual(seen_today, ['2026-12-13', 'legacy'])

    @staticmethod
    def _uncertain_err():
        err = RuntimeError('button state uncertain')
        err.sent = True
        err.uncertain = True
        return err

    async def test_ensure_web_k_failure_and_navigate_reload_recovery(self):
        eng = WebEngine({'name': 'Acc'}, {})
        fake_page = SimpleNamespace(
            url='https://web.telegram.org/a/#-1001',
            evaluate=AsyncMock(return_value=None),
            goto=AsyncMock(side_effect=RuntimeError('net::ERR_TIMED_OUT')),
        )
        eng.page = fake_page
        # goto 失败时不应返回 True 提前锁定 corrected_web_version
        self.assertFalse(await eng.ensure_web_k())
        fake_page.goto = AsyncMock(return_value=None)
        self.assertTrue(await eng.ensure_web_k())
        fake_page.goto.assert_awaited_once()

    async def test_wait_connection_ready_waits_until_reconnected(self):
        eng = WebEngine({'name': 'Acc'}, {})
        states = iter([
            {'ready': False, 'reason': 'Waiting for network'},
            {'ready': False, 'reason': 'Connecting...'},
            {'ready': True},
        ])
        eng.page = SimpleNamespace(evaluate=AsyncMock(side_effect=lambda *a, **kw: next(states)))
        with patch('web_engine.asyncio.sleep', new=AsyncMock()) as sleep_mock:
            await eng._wait_connection_ready(timeout=5.0)
        self.assertEqual(sleep_mock.await_count, 2)

    async def test_click_existing_button_sets_dispatch_attempted_before_click(self):
        eng = WebEngine({'name': 'Acc'}, {})
        eng._expected_peer = '999'
        eng._mids_chat = '999'
        eng._capture_by_chat['999'] = {'peer': '999', 'seen': set()}
        seen_dispatched = []

        async def _fake_click(**kw):
            seen_dispatched.append(eng._dispatch_attempted)

        btn_el = SimpleNamespace(
            evaluate=AsyncMock(return_value='501'),
            click=AsyncMock(side_effect=_fake_click),
            dispose=AsyncMock(),
        )
        handle = SimpleNamespace(as_element=lambda: btn_el, dispose=AsyncMock())
        loc = SimpleNamespace(count=AsyncMock(return_value=0))
        eng.page = SimpleNamespace(
            wait_for_function=AsyncMock(return_value=handle),
            locator=lambda _sel: loc,
            evaluate=AsyncMock(return_value={'items': [], 'ready': True}),
        )
        eng.assert_destination = AsyncMock()
        eng._dismiss_transient_overlays = AsyncMock()
        eng._arm_popup_capture = AsyncMock()
        eng._wait_connection_ready = AsyncMock()

        eng._dispatch_attempted = False
        origin = await eng.click_existing_button('签到', None)
        self.assertEqual(origin, '501')
        self.assertEqual(seen_dispatched, [True])
        self.assertTrue(eng._dispatch_attempted)

    async def test_collect_targets_allows_explicit_only_disabled_account(self):
        import core.logic as logic
        today = '2026-12-31'
        cfg = {
            'accounts': [
                {'name': 'DisabledAcc', 'enabled': False, 'groups': [{'chat': '-1001', 'title': 'G1'}]},
                {'name': 'EnabledAcc', 'enabled': True, 'groups': [{'chat': '-1002', 'title': 'G2'}]},
            ]
        }
        state = {
            '_last': {
                'DisabledAcc': {
                    '-1001': {
                        'date': today,
                        'confirm': 'unconfirmed',
                        'sent': True,
                        'actions': [{'sent': True, 'sent_mids': ['11'], 'boundary': {'peer': '-1001', 'cutoff': 100.0}}],
                    }
                },
                'EnabledAcc': {
                    '-1002': {
                        'date': today,
                        'confirm': 'failed',
                        'sent': False,
                        'error': 'Timeout 15000ms exceeded',
                    }
                },
            }
        }
        self.assertEqual(logic.collect_recheck_targets(cfg, state, today), {})
        self.assertEqual(logic.collect_recheck_targets(cfg, state, today, only='DisabledAcc'), {'DisabledAcc': ['-1001']})

        state['_last']['DisabledAcc']['-1001'] = {
            'date': today,
            'confirm': 'failed',
            'sent': False,
            'error': 'Timeout 15000ms exceeded',
        }
        self.assertEqual(logic.collect_unsent_retry_targets(cfg, state, today), {'EnabledAcc': ['-1002']})
        self.assertEqual(logic.collect_unsent_retry_targets(cfg, state, today, only='DisabledAcc'), {'DisabledAcc': ['-1001']})

    async def test_auto_retry_and_recheck_update_activity_during_wait(self):
        import checkin
        observed_acts = []

        async def _fake_sleep(_sec):
            observed_acts.append(checkin.ACTIVITY.get('act'))

        async def _fake_round(cfg, st_obj, *, today=None, **kw):
            return {}

        cfg = {'schedule': {'auto_retry_failed': True, 'auto_retry_delay_seconds': 5, 'auto_recheck': True, 'auto_recheck_delay_seconds': 7}}
        with patch.object(checkin, 'load_state', return_value={}), \
             patch.object(checkin, 'collect_unsent_retry_targets', return_value={'Acc': ['-1001']}), \
             patch.object(checkin, 'collect_recheck_targets', return_value={'Acc': ['-1001']}):
            await checkin.maybe_auto_retry_unsent(_fake_round, cfg, {'Acc': ['-1001']}, today='2026-12-31', sleep_fn=_fake_sleep)
            await checkin.maybe_auto_recheck(_fake_round, cfg, {'Acc': ['-1001']}, today='2026-12-31', sleep_fn=_fake_sleep)

        self.assertEqual(observed_acts, ['等待瞬时故障补试（5s）', '等待自动只读补查（7s）'])
        self.assertEqual(checkin.ACTIVITY.get('act'), '')

    async def test_runner_second_pass_recheck_recovers_after_browser_crash(self):
        import os
        import web_engine
        import core.runner as runner
        today = '2026-12-31'
        cfg = {
            'reply_second_pass': True,
            'group_delay_seconds': [0, 0],
            'accounts': [{'name': 'Acc', 'groups': [{'chat': '-1001', 'title': 'G1', 'method': 'text', 'message': '签到'}]}],
        }
        state = {}
        recheck_calls = []
        boot_count = []

        class _FakeEng:
            def __init__(self, account, cfg_obj):
                self.name = account['name']
                self.cfg = cfg_obj
                self.is_page_alive = lambda: True
                self._self_peer = '12345'
                self.last_replied = []
                self.last_evidence = []
                self.last_allowed_mids = []
                self.last_sent_mids = set()
                self._last_button_mid = None
                self._last_button_initial_text = None
                self._last_button_initial_buttons = None
                self._next_send_at = 0.0
                self.send_started_monotonic = None
                self.send_started_at = None

            async def launch(self):
                boot_count.append(1)
                return self

            async def ensure_login(self):
                return True

            async def close(self):
                return None

        async def _fake_send(eng, st, acc_name, grp, cfg_obj, delay_min, delay_max, today=None, **kw):
            return grp['title'], [{
                'method': 'text',
                'ok': True,
                'sent': True,
                'confirm': 'unconfirmed',
                'sent_mids': ['88'],
                'boundary': {'peer': '-1001', 'cutoff': 100.0},
            }], None, None

        async def _fake_recheck(eng, grp, res, cfg_obj):
            recheck_calls.append(len(recheck_calls) + 1)
            if len(recheck_calls) == 1:
                raise RuntimeError('Target page, context or browser has been closed')
            updated = dict(res)
            updated['confirm'] = 'success'
            updated['replies'] = ['签到成功']
            return updated

        with patch.object(web_engine, 'WebEngine', _FakeEng), \
             patch.object(runner, '_send_group_actions', side_effect=_fake_send), \
             patch.object(runner, '_recheck', side_effect=_fake_recheck), \
             patch.object(runner, 'load_state', return_value={}), \
             patch.object(runner, 'record_last') as mock_rec, \
             patch.object(runner, 'append_history'), \
             patch.object(runner, 'BASE_DIR', Path(tempfile.gettempdir()) / f'tc-runner-test-{os.getpid()}'):
            def _rec_side(st_obj, acc_name, chat_id, res, **kw):
                st_obj.setdefault('_last', {}).setdefault(acc_name, {})[str(chat_id)] = dict(res)
            mock_rec.side_effect = _rec_side
            retry_map = await runner.run_web_round(cfg, state, today=today, lock_held=True)

        self.assertEqual(recheck_calls, [1, 2])
        self.assertEqual(len(boot_count), 2)
        self.assertEqual(retry_map, {})
        self.assertEqual(state['_last']['Acc']['-1001']['confirm'], 'success')


if __name__=='__main__': unittest.main()
