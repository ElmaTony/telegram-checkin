"""Regression coverage for bugs reproduced in the real three-account round."""
import asyncio
from contextlib import asynccontextmanager
import copy
import csv
import hashlib
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
import yaml

import gui
import core.config as config
import core.state as state
import core.runner as runner
import core.history as history
import core.log as log_mod
import core.notifications as notifications
import core.scheduler as scheduler
import core.timeutil as timeutil
import web_engine
from core.locks import FileLock
from core.logic import judge_replies, pick_result_reply, feedback_hint

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = {'accounts': [{'name': 'Audit', 'groups': [{'chat': '-101', 'title': 'Target', 'method': 'text', 'message': '签到', 'topic': '每日签到', 'folder': '签到', 'reply_mode': 'after', 'primary': True, 'share_group': 'Shared'}]}]}


class ResultJudgementTests(unittest.TestCase):
    prompt = '资料校验出现异常，是否确认继续打卡？'

    def test_confirmation_question_is_not_a_failed_result(self):
        self.assertEqual(judge_replies({}, {}, [self.prompt], [self.prompt]), 'unconfirmed')

    def test_intermediate_error_does_not_poison_later_success(self):
        replies = [self.prompt, '打卡成功']
        self.assertEqual(judge_replies({}, {}, replies, replies), 'success')
        self.assertEqual(pick_result_reply({}, {}, replies, 'success'), '打卡成功')

    def test_explicit_failure_with_retry_question_remains_failed(self):
        text = '打卡失败：余额不足。是否继续打卡？'
        self.assertEqual(judge_replies({}, {}, [text], [text]), 'failed')

    def test_custom_group_keyword_still_overrides_prompt_filter(self):
        self.assertEqual(judge_replies({'fail_keywords':['异常']}, {}, [self.prompt], [self.prompt]), 'failed')
        self.assertEqual(pick_result_reply({'fail_keywords':['异常']}, {}, [self.prompt,'打卡成功'], 'failed'), self.prompt)

    def test_specific_global_keyword_still_applies_to_prompt(self):
        self.assertEqual(judge_replies({}, {'fail_keywords':['资料校验']}, [self.prompt], [self.prompt]), 'failed')

    def test_global_phrase_can_span_related_messages(self):
        replies = ['本次操作', '获得奖励']
        self.assertEqual(judge_replies({}, {'success_keywords':['操作 获得']}, replies, replies), 'success')

    def pending(self, **action):
        return {'confirm':'unconfirmed','actions':[{'confirm':'unconfirmed','sent':True,
                'sent_mids':['501'],'boundary':{'peer':'-101'},'trusted_replies':['签到成功，奖励已发放'], **action}]}

    def test_rule_mismatch_is_explained_without_changing_verdict(self):
        group={'success_keywords':['签到完成，增加{n}奖励']}
        result=self.pending()
        self.assertEqual(feedback_hint(group,{},result)['code'],'rule_mismatch')
        self.assertEqual(judge_replies(group,{},[],result['actions'][0]['trusted_replies']),'unconfirmed')

    def test_rule_hint_never_uses_unrelated_messages(self):
        result=self.pending(trusted_replies=[],replies=['签到成功'])
        self.assertIsNone(feedback_hint({'success_keywords':['OLD']},{},result))

    def test_default_rules_and_confirmed_results_have_no_rule_warning(self):
        self.assertIsNone(feedback_hint({}, {}, self.pending()))
        result=self.pending();result['confirm']='success'
        self.assertIsNone(feedback_hint({'success_keywords':['OLD']},{},result))

    def test_missing_ids_and_pending_buttons_take_priority(self):
        self.assertEqual(feedback_hint({}, {}, self.pending(sent_mids=[]))['code'],'missing_message_id')
        self.assertEqual(feedback_hint({}, {}, self.pending(sent_mids=[],buttons_complete=False))['code'],'buttons_pending')

    def test_global_rule_mismatch_can_also_be_explained(self):
        self.assertEqual(feedback_hint({}, {'success_keywords':['特定完成回执']},self.pending())['code'],'rule_mismatch')

    def test_incomplete_later_action_has_priority_over_rule_hint(self):
        result=self.pending()
        result['actions'].append({**result['actions'][0],'buttons_complete':False})
        self.assertEqual(feedback_hint({'success_keywords':['OLD']},{},result)['code'],'buttons_pending')


class IsolatedFiles(unittest.TestCase):
    def setUp(self):
        (ROOT / 'audit').mkdir(exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(prefix='regression-', dir=ROOT / 'audit')
        self.root = Path(self.directory.name).resolve()
        assert self.root.parent == (ROOT / 'audit').resolve()
        self.patches = [patch.object(config, 'CONFIG_PATH', self.root/'config.yaml'),
                        patch.object(gui, 'CONFIG_PATH', self.root/'config.yaml'),
                        patch.object(gui, 'BASE_DIR', self.root),
                        patch.object(runner, 'BASE_DIR', self.root),
                        patch.object(scheduler, 'BASE_DIR', self.root),
                        patch.object(scheduler, 'STATE_PATH', self.root/'data'/'schedule-state.json'),
                        patch.object(notifications, 'SECRETS_PATH', self.root/'data'/'secrets.json'),
                        patch.object(notifications, 'STATUS_PATH', self.root/'data'/'notification-status.json'),
                        patch.object(state, 'STATE_PATH', self.root/'state.json'),
                        patch.object(web_engine, 'PROFILES_DIR', self.root/'data'/'web_profiles'),
                        patch.object(gui, 'HISTORY_DIR', self.root/'history'),
                        patch.object(history, 'HISTORY_DIR', self.root/'history'),
                        patch.object(gui, 'LOG_PATH', self.root/'checkin.log'),
                        patch.object(log_mod, 'LOG_PATH', self.root/'checkin.log')]
        for item in self.patches: item.start()
        self.original_bot = gui.BOT.copy()
        gui.BOT.update(busy=False, scanning=False, job=None, task=None, login_process=None, cancel_requested=False)
        gui.TRIGGER['event'].clear()
        config.save_config(copy.deepcopy(FIXTURE))
        self.client = gui.app.test_client()

    def tearDown(self):
        gui.BOT.clear()
        gui.BOT.update(self.original_bot)
        gui.TRIGGER['event'].clear()
        for item in reversed(self.patches): item.stop()
        self.directory.cleanup()

    def test_queue_is_atomic_and_busy_rejects_another_trigger(self):
        accepted = self.client.post('/api/checkin_now', json={'account': 'Audit', 'chats': ['-101']})
        self.assertEqual(accepted.status_code, 202)
        first_id = accepted.json['job_id']
        second = self.client.post('/api/probe', json={})
        self.assertEqual(second.status_code, 409)
        self.assertEqual(gui.BOT['job']['id'], first_id)
        self.assertEqual(gui.TRIGGER['mode'], 'checkin')
        self.assertEqual(gui.TRIGGER['chats'], ['-101'])

    def test_new_job_clears_old_progress_but_rejected_job_keeps_current_progress(self):
        with patch.dict(gui.ACTIVITY,{'act':'Previous fixture','accounts':{'Previous':{'stage':'已完成'}}},clear=True):
            before=copy.deepcopy(state.load_state())
            accepted=self.client.post('/api/checkin_now',json={'account':'Audit','chats':['-101']})
            self.assertEqual(accepted.status_code,202)
            status=self.client.get('/api/status').json
            self.assertEqual(status['job']['id'],accepted.json['job_id'])
            self.assertEqual(status['progress'],{})
            self.assertEqual(status['activity'],'')
            self.assertEqual(state.load_state(),before)
            current={'act':'Current fixture','accounts':{'Audit':{'stage':'等待反馈','chat':'-101'}}}
            gui.ACTIVITY.update(copy.deepcopy(current))
            self.assertEqual(self.client.post('/api/probe',json={}).status_code,409)
            self.assertEqual(gui.ACTIVITY,current)

    def test_status_preserves_every_method_in_a_multi_action_group(self):
        cfg=copy.deepcopy(FIXTURE)
        cfg['accounts'][0]['groups'][0]['actions']=[{'method':'text','message':'签到'},{'method':'image_text','message':'打卡','image':'images/example.png'}]
        config.save_config(cfg)
        row=self.client.get('/api/status').json['accounts'][0]['groups'][0]
        self.assertEqual(row['methods'],['text','image_text'])
        self.assertEqual(row['action_count'],2)
        self.assertEqual(row['topic'],'每日签到')

    def test_cancel_queued_job_does_not_execute_it(self):
        self.client.post('/api/checkin_now', json={})
        self.assertEqual(self.client.post('/api/cancel', json={}).status_code, 200)
        self.assertFalse(gui.TRIGGER['event'].is_set())
        self.assertFalse(gui.BOT['busy'])
        self.assertEqual(gui.BOT['job']['status'], 'cancelled')

    def test_topics_cache_is_account_scoped_and_returns_exact_ids(self):
        cached={'is_forum':True,'topics':[{'id':'4294967297','title':'讨论区'}],'chat':'-101','checked_at':time.time()}
        state.save_state({'_chat_cache':{'Audit':{'topics':{'-101':cached}}}})
        with patch.object(gui,'call') as call:
            response=self.client.get('/api/topics?account=Audit&chat=-101')
        self.assertEqual(response.status_code,200)
        self.assertTrue(response.json['cached'])
        self.assertEqual(response.json['topics'][0]['id'],'4294967297')
        call.assert_not_called()
        self.assertEqual(self.client.get('/api/topics?account=Unknown&chat=-101').status_code,400)
        self.assertEqual(self.client.get('/api/topics?account=Audit&chat=@not_numeric').status_code,400)

    def test_empty_legacy_dialog_cache_is_rescanned_and_does_not_poison_good_cache(self):
        state.save_state({'_chat_cache':{'Audit':{'lists':{'':[]}}}})
        dialogs=[{'id':'-201','title':'Fixture group','is_forum':False}]
        with patch.object(gui,'call',side_effect=lambda coro, **kw:asyncio.run(coro)), \
             patch.object(web_engine,'WebEngine') as engine:
            scanner=engine.return_value
            scanner.launch=AsyncMock();scanner.close=AsyncMock();scanner.list_folders=AsyncMock(return_value=[])
            scanner.list_chats=AsyncMock(side_effect=[dialogs,RuntimeError('Telegram did not load')])
            response=self.client.get('/api/dialogs?account=Audit')
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.json['dialogs'],dialogs)
            self.assertFalse(response.json['cached'])
            self.assertEqual(self.client.get('/api/dialogs?account=Audit&refresh=1').status_code,409)
            again=self.client.get('/api/dialogs?account=Audit')
            self.assertTrue(again.json['cached'])
            self.assertEqual(again.json['dialogs'],dialogs)
            self.assertEqual(scanner.list_chats.await_count,2)

    def test_topic_scan_respects_running_job(self):
        self.client.post('/api/checkin_now',json={})
        response=self.client.get('/api/topics?account=Audit&chat=-101&refresh=1')
        self.assertEqual(response.status_code,409)

    def test_fresh_topic_cache_tolerates_subsecond_clock_rounding(self):
        cached={'is_forum':True,'topics':[{'id':'21','title':'讨论区'}],'chat':'-101','checked_at':time.time()+.01}
        state.save_state({'_chat_cache':{'Audit':{'topics':{'-101':cached}}}})
        with patch.object(gui,'call') as call:
            response=self.client.get('/api/topics?account=Audit&chat=-101')
        self.assertEqual(response.status_code,200)
        self.assertTrue(response.json['cached'])
        call.assert_not_called()

    def test_forum_config_requires_topic_and_valid_id(self):
        cfg=copy.deepcopy(FIXTURE);group=cfg['accounts'][0]['groups'][0]
        group.update(is_forum=True,topic='')
        self.assertIn('选择发送话题',config.validate_config(cfg))
        group.update(topic='讨论区',topic_id='21')
        self.assertIsNone(config.validate_config(cfg))
        group['topic_id']='0'
        self.assertIn('topic_id',config.validate_config(cfg))

    def test_manual_task_explicitly_defaults_to_visible_browser(self):
        cfg=copy.deepcopy(FIXTURE);cfg['web_headless']=True;config.save_config(cfg)
        with patch.object(gui,'visible_browser_available',return_value=True):
            self.assertEqual(self.client.post('/api/checkin_now',json={}).status_code,202)
            self.assertTrue(gui.BOT['job']['show_browser'])
            self.client.post('/api/cancel',json={})
            self.assertEqual(self.client.post('/api/checkin_now',json={'show_browser':False}).status_code,202)
            self.assertFalse(gui.BOT['job']['show_browser'])

    def test_manual_task_uses_background_browser_without_a_desktop(self):
        with patch.object(gui,'visible_browser_available',return_value=False):
            for data in ({},{'show_browser':True}):
                self.assertEqual(self.client.post('/api/checkin_now',json=data).status_code,202)
                self.assertFalse(gui.BOT['job']['show_browser'])
                self.client.post('/api/cancel',json={})

    def test_browser_visibility_must_be_a_boolean(self):
        response=self.client.post('/api/checkin_now',json={'show_browser':'false'})
        self.assertEqual(response.status_code,400)
        self.assertFalse(gui.BOT['busy'])

    def test_explicit_empty_account_cannot_expand_to_all_accounts(self):
        for account in ('','  '):
            response=self.client.post('/api/checkin_now',json={'account':account})
            self.assertEqual(response.status_code,400)
            self.assertFalse(gui.BOT['busy'])
            self.assertFalse(gui.TRIGGER['event'].is_set())

    def test_history_retains_unconfirmed_send_warning(self):
        result={'name':'Target','ok':True,'sent':True,'confirm':'unconfirmed','replies':[],
                'error':None,'result_text':'未能登记新消息 ID，发送状态待核对'}
        with patch.object(history,'HISTORY_DIR',self.root/'history'):
            history.append_history('Audit',result)
        path=next((self.root/'history').glob('*.csv'))
        with path.open(encoding='utf-8-sig') as stream:
            rows=list(csv.reader(stream))
        self.assertEqual(rows[1][3],'未确认')
        self.assertIn('发送状态待核对',rows[1][4])

    def test_history_does_not_call_unattributed_feedback_missing(self):
        result={'name':'Target','ok':True,'sent':True,'confirm':'unconfirmed','replies':[],
                'error':None,'evidence':[{'t':'签到成功','source':'unrelated'}]}
        with patch.object(history,'HISTORY_DIR',self.root/'history'):
            history.append_history('Audit',result)
        path=next((self.root/'history').glob('*.csv'))
        with path.open(encoding='utf-8-sig') as stream:
            rows=list(csv.reader(stream))
        self.assertIn('已捕获消息',rows[1][4])
        self.assertIn('归属',rows[1][4])
        self.assertIn('归属',history.build_report('Audit',[result]))

    def test_text_report_shows_failed_action_before_earlier_success_reply(self):
        result={'name':'Target','ok':False,'confirm':'failed','replies':['第一步签到成功'],
                'error':'第二步按钮未找到'}
        report=history.build_report('Audit',[result])
        self.assertIn('第二步按钮未找到',report)
        self.assertNotIn('第一步签到成功',report)

    def test_single_account_and_chat_request_stays_within_configured_account(self):
        cfg=copy.deepcopy(FIXTURE)
        cfg['accounts'].append({'name':'Other','groups':[{'chat':'-202'}]})
        config.save_config(cfg)
        self.assertEqual(self.client.post('/api/checkin_now',json={'account':'Audit','chats':['-202']}).status_code,400)
        self.assertFalse(gui.BOT['busy'])
        accepted=self.client.post('/api/checkin_now',json={'account':'Audit','chats':['-101']})
        self.assertEqual(accepted.status_code,202)
        self.assertEqual(gui.TRIGGER['only'],'Audit')
        self.assertEqual(gui.TRIGGER['chats'],['-101'])

    def test_legacy_result_cannot_be_rechecked_without_message_evidence(self):
        state.save_state({'_last': {'Audit': {'-101': {'date': f'{timeutil.now(FIXTURE):%Y-%m-%d}', 'confirm': 'unconfirmed'}}}})
        response = self.client.post('/api/recheck', json={'account': 'Audit', 'chats': ['-101']})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(gui.BOT['busy'])

    def test_missing_id_send_with_reliable_boundary_can_be_inspected_readonly(self):
        saved={'date':f'{timeutil.now(FIXTURE):%Y-%m-%d}','confirm':'unconfirmed','actions':[{
            'sent':True,'sent_mids':[],'boundary':{'peer':'-101','cutoff':time.time()}}]}
        state.save_state({'_last':{'Audit':{'-101':saved}}})
        self.assertTrue(self.client.get('/api/status').json['accounts'][0]['groups'][0]['can_recheck'])
        response=self.client.post('/api/recheck',json={'account':'Audit','chats':['-101']})
        self.assertEqual(response.status_code,202)
        self.assertEqual(gui.TRIGGER['mode'],'recheck')

    def test_legacy_success_is_labelled_without_fabricating_evidence(self):
        state.save_state({'_last': {'Audit': {'-101': {'date': f'{timeutil.now(FIXTURE):%Y-%m-%d}', 'confirm': 'success', 'detail': 'old text'}}}})
        group = self.client.get('/api/status').json['accounts'][0]['groups'][0]
        self.assertEqual(group['source'], 'legacy')
        self.assertFalse(group['can_recheck'])

    def test_unattributed_success_is_exposed_as_candidate_without_marking_success(self):
        state.save_state({'_last':{'Audit':{'-101':{'date':f'{timeutil.now(FIXTURE):%Y-%m-%d}','confirm':'unconfirmed',
            'evidence':[{'mid':'20','t':'签到成功，积分 +5','source':'unrelated'}]}}}})
        group=self.client.get('/api/status').json['accounts'][0]['groups'][0]
        self.assertEqual(group['confirm'],'unconfirmed')
        self.assertEqual(group['candidate_replies'][0]['mid'],'20')

    def test_previous_day_recheck_cannot_mark_today_done(self):
        previous={'date':'2000-01-01','confirm':'unconfirmed','actions':[{'sent_mids':['5'],'boundary':{'peer':'-101'}}]}
        state.save_state({'_last':{'Audit':{'-101':previous}}})
        response=self.client.post('/api/recheck',json={'account':'Audit','chats':['-101']})
        self.assertEqual(response.status_code,400)
        self.assertFalse(gui.BOT['busy'])

    def test_malformed_requests_are_400(self):
        for endpoint, data in [('/api/checkin_now', []), ('/api/checkin_now', {'account': []}),
                               ('/api/checkin_now', {'chats': []}), ('/api/config', {'accounts': [7]}),
                               ('/api/delete_session', {'account': []}), ('/api/web_login', {'account': []})]:
            with self.subTest(endpoint=endpoint, data=data):
                self.assertEqual(self.client.post(endpoint, json=data).status_code, 400)
        self.assertEqual(self.client.get('/api/stats?days=abc').status_code, 400)

    def test_delete_rejects_path_escape_before_touching_files(self):
        with patch('shutil.rmtree') as delete:
            for name in ('..', '.', '', 'unknown', 'CON', '../Audit'):
                self.assertEqual(self.client.post('/api/delete_session', json={'account': name}).status_code, 400)
            delete.assert_not_called()

    def test_last_account_can_be_deleted_with_session(self):
        profile = web_engine.PROFILES_DIR/'Audit'
        profile.mkdir(parents=True)
        (profile/'dummy.txt').write_text('fixture')
        response = self.client.post('/api/delete_account', json={'account': 'Audit'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(config.load_config()['accounts'], [])
        self.assertFalse(profile.exists())

    def test_failed_account_delete_rolls_back_session_and_configuration(self):
        profile = web_engine.PROFILES_DIR/'Audit'
        profile.mkdir(parents=True)
        (profile/'dummy.txt').write_text('fixture')
        with patch.object(gui, 'save_config', side_effect=OSError('disk unavailable')):
            response = self.client.post('/api/delete_account', json={'account': 'Audit'})
        self.assertEqual(response.status_code, 503)
        self.assertTrue((profile/'dummy.txt').exists())
        self.assertEqual(config.load_config()['accounts'][0]['name'], 'Audit')

    def test_token_required_for_mutations_but_assets_are_public(self):
        cfg = copy.deepcopy(FIXTURE)
        cfg['gui_token'] = 'test-secret'
        config.save_config(cfg)
        self.assertEqual(self.client.get('/api/config').status_code, 401)
        self.assertEqual(self.client.post('/api/delete_session', json={'account': 'Audit'}).status_code, 401)
        with self.client.get('/static/app.js') as response:
            self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get('/api/config', headers={'X-Token': 'test-secret'}).status_code, 200)

    def test_revision_conflict_does_not_overwrite_config(self):
        first = self.client.get('/api/config').json
        altered = copy.deepcopy(FIXTURE)
        altered['reply_wait_seconds'] = 12
        config.save_config(altered)
        response = self.client.post('/api/config', json={'cfg': FIXTURE, 'revision': first['_revision']})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(config.load_config()['reply_wait_seconds'], 12)

    def test_full_group_fields_survive_save(self):
        response = self.client.post('/api/config', json={'cfg': FIXTURE})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(config.load_config(), FIXTURE)

    def test_rename_preserves_daily_state_and_cache(self):
        today = f'{timeutil.now(FIXTURE):%Y-%m-%d}'
        state.save_state({'Audit': {'-101': today}, '_last': {'Audit': {'-101': {'date': today}}}, '_chat_cache': {'Audit': {'lists': {}}}})
        changed = copy.deepcopy(FIXTURE)
        changed['accounts'][0]['name'] = 'Renamed'
        response = self.client.post('/api/config', json={'cfg': changed, 'renames': {'Audit': 'Renamed'}})
        self.assertEqual(response.status_code, 200)
        result = state.load_state()
        self.assertEqual(result['Renamed']['-101'], today)
        self.assertIn('Renamed', result['_last'])
        self.assertIn('Renamed', result['_chat_cache'])

    def test_state_errors_take_priority_and_full_evidence_is_saved(self):
        value = {}
        state.record_last(value, 'Audit', '-101', {'ok': False, 'confirm': 'failed', 'sent': False,
                          'error': 'Wrong destination', 'result_text': 'unrelated success', 'replies': ['ad text'],
                          'expected_peer': '-101', 'actual_peer': '-999'})
        self.assertEqual(state.load_state()['_last']['Audit']['-101']['detail'], 'Wrong destination')
        self.assertIs(value['_last']['Audit']['-101']['sent'], False)

    def test_state_recovers_from_backup_or_fails_closed(self):
        state.save_state({'Audit': {'-101': 'today'}})
        state.STATE_PATH.write_text('{broken', encoding='utf-8')
        self.assertEqual(state.load_state()['Audit']['-101'], 'today')
        state.STATE_PATH.with_suffix('.json.bak').write_text('{broken', encoding='utf-8')
        with self.assertRaises(RuntimeError): state.load_state()

    def test_invalid_names_types_and_ranges(self):
        for name in ('..', '.', '_last', 'CON', 'LPT1.txt', 'bad.'):
            cfg = {'accounts': [{'name': name, 'groups': []}]}
            self.assertIsNotNone(config.validate_config(cfg), name)
        cfg = {'accounts': [{'name': 'A', 'groups': []}, {'name': 'a', 'groups': []}]}
        self.assertIn('冲突', config.validate_config(cfg))
        for value in (-1, [3,1], float('nan'), [0, float('inf')]):
            self.assertIsNotNone(config.validate_config({**FIXTURE, 'group_delay_seconds': value}))

    def test_unrelated_reply_cannot_confirm_and_no_implicit_keyword_overwrite(self):
        self.assertEqual(judge_replies({}, {}, ['签到成功'], []), 'unconfirmed')
        cfg = {'accounts': [{'name': 'A', 'groups': [{'chat': '-101', 'success_keywords': ['OLD']}]},
                            {'name': 'B', 'groups': [{'chat': '-101', 'success_keywords': ['NEW']}]}]}
        config.save_config(cfg)
        self.assertEqual(config.load_config()['accounts'][1]['groups'][0]['success_keywords'], ['NEW'])

    def test_file_lock_releases_without_killing_other_process(self):
        lock = FileLock(self.root/'execution.lock').acquire()
        try:
            with self.assertRaises(RuntimeError): FileLock(self.root/'execution.lock').acquire()
        finally:
            lock.release()
        with FileLock(self.root/'execution.lock'): pass


    def test_api_explains_rule_mismatch_without_modifying_result(self):
        cfg=copy.deepcopy(FIXTURE);cfg['accounts'][0]['groups'][0]['success_keywords']=['专属完成回执']
        config.save_config(cfg)
        result=ResultJudgementTests().pending()
        state.record_last({},'Audit','-101',{**result,'sent':True,'replies':['签到成功，奖励已发放']})
        before=state.load_state()
        row=self.client.get('/api/status').json['accounts'][0]['groups'][0]
        self.assertEqual(row['confirm'],'unconfirmed')
        self.assertEqual(row['feedback_hint']['code'],'rule_mismatch')
        self.assertTrue(row['can_recheck'])
        self.assertEqual(state.load_state(),before)


class FakeEngine:
    confirmation = ['签到成功']
    fail_open = False
    fail_launch = False
    click_ok = True
    instances = []

    def __init__(self, account, cfg):
        self.name=account['name']; self.last_sent_mids=set(); self.last_replied=[]; self.last_evidence=[]
        self.sent_count=0; self.watch_count=0; self._expected_peer='-101'; self._last_actual_peer='-101'
        self.instances.append(self)
        self.last_draft_warning=None

    @asynccontextmanager
    async def preserve_draft(self):
        yield

    async def launch(self):
        if self.fail_launch: raise RuntimeError('Browser unavailable')
    async def close(self): pass
    async def ensure_login(self): pass
    async def is_logged_in(self): return True
    async def probe_chat(self,chat,*_):return {'chat':chat,'ok':True,'elapsed':0}
    async def open_chat(self, *args):
        if self.fail_open: raise RuntimeError('Wrong destination; not sent')
    async def assert_destination(self): return '-101'
    async def _scroll_chat_bottom(self): pass
    async def collect_feedback_history(self, *_):return {'items':[],'aliases':[]}
    async def recover_sent_mids(self, *_):return {'sent_mids':[],'evidence':[]}
    async def opened_chat_info(self): return {'pid':'-101','title':'Verified title'}
    async def snapshot_incoming(self, *_): return {'seen': set(), 'cutoff': time.time(), 'peer':'-101'}
    async def send_text(self, *_):
        if getattr(self,'before_send',None):await self.before_send()
        self.sent_count+=1
        self.last_sent_mids.add(str(self.sent_count))
    send_image=send_text
    async def click_button(self, *_): return self.click_ok
    async def watch_new_incoming(self, *_, **kwargs):
        self.watch_count+=1
        self.last_replied=list(self.confirmation) if self.watch_count==1 else []
        self.last_evidence=[{'mid':'42','t':'签到成功','source':'reply_to_sent'}] if self.last_replied else []
        return self.last_replied


class RunnerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        FakeEngine.instances=[];FakeEngine.fail_open=False;FakeEngine.fail_launch=False;FakeEngine.click_ok=True
        self.patches=[patch.object(web_engine,'WebEngine',FakeEngine), patch.object(state,'save_state'),
                      patch.object(runner,'append_history'), patch.object(runner,'record_title')]
        for item in self.patches: item.start()
        runner.CAPTURE['items']=[]
        self.today=f'{runner.local_now():%Y-%m-%d}'

    async def asyncTearDown(self):
        for item in reversed(self.patches): item.stop()

    async def execute(self, groups, settings=None):
        value={}
        result=await runner._web_account_worker({'name':'Audit','groups':groups}, {'reply_wait_seconds':.01,**(settings or {})}, value,self.today,0,0,.01,None)
        return result,value

    async def test_dispatch_intent_is_durable_before_a_hard_exit(self):
        class SimulatedCrash(BaseException):pass
        value={};saved=[];engine=FakeEngine({'name':'Audit'}, {})
        async def crash(*args):
            await engine.before_send()
            raise SimulatedCrash()
        engine.send_text=crash
        with patch.object(state,'save_state',side_effect=lambda value:saved.append(copy.deepcopy(value))):
            with self.assertRaises(SimulatedCrash):
                await runner._send_group_actions(engine,value,'Audit',{'chat':'-101','message':'签到'},{},0,0)
        recovered=saved[-1]
        self.assertEqual(recovered['Audit']['-101'],self.today)
        self.assertEqual(recovered['_last']['Audit']['-101']['confirm'],'unconfirmed')
        self.assertIsNone(recovered['_last']['Audit']['-101']['sent'])
        self.assertEqual(engine.sent_count,0)
        self.assertIsNone(engine.before_send)
        json.dumps(recovered)

    async def test_outgoing_ids_are_saved_before_waiting_for_feedback(self):
        value={};engine=FakeEngine({'name':'Audit'}, {});original=engine.watch_new_incoming;observed=[]
        async def watch(*args,**kwargs):
            observed.append(copy.deepcopy(value['_last']['Audit']['-101']))
            return await original(*args,**kwargs)
        engine.watch_new_incoming=watch
        await runner._send_group_actions(engine,value,'Audit',{'chat':'-101','message':'签到'},{},0,0)
        self.assertTrue(observed[0]['sent'])
        self.assertEqual(observed[0]['actions'][0]['sent_mids'],['1'])
        self.assertEqual(observed[0]['confirm'],'unconfirmed')

    async def test_button_only_uses_popup_as_feedback_without_sending_a_message(self):
        value={};engine=FakeEngine({'name':'Audit'}, {})
        group={'chat':'701','method':'button_only','click_button':'示例签到'}

        async def click(*args):
            self.assertIsNotNone(engine.before_send)
            await engine.before_send()
            self.assertIsNone(value['_last']['Audit']['701']['sent'])
            return '30'

        async def popup(seconds):
            self.assertTrue(value['_last']['Audit']['701']['sent'])
            return '签到成功，获得 8 积分'

        engine.click_existing_button=click
        engine.read_button_popup=popup
        _,actions,_,_=await runner._send_group_actions(engine,value,'Audit',group,{},0,0)
        result=runner._result(group,actions,engine)
        self.assertEqual(engine.sent_count,0)
        self.assertEqual(result['confirm'],'success')
        self.assertTrue(result['clicked'])
        self.assertEqual(result['source'],'button_popup')
        self.assertEqual(result['evidence'][0]['mid'],'30')
        self.assertEqual(result['replies'],['签到成功，获得 8 积分'])

    async def test_final_result_and_processed_date_are_saved_together_once(self):
        value={};saved=[]
        result={'chat':'-101','name':'Fixture','ok':True,'confirm':'success','sent':True,'error':None,'replies':['签到成功']}
        with patch.object(state,'save_state',side_effect=lambda value:saved.append(copy.deepcopy(value))):
            runner._store(value,'Audit',{'chat':'-101'},result,self.today)
        self.assertEqual(len(saved),1)
        self.assertEqual(saved[0]['Audit']['-101'],self.today)
        self.assertEqual(saved[0]['_last']['Audit']['-101']['confirm'],'success')

    async def test_latest_message_preparation_counts_towards_the_send_interval(self):
        from types import SimpleNamespace
        clock=SimpleNamespace(value=0);events=[];engine=FakeEngine({'name':'Audit'},{});engine._next_send_at=10
        snapshot=engine.snapshot_incoming;send=engine.send_text
        async def prepare(*args):
            events.append(('prepare',clock.value));clock.value+=6
            return await snapshot(*args)
        async def wait(deadline):events.append(('wait',deadline-clock.value));clock.value=max(clock.value,deadline)
        async def dispatch(*args):events.append(('send',clock.value));return await send(*args)
        engine.snapshot_incoming=prepare;engine.send_text=dispatch
        with patch.object(runner,'time',SimpleNamespace(monotonic=lambda:clock.value)),patch.object(runner,'_wait_until',side_effect=wait):
            await runner._send_group_actions(engine,{},'Audit',{'chat':'-101'},{},0,0)
        self.assertEqual(events,[('prepare',0),('wait',4),('send',10)])

    async def test_failed_intent_write_prevents_dispatch(self):
        value={};engine=FakeEngine({'name':'Audit'}, {})
        with patch.object(state,'save_state',side_effect=OSError('fixture storage failure')):
            outcome=await runner._send_group_actions(engine,value,'Audit',{'chat':'-101','message':'签到'},{},0,0)
        self.assertEqual(engine.sent_count,0)
        self.assertFalse(outcome[1][0]['sent'])
        self.assertIn('storage failure',outcome[1][0]['error'])

    async def test_next_chat_opens_immediately_while_send_interval_is_preserved(self):
        events=[];original_send=FakeEngine.send_text;original_watch=FakeEngine.watch_new_incoming
        async def opened(engine,*args):events.append(('open',time.monotonic()))
        async def sent(engine,*args):
            await original_send(engine,*args)
            engine.send_started_monotonic=time.monotonic()
            events.append(('send',engine.send_started_monotonic))
        async def watched(engine,*args,**kwargs):
            await asyncio.sleep(.03)
            result=await original_watch(engine,*args,**kwargs)
            events.append(('feedback',time.monotonic()))
            return result
        with patch.object(FakeEngine,'open_chat',opened),patch.object(FakeEngine,'send_text',sent),patch.object(FakeEngine,'watch_new_incoming',watched):
            await runner._web_account_worker({'name':'Audit','groups':[{'chat':'-101'},{'chat':'-102'}]}, {},{},self.today,.3,.3,.01,None)
        self.assertEqual([kind for kind,_ in events],['open','send','feedback','open','send','feedback'])
        self.assertLess(events[3][1]-events[2][1],.1)
        self.assertGreaterEqual(events[4][1]-events[1][1],.3)

    async def test_open_failure_is_persisted_without_waiting_for_feedback(self):
        FakeEngine.fail_open=True
        retry,value=await self.execute([{'chat':'-101','title':'Target'}])
        self.assertEqual(retry, {'Audit':['-101']})
        self.assertEqual(value['_last']['Audit']['-101']['confirm'],'failed')
        self.assertIn('Wrong destination', value['_last']['Audit']['-101']['error'])
        self.assertEqual(FakeEngine.instances[0].watch_count,0)
        self.assertEqual(FakeEngine.instances[0].sent_count,0)

    async def test_later_preparation_failure_keeps_previous_send_evidence(self):
        boundary={'seen':[], 'cutoff':time.time(), 'peer':'-101'}
        with patch.object(FakeEngine,'snapshot_incoming',side_effect=[boundary,RuntimeError('history not ready')]):
            _,value=await self.execute([{'chat':'-101','actions':[{'message':'first'},{'message':'second'}]}])
        result=value['_last']['Audit']['-101']
        self.assertTrue(result['sent'])
        self.assertEqual(result['confirm'],'failed')
        self.assertEqual(len(result['actions']),2)
        self.assertEqual(result['actions'][0]['sent_mids'],['1'])
        self.assertFalse(result['actions'][1]['sent'])
        self.assertIn('history not ready',result['error'])
        self.assertEqual(value['Audit']['-101'],self.today)
        self.assertEqual(FakeEngine.instances[0].sent_count,1)

    async def test_cancel_during_later_preparation_keeps_previous_send(self):
        value={};account={'name':'Audit','groups':[{'chat':'-101','actions':[{'message':'first'},{'message':'second'}]}]}
        with patch.object(FakeEngine,'snapshot_incoming',side_effect=[{'seen':[],'cutoff':time.time(),'peer':'-101'},asyncio.CancelledError()]):
            with self.assertRaises(asyncio.CancelledError):
                await runner._web_account_worker(account,{},value,self.today,0,0,.01,None)
        self.assertTrue(value['_last']['Audit']['-101']['sent'])
        self.assertEqual(value['_last']['Audit']['-101']['actions'][0]['sent_mids'],['1'])
        self.assertEqual(FakeEngine.instances[0].sent_count,1)

    async def test_single_chat_probe_does_not_visit_unselected_groups(self):
        account={'name':'Audit','groups':[{'chat':'-101'},{'chat':'-102'}]}
        result=await runner._probe_account(account,{},['-102'])
        self.assertEqual([row['chat'] for row in result['chats']],['-102'])
        self.assertEqual(FakeEngine.instances[0].sent_count,0)

    async def test_second_pass_does_not_put_runtime_sets_in_persisted_state(self):
        async def watch(engine,boundary,*args,**kwargs):
            engine.watch_count+=1;boundary['seen']=set(boundary.get('seen',[]))
            boundary['seen'].add('502')
            engine.last_replied=['签到成功'] if engine.watch_count>1 else []
            engine.last_evidence=[]
            return engine.last_replied
        with patch.object(FakeEngine,'watch_new_incoming',watch),patch.object(state,'save_state',side_effect=lambda value:json.dumps(value)):
            _,value=await self.execute([{'chat':'-101'}],{'reply_second_pass':True})
        self.assertEqual(value['_last']['Audit']['-101']['confirm'],'success')
        self.assertEqual(FakeEngine.instances[0].sent_count,1)
        self.assertEqual(FakeEngine.instances[0].watch_count,2)
        json.dumps(value)

    async def test_failed_recheck_does_not_mutate_previous_result(self):
        previous={'actions':[{'confirm':'unconfirmed','sent':True,'sent_mids':['501'],
                             'boundary':{'peer':'-101','seen':['100']}}]}
        before=copy.deepcopy(previous)
        async def failed_watch(engine,boundary,*args,**kwargs):
            boundary['seen']=set(boundary['seen']);boundary['seen'].add('502')
            raise RuntimeError('page disconnected')
        engine=FakeEngine({'name':'Audit'}, {})
        with patch.object(FakeEngine,'watch_new_incoming',failed_watch),self.assertRaisesRegex(RuntimeError,'disconnected'):
            await runner._recheck(engine,{'chat':'-101'},previous,{})
        self.assertEqual(previous,before)
        json.dumps(previous)

    async def test_readonly_recheck_corrects_keyword_failure_without_resending(self):
        prompt = ResultJudgementTests.prompt
        previous={'actions':[{'ok':True,'confirm':'failed','sent':True,'sent_mids':['501'],
                  'error':None,'clicked':True,'with_image':False,'replies':[prompt],
                  'trusted_replies':[prompt],'evidence':[],
                  'boundary':{'peer':'-101','seen':[],'cutoff':time.time()}}]}
        before=copy.deepcopy(previous)
        engine=FakeEngine({'name':'Audit'}, {})
        result=await runner._recheck(engine,{'chat':'-101'},previous,{})
        self.assertEqual(result['confirm'],'success')
        self.assertEqual(engine.sent_count,0)
        self.assertEqual(engine.watch_count,1)
        self.assertEqual(previous,before)

    async def test_recheck_preserves_incomplete_button_error(self):
        previous={'actions':[{'ok':False,'confirm':'failed','sent':True,'sent_mids':['501'],
                  'error':'Required button not found','clicked':False,'with_image':False,'replies':[],'trusted_replies':[],'evidence':[],
                  'boundary':{'peer':'-101','seen':[],'cutoff':time.time()}}]}
        engine=FakeEngine({'name':'Audit'}, {})
        result=await runner._recheck(engine,{'chat':'-101'},previous,{})
        self.assertEqual(result['confirm'],'failed')
        self.assertEqual(engine.watch_count,0)
        self.assertEqual(engine.sent_count,0)

    async def test_readonly_recheck_recovers_missing_id_without_sending(self):
        previous={'actions':[{'ok':True,'confirm':'unconfirmed','sent':True,'sent_mids':[],'error':None,'clicked':False,'with_image':False,
            'replies':[],'trusted_replies':[],'evidence':[],
            'boundary':{'peer':'-101','cutoff':time.time()}}]}
        before=copy.deepcopy(previous);engine=FakeEngine({'name':'Audit'}, {})
        with patch.object(engine,'recover_sent_mids',AsyncMock(return_value={'sent_mids':['501'],'evidence':[],'source':'account_mention_reply'})):
            result=await runner._recheck(engine,{'chat':'-101','message':'签到'},previous,{})
        self.assertEqual(result['confirm'],'success')
        self.assertEqual(result['actions'][0]['sent_mids'],['501'])
        self.assertEqual(engine.sent_count,0)
        self.assertEqual(previous,before)

    async def test_readonly_missing_id_remains_pending_when_recovery_is_ambiguous(self):
        previous={'actions':[{'ok':True,'confirm':'unconfirmed','sent':True,'sent_mids':[],'error':None,'clicked':False,'with_image':False,
            'replies':[],'trusted_replies':[],'evidence':[],
            'boundary':{'peer':'-101','cutoff':time.time()}}]}
        engine=FakeEngine({'name':'Audit'}, {})
        result=await runner._recheck(engine,{'chat':'-101'},previous,{})
        self.assertEqual(result['confirm'],'unconfirmed')
        self.assertEqual(engine.sent_count,0)
        self.assertEqual(engine.watch_count,0)

    async def test_feedback_completion_uses_group_keywords_and_trusted_pool(self):
        engine=FakeEngine({'name':'Audit'}, {})
        with patch.object(engine,'watch_new_incoming',new=AsyncMock(return_value=[])) as watch:
            await runner._watch_feedback(engine,{}, {'chat':'-101','success_keywords':['奖励入账']},{},sent_mids=['501'])
        complete=watch.call_args.kwargs['is_complete']
        self.assertFalse(complete([]))
        self.assertFalse(complete(['正在处理请求']))
        self.assertTrue(complete(['奖励入账']))

    async def test_uncertain_command_does_not_complete_required_buttons(self):
        async def uncertain(engine,*_):
            if engine.before_send:await engine.before_send()
            engine.sent_count+=1;engine.last_sent_mids.add('501')
            error=RuntimeError('Receipt pending');error.sent=error.uncertain=True
            raise error
        with patch.object(FakeEngine,'send_text',uncertain):
            _,value=await self.execute([{'chat':'-101','method':'command_button','message':'/checkin','click_button':'Confirm'}])
        action=value['_last']['Audit']['-101']['actions'][0]
        self.assertEqual(action['confirm'],'unconfirmed')
        self.assertFalse(action['buttons_complete'])
        self.assertFalse(action['clicked'])
        self.assertEqual(FakeEngine.instances[0].sent_count,1)
        self.assertIn('必需按钮',action['warning'])

    async def test_legacy_uncertain_button_cannot_be_completed_by_readonly_feedback(self):
        previous={'actions':[{'ok':True,'confirm':'unconfirmed','sent':True,'sent_mids':['501'],
                  'error':None,'clicked':False,'with_image':False,'replies':[],
                  'trusted_replies':[],'evidence':[],
                  'boundary':{'peer':'-101','seen':[],'cutoff':time.time()}}]}
        for old_confirm in ('unconfirmed','success'):
            with self.subTest(old_confirm=old_confirm):
                previous['actions'][0]['confirm']=old_confirm
                engine=FakeEngine({'name':'Audit'}, {})
                result=await runner._recheck(engine,{'chat':'-101','method':'command_button','click_button':'Confirm'},previous,{})
                self.assertEqual(result['confirm'],'unconfirmed')
                self.assertEqual(result['actions'][0]['confirm'],'unconfirmed')
                self.assertFalse(result['actions'][0]['buttons_complete'])
                self.assertEqual(engine.sent_count,0)
                self.assertNotIn('buttons_complete',previous['actions'][0])

    async def test_completed_button_sequence_is_recorded(self):
        _,value=await self.execute([{'chat':'-101','method':'command_button','message':'/checkin','click_button':['Confirm','Claim']}])
        action=value['_last']['Audit']['-101']['actions'][0]
        self.assertEqual(action['confirm'],'success')
        self.assertTrue(action['buttons_complete'])

    async def test_single_account_round_does_not_launch_other_account_with_same_chat(self):
        cfg={'group_delay_seconds':0,'accounts':[
            {'name':'Audit','groups':[{'chat':'-101'},{'chat':'-102'}]},
            {'name':'Other','groups':[{'chat':'-101'}]}]}
        with tempfile.TemporaryDirectory(prefix='scope-',dir=ROOT/'audit') as directory:
            with patch.object(runner,'BASE_DIR',Path(directory)),patch.object(runner,'load_state',return_value={}),patch.object(runner,'save_capture'):
                await runner.run_web_round(cfg,{},only='Audit',chats=['-101'])
        self.assertEqual([engine.name for engine in FakeEngine.instances],['Audit'])
        self.assertEqual(FakeEngine.instances[0].sent_count,1)

    async def test_single_account_default_skips_processed_chats_but_explicit_chat_can_run(self):
        account={'name':'Audit','groups':[{'chat':'-101'},{'chat':'-102'}]}
        value={'Audit':{'-101':self.today}}
        await runner._web_account_worker(account,{},value,self.today,0,0,.01,None)
        self.assertEqual(FakeEngine.instances[0].sent_count,1)
        await runner._web_account_worker(account,{},value,self.today,0,0,.01,['-101'])
        self.assertEqual(FakeEngine.instances[1].sent_count,1)

    async def test_startup_failure_records_every_target(self):
        FakeEngine.fail_launch=True
        retry,value=await self.execute([{'chat':'-101'},{'chat':'-102'}])
        self.assertEqual(len(retry['Audit']),2)
        self.assertEqual(len(value['_last']['Audit']),2)

    async def test_required_button_failure_is_failed_after_send_and_no_watch(self):
        FakeEngine.click_ok=False
        retry,value=await self.execute([{'chat':'-101','method':'command_button','message':'/checkin','click_button':'Confirm'}])
        last=value['_last']['Audit']['-101']
        self.assertEqual(last['confirm'],'failed')
        self.assertTrue(last['sent'])
        self.assertIn('Confirm',last['error'])
        self.assertEqual(FakeEngine.instances[0].watch_count,0)

    async def test_missing_outgoing_id_still_collects_feedback_and_stops_dependent_send(self):
        error=RuntimeError('command deleted too quickly');error.sent=True;error.uncertain=True
        async def feedback(engine,*_,**kwargs):
            engine.watch_count+=1;engine.last_replied=[];engine.last_evidence=[]
            return ['unrelated message']
        with patch.object(FakeEngine,'send_text',side_effect=error) as send,patch.object(FakeEngine,'watch_new_incoming',feedback):
            _,value=await self.execute([{'chat':'-101','actions':[{'message':'One'},{'message':'Two'}]}])
        last=value['_last']['Audit']['-101']
        self.assertEqual(last['confirm'],'unconfirmed')
        self.assertTrue(last['sent'])
        self.assertEqual(FakeEngine.instances[0].watch_count,1)
        self.assertEqual(send.call_count,1)
        self.assertIn('deleted',last['actions'][0]['warning'])

    async def test_cancel_during_uncertain_send_feedback_remains_recheckable(self):
        value={};engine=FakeEngine({'name':'Audit'}, {});original_send=engine.send_text
        async def uncertain(*args):
            await original_send(*args)
            error=RuntimeError('fixture acknowledgement lost');error.sent=error.uncertain=True
            raise error
        engine.send_text=uncertain
        with patch.object(engine,'watch_new_incoming',side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await runner._send_group_actions(engine,value,'Audit',{'chat':'-101'},{},0,0)
        last=value['_last']['Audit']['-101']
        self.assertEqual(last['confirm'],'unconfirmed')
        self.assertTrue(last['sent'])
        self.assertEqual(last['actions'][0]['confirm'],'unconfirmed')
        self.assertEqual(last['actions'][0]['sent_mids'],['1'])
        self.assertEqual(value['Audit']['-101'],self.today)

    async def test_shared_success_retains_source_chat_and_feedback(self):
        value={'_last':{'Audit':{'-102':{'date':self.today,'confirm':'success','name':'Actual bot','replies':['签到成功 +5'],'evidence':[{'mid':'123'}]}}}}
        saved=[]
        with patch.object(state,'save_state',side_effect=lambda value:saved.append(copy.deepcopy(value))):
            runner.share_result_to_members(value,'Audit',self.today,'Shared',[{'chat':'-101'},{'chat':'-102'}],'-102')
        self.assertEqual(len(saved),1)
        self.assertEqual(saved[0]['Audit']['-101'],self.today)
        self.assertEqual(saved[0]['_last']['Audit']['-101']['source'],'shared')
        result=value['_last']['Audit']['-101']
        self.assertEqual(result['shared_from'],{'chat':'-102','name':'Actual bot'})
        self.assertIn('签到成功 +5',result['replies'])
        self.assertEqual(result['evidence'],[{'mid':'123'}])

    async def test_multi_action_requires_confirmation_for_every_action(self):
        _,value=await self.execute([{'chat':'-101','actions':[{'method':'text','message':'One'},{'method':'text','message':'Two'}]}])
        last=value['_last']['Audit']['-101']
        self.assertEqual(last['confirm'],'unconfirmed')
        self.assertEqual([a['confirm'] for a in last['actions']],['success','unconfirmed'])

    async def test_cancellation_closes_browser_and_propagates(self):
        with patch.object(FakeEngine,'send_text',side_effect=asyncio.CancelledError), patch.object(FakeEngine,'close',new_callable=AsyncMock) as close:
            with self.assertRaises(asyncio.CancelledError): await self.execute([{'chat':'-101'}])
            close.assert_awaited_once()

    async def test_shared_success_overrides_previously_sent_failed_member(self):
        value={'Audit':{'-101':self.today},'_last':{'Audit':{'-101':{'date':self.today,'confirm':'failed','sent':True}}}}
        runner.share_result_to_members(value,'Audit',self.today,'Shared',[{'chat':'-101'},{'chat':'-102'}],'-102')
        last=value['_last']['Audit']['-101']
        self.assertEqual(last['confirm'],'success')
        self.assertEqual(last['source'],'shared')
        self.assertTrue(last['sent'])

    async def test_worker_exception_is_not_reported_as_empty_success(self):
        with tempfile.TemporaryDirectory(prefix='round-',dir=ROOT/'audit') as directory:
            with patch.object(runner,'BASE_DIR',Path(directory)),patch.object(runner,'load_state',return_value={}),patch.object(runner,'prune_state'),patch.object(runner,'save_capture'),patch.object(runner,'_web_account_worker',side_effect=RuntimeError('worker crashed')):
                with self.assertRaisesRegex(RuntimeError,'worker crashed'):
                    await runner.run_web_round(FIXTURE,{})

    async def test_first_two_accounts_are_staggered(self):
        started=[]
        async def worker(account,*args):
            started.append(time.monotonic())
            return {}
        cfg={'accounts':[{'name':name,'groups':[{'chat':'-101'}]} for name in ('A','B')],'account_delay_seconds':.03}
        with tempfile.TemporaryDirectory(prefix='round-',dir=ROOT/'audit') as directory:
            with patch.object(runner,'BASE_DIR',Path(directory)),patch.object(runner,'load_state',return_value={}),patch.object(runner,'prune_state'),patch.object(runner,'save_capture'),patch.object(runner,'_web_account_worker',worker):
                await runner.run_web_round(cfg,{})
        self.assertGreaterEqual(started[1]-started[0],.025)


class MobileAndRemoteRoutesTests(unittest.TestCase):
    def test_mobile_routes_manifest_and_remote_info_auth(self):
        with tempfile.TemporaryDirectory(prefix='mobile-routes-') as directory:
            root = Path(directory)
            (root / 'data' / 'locks').mkdir(parents=True)
            cfg = copy.deepcopy(FIXTURE)
            with patch.object(config, 'BASE_DIR', root), \
                 patch.object(config, 'CONFIG_PATH', root / 'config.yaml'), \
                 patch.object(gui, 'BASE_DIR', root), \
                 patch.object(gui, 'CONFIG_PATH', root / 'config.yaml'), \
                 patch.dict(gui._RUNTIME_LISTEN, {'host': '127.0.0.1', 'port': 8577, 'token': ''}):
                config.save_config(cfg)
                client = gui.app.test_client()

                res_m = client.get('/m')
                self.assertEqual(res_m.status_code, 200)
                body_m = res_m.get_data(as_text=True)
                self.assertIn('id="m-tabbar"', body_m)
                self.assertIn('/static/design-tokens.css', body_m)
                self.assertIn('/static/mobile.js', body_m)
                self.assertEqual(res_m.headers.get('Cache-Control'), 'no-store')

                res_red = client.get('/mobile')
                self.assertEqual(res_red.status_code, 302)
                self.assertTrue(res_red.headers.get('Location', '').endswith('/m'))

                res_mf = client.get('/manifest.webmanifest')
                self.assertEqual(res_mf.status_code, 200)
                manifest = json.loads(res_mf.get_data(as_text=True))
                self.assertEqual(manifest['start_url'], '/m')
                self.assertEqual(manifest['display'], 'standalone')

                res_info = client.get('/api/remote-info')
                self.assertEqual(res_info.status_code, 200)
                info = res_info.get_json()
                self.assertTrue(info['ok'])
                self.assertTrue(info['is_loopback'])
                self.assertFalse(info['token_required'])
                self.assertIn('http://127.0.0.1:8577/m', info['suggested_urls'])

                with patch.dict(os.environ, {'CHECKIN_GUI_TOKEN': 'demo-secret-tok'}):
                    denied = client.get('/api/remote-info')
                    self.assertEqual(denied.status_code, 401)
                    allowed = client.get('/api/remote-info', headers={'X-Token': 'demo-secret-tok'})
                    self.assertEqual(allowed.status_code, 200)
                    self.assertTrue(allowed.get_json()['token_required'])


class V1110AuditRegressionTests(unittest.TestCase):
    def test_has_telegram_auth_storage_rejects_bare_dcId(self):
        from core import migration

        self.assertFalse(migration.has_telegram_auth_storage({'account1': '{"dcId": 5}'}))
        self.assertTrue(migration.has_telegram_auth_storage({'account1': '{"userId": 712345678, "dcId": 5}'}))

    def test_api_delete_account_failure_preserves_rollback_and_config_save_cleans_uid_cache(self):
        from core import messager
        from tests import auth_helpers

        with tempfile.TemporaryDirectory(prefix='v1110-gui-reg-') as directory:
            root = Path(directory)
            profiles = root / 'data' / 'web_profiles'
            profiles.mkdir(parents=True)
            (root / 'data' / 'locks').mkdir(parents=True)
            cfg = {'accounts': [{'name': 'AcctA', 'groups': [{'chat': '-101', 'method': 'text', 'message': '签到'}]}, {'name': 'AcctB', 'groups': [{'chat': '-102', 'method': 'text', 'message': '签到'}]}]}
            with patch.object(config, 'BASE_DIR', root), \
                 patch.object(config, 'CONFIG_PATH', root / 'config.yaml'), \
                 patch.object(state, 'STATE_PATH', root / 'state.json'), \
                 patch.object(gui, 'BASE_DIR', root), \
                 patch.object(gui, 'CONFIG_PATH', root / 'config.yaml'), \
                 patch.object(web_engine, 'PROFILES_DIR', profiles), \
                 patch.object(gui, 'load_state', return_value={}), \
                 patch.object(gui, 'save_state', lambda s: None), \
                 patch.object(gui, '_RUNTIME_LISTEN', {'host': '127.0.0.1', 'port': 8577, 'token': ''}), \
                 auth_helpers.public_key_patcher():
                config.save_config(cfg)
                gui._invalidate_cfg_cache()
                sa = config.safe_name('AcctA')
                sb = config.safe_name('AcctB')
                (profiles / f'{sa}.loggedin').write_text('1', encoding='utf-8')
                (profiles / f'{sa}.uid.json').write_text('{"uid":"711111111"}', encoding='utf-8')
                (profiles / f'{sb}.uid.json').write_text('{"uid":"722222222"}', encoding='utf-8')
                imsg = messager.MessagerService(gui.read_cfg, lambda: False, base_dir=root, recover_on_init=False)
                client = gui.app.test_client()
                with patch.object(gui, 'MESSAGER', imsg):
                    with patch.object(imsg, 'remove_account', side_effect=RuntimeError('remove hook fail')), \
                         patch.object(gui.shutil, 'rmtree') as rmtree_mock:
                        r_fail = client.post('/api/delete_account', json={'account': 'AcctA', 'revision': gui.revision(gui.read_cfg())})
                        self.assertEqual(r_fail.status_code, 409)
                        rmtree_mock.assert_not_called()
                    # Rollback must have restored session marker AND .uid.json
                    self.assertTrue((profiles / f'{sa}.loggedin').is_file())
                    self.assertTrue((profiles / f'{sa}.uid.json').is_file())

                    # Removing AcctB via /api/config failure rolls back .uid.json, then success deletes it
                    with patch.object(imsg, 'apply_account_changes', side_effect=RuntimeError('apply fail')):
                        r_cfg_fail = client.post('/api/config', json={'accounts': [cfg['accounts'][0]], 'revision': gui.revision(gui.read_cfg())})
                        self.assertEqual(r_cfg_fail.status_code, 409)
                        self.assertTrue((profiles / f'{sb}.uid.json').is_file())

                    r_cfg_ok = client.post('/api/config', json={'accounts': [cfg['accounts'][0]], 'revision': gui.revision(gui.read_cfg())})
                    self.assertEqual(r_cfg_ok.status_code, 200)
                    self.assertFalse((profiles / f'{sb}.uid.json').exists())

    def test_api_cloud_import_invalidates_auth_caches_and_upload_enforces_byte_limit(self):
        import io
        from core import messager
        from tests import auth_helpers

        with tempfile.TemporaryDirectory(prefix='v1110-imp-') as directory:
            root = Path(directory)
            (root / 'data' / 'locks').mkdir(parents=True)
            (root / 'data' / 'web_profiles').mkdir(parents=True)
            with patch.object(config, 'BASE_DIR', root), \
                 patch.object(config, 'CONFIG_PATH', root / 'config.yaml'), \
                 patch.object(gui, 'BASE_DIR', root), \
                 patch.object(gui, 'CONFIG_PATH', root / 'config.yaml'), \
                 patch.object(gui, '_RUNTIME_LISTEN', {'host': '127.0.0.1', 'port': 8577, 'token': ''}), \
                 auth_helpers.public_key_patcher():
                config.save_config({'accounts': [{'name': 'AcctA', 'groups': []}]})
                gui._invalidate_cfg_cache()
                imsg = messager.MessagerService(gui.read_cfg, lambda: False, base_dir=root, recover_on_init=False)
                client = gui.app.test_client()
                with patch.object(gui, 'MESSAGER', imsg):
                    # Oversized corpus upload stream returns 400
                    with patch.object(messager, 'MAX_CORPUS_FILE_BYTES', 64):
                        r_big = client.post(
                            '/api/messager/corpus_files/upload',
                            data={'file': (io.BytesIO(b'x' * 80), 'too_big.txt')},
                            content_type='multipart/form-data',
                        )
                        self.assertEqual(r_big.status_code, 400)
                        self.assertIn('上限', r_big.get_json()['error'])

                    # Cloud import calls invalidate_all_caches() on MESSAGER.auth_service
                    with patch('core.migration.import_cloud_bundle', return_value={'ok': True, 'adaptations': []}), \
                         patch.object(imsg.auth_service, 'invalidate_all_caches', wraps=imsg.auth_service.invalidate_all_caches) as inv_mock:
                        r_imp = client.post(
                            '/api/cloud/import',
                            data={'file': (io.BytesIO(b'PKfake'), 'bundle.zip')},
                            content_type='multipart/form-data',
                        )
                        self.assertEqual(r_imp.status_code, 200)
                        inv_mock.assert_called_once()


class V1110AsyncAuditRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_recheck_main_passes_today_to_run_web_round(self):
        import checkin

        seen_kwargs = {}

        async def _fake_round(cfg, st, **kwargs):
            seen_kwargs.update(kwargs)
            return {}

        cfg = copy.deepcopy(FIXTURE)
        today_str = f'{timeutil.now(cfg):%Y-%m-%d}'
        st = {'_last': {'Audit': {'-101': {'date': today_str, 'confirm': 'unconfirmed', 'sent': True}}}}
        with patch.object(checkin, '_prepare_account_scope', return_value=(cfg, None)), \
             patch.object(checkin, 'load_state', return_value=st), \
             patch.object(checkin, 'collect_recheck_targets', return_value={'Audit': ['-101']}), \
             patch.object(checkin, 'run_web_round', side_effect=_fake_round):
            rc = await checkin.recheck_main()
        self.assertEqual(rc, 0)
        self.assertEqual(seen_kwargs.get('today'), today_str)


class V1111RegressionTests(unittest.TestCase):
    def test_discover_lan_ips_filters_tun_198_18_and_prefers_non_gateway_rfc1918(self):
        fake_infos = [
            (2, 1, 0, '', ('198.18.0.1', 0)),
            (2, 1, 0, '', ('198.19.255.254', 0)),
            (2, 1, 0, '', ('192.168.10.1', 0)),
            (2, 1, 0, '', ('192.168.10.25', 0)),
            (2, 1, 0, '', ('100.64.1.2', 0)),
            (2, 1, 0, '', ('127.0.0.1', 0)),
        ]
        with patch.object(gui.socket, 'getaddrinfo', return_value=fake_infos), \
             patch.object(gui.socket, 'socket', side_effect=OSError('no probe')):
            ips = gui._discover_lan_ips()
        self.assertNotIn('198.18.0.1', ips)
        self.assertNotIn('198.19.255.254', ips)
        self.assertNotIn('127.0.0.1', ips)
        self.assertEqual(ips[0], '192.168.10.25')
        self.assertLess(ips.index('192.168.10.1'), ips.index('100.64.1.2'))

    def test_remote_info_external_host_corrupt_cfg_fallback_and_remote_access_enable(self):
        from core import updater

        with tempfile.TemporaryDirectory(prefix='v1111-remote-') as directory:
            root = Path(directory)
            (root / 'data' / 'locks').mkdir(parents=True)
            cfg = copy.deepcopy(FIXTURE)
            with patch.object(config, 'BASE_DIR', root), \
                 patch.object(config, 'CONFIG_PATH', root / 'config.yaml'), \
                 patch.object(gui, 'BASE_DIR', root), \
                 patch.object(gui, 'CONFIG_PATH', root / 'config.yaml'), \
                 patch.dict(gui._RUNTIME_LISTEN, {'host': '127.0.0.1', 'port': 8577, 'token': '', 'dual_stack': False}), \
                 patch.object(gui, '_discover_lan_ips', return_value=['192.168.10.25']):
                config.save_config(cfg)
                gui._invalidate_cfg_cache()
                client = gui.app.test_client()

                # 1) Reverse proxy headers populate external origin first in suggested_urls
                res_ext = client.get(
                    '/api/remote-info',
                    headers={'X-Forwarded-Proto': 'https', 'X-Forwarded-Host': 'demo.example.invalid'},
                )
                self.assertEqual(res_ext.status_code, 200)
                info_ext = res_ext.get_json()
                self.assertTrue(info_ext['via_external_host'])
                self.assertEqual(info_ext['suggested_urls'][0], 'https://demo.example.invalid/m')

                # 2) Whitespace-only env vars fall back to config values cleanly
                with patch.dict(os.environ, {'CHECKIN_GUI_HOST': '   ', 'CHECKIN_GUI_PORT': ' ', 'CHECKIN_GUI_TOKEN': ''}):
                    self.assertEqual(gui._gui_listen(), ('127.0.0.1', 8577, ''))

                # 3) /api/config/parse validates non-loopback gui_host with gui_token and strips gui_token from response
                r_parse = client.post(
                    '/api/config/parse',
                    json={'text': "gui_host: 0.0.0.0\ngui_token: demo-parse-tok\naccounts:\n  - name: Audit\n    groups:\n      - chat: '-101'\n        message: 签到\n"},
                )
                self.assertEqual(r_parse.status_code, 200, r_parse.get_data(as_text=True))
                parsed_cfg = r_parse.get_json()['cfg']
                self.assertEqual(parsed_cfg.get('gui_host'), '0.0.0.0')
                self.assertNotIn('gui_token', parsed_cfg)

                # 4) /api/remote-access enables 0.0.0.0 and auto-generates token cleanly
                with patch.object(gui, '_UPDATE_RESTART_CALLBACK', lambda *a, **kw: None):
                    r_acc = client.post('/api/remote-access', json={'enable_remote': True, 'restart': False})
                self.assertEqual(r_acc.status_code, 200)
                acc_data = r_acc.get_json()
                self.assertEqual(acc_data['gui_host'], '0.0.0.0')
                self.assertTrue(acc_data['token_configured'])
                self.assertTrue(acc_data['generated_token'])

                # 5) Locked CHECKIN_GUI_HOST gives systemd / env guidance
                with patch.dict(os.environ, {'CHECKIN_GUI_HOST': '127.0.0.1'}), \
                     patch.object(updater, 'is_systemd_managed', return_value=True):
                    r_locked = client.post(
                        '/api/remote-access',
                        headers={'X-Token': acc_data['generated_token']},
                        json={'enable_remote': True, 'host': '0.0.0.0'},
                    )
                    self.assertIn(r_locked.status_code, (400, 409, 500))
                    self.assertIn('/etc/telegram-checkin.env', r_locked.get_json()['error'])

                # 6) Corrupt config.yaml keeps token enforcement alive and falls back gracefully in /api/remote-info
                (root / 'config.yaml').write_text('accounts: [::corrupt', encoding='utf-8')
                gui._invalidate_cfg_cache()
                r_unauth = client.get('/api/remote-info')
                self.assertEqual(r_unauth.status_code, 401)
                r_corrupt = client.get('/api/remote-info', headers={'X-Token': acc_data['generated_token']})
                self.assertEqual(r_corrupt.status_code, 200)
                self.assertEqual(r_corrupt.get_json()['host'], '127.0.0.1')

    def test_assert_not_updating_close_waitress_multi_and_config_case_collision_and_engine_uid_parent(self):
        from core import messager, updater

        class _Trig:
            def __init__(self):
                self.pulled = 0

            def pull_trigger(self):
                self.pulled += 1

        class _Chan:
            def __init__(self):
                self.closed = 0

            def close(self):
                self.closed += 1

        t1, t2 = _Trig(), _Trig()
        c1 = _Chan()
        sub1 = type('_Sub1', (), {'trigger': t1, 'close': lambda _s: None})()
        sub2 = type('_Sub2', (), {'trigger': t2, 'close': lambda _s: None})()
        multi_srv = type('_MultiSrv', (), {
            'map': {1: sub1, 2: sub2, 3: c1},
            'effective_listen': [('0.0.0.0', 8577), ('::', 8577)],
        })()
        gui._close_waitress_server(multi_srv)
        self.assertEqual((t1.pulled, t2.pulled, c1.closed), (1, 1, 1))

        with tempfile.TemporaryDirectory(prefix='v1111-uid-hygiene-') as directory:
            root = Path(directory)
            profiles = root / 'data' / 'web_profiles'
            profiles.mkdir(parents=True)
            (root / 'data' / 'locks').mkdir(parents=True)
            with patch.object(config, 'BASE_DIR', root), \
                 patch.object(config, 'CONFIG_PATH', root / 'config.yaml'), \
                 patch.object(gui, 'BASE_DIR', root), \
                 patch.object(gui, 'CONFIG_PATH', root / 'config.yaml'), \
                 patch.object(web_engine, 'PROFILES_DIR', profiles), \
                 patch.object(gui, '_RUNTIME_LISTEN', {'host': '127.0.0.1', 'port': 8577, 'token': ''}):
                config.save_config({'accounts': [{'name': 'CaseTest', 'groups': [{'chat': '-101', 'method': 'text', 'message': '签到'}]}]})
                gui._invalidate_cfg_cache()
                uid_file = profiles / f'{config.safe_name("CaseTest")}.uid.json'
                uid_file.write_text('{"uid":"712345"}', encoding='utf-8')
                imsg = messager.MessagerService(gui.read_cfg, lambda: False, base_dir=root, recover_on_init=False)
                client = gui.app.test_client()
                with patch.object(gui, 'MESSAGER', imsg):
                    # Removing 'CaseTest' while simultaneously adding 'casetest' preserves shared .uid.json
                    r_case = client.post('/api/config', json={
                        'accounts': [{'name': 'casetest', 'groups': [{'chat': '-101', 'method': 'text', 'message': '签到'}]}],
                        'revision': gui.revision(gui.read_cfg()),
                    })
                    self.assertEqual(r_case.status_code, 200)
                    self.assertTrue(uid_file.is_file())

                    # _assert_not_updating blocks when updater lock is held or progress.in_progress is True
                    with patch.object(updater, 'is_updater_locked', return_value=True):
                        with self.assertRaises(RuntimeError):
                            gui._assert_not_updating()
                    with patch.object(updater, 'is_updater_locked', return_value=False), \
                         patch.object(updater, 'read_update_status', return_value={'progress': {'in_progress': True}}):
                        with self.assertRaises(RuntimeError):
                            gui._assert_not_updating()

                # Custom eng.profile.parent writes .uid.json next to custom profile, never polluting real PROFILES_DIR
                custom_root = root / 'custom_profiles'
                eng = web_engine.WebEngine({'name': 'CustomAcct'}, {})
                eng.profile = custom_root / config.safe_name('CustomAcct')
                eng.profile.mkdir(parents=True)
                eng.page = type('_FakePage', (), {
                    'evaluate': AsyncMock(return_value={'user_auth': json.dumps({'id': 777666555})})
                })()
                resolved = asyncio.run(eng.resolve_self_user_id(persist=True, retries=1))
                self.assertEqual(resolved, '777666555')
                self.assertTrue((custom_root / f'{config.safe_name("CustomAcct")}.uid.json').is_file())
                self.assertFalse((profiles / f'{config.safe_name("CustomAcct")}.uid.json').exists())


class V1112RemoteAndStabilityTests(unittest.TestCase):
    def test_gui_public_url_validation_and_migration_preservation(self):
        from core import migration

        for good_url in ('', 'http://203.0.113.10:8577', 'https://demo.example.invalid/panel'):
            cfg = copy.deepcopy(FIXTURE)
            cfg['gui_public_url'] = good_url
            self.assertIsNone(config.validate_config(cfg), good_url)

        for bad_url in (
            123,
            'http://203.0.113.10:8577 /m',
            'https://demo.example.invalid/m?a=1',
            'https://demo.example.invalid/m#frag',
            'ftp://demo.example.invalid/m',
            'https:///m',
        ):
            cfg = copy.deepcopy(FIXTURE)
            cfg['gui_public_url'] = bad_url
            self.assertTrue(bool(config.validate_config(cfg)), repr(bad_url))

        with tempfile.TemporaryDirectory(prefix='v1112-mig-pub-') as tmp:
            import yaml

            root = Path(tmp)
            src = root / 'src'
            dst = root / 'dst'
            src.mkdir()
            dst.mkdir()
            (src / 'config.yaml').write_text(yaml.safe_dump(copy.deepcopy(FIXTURE), allow_unicode=True), encoding='utf-8')
            dst_cfg = copy.deepcopy(FIXTURE)
            dst_cfg.update({
                'gui_host': '0.0.0.0',
                'gui_port': 8577,
                'gui_token': 'host-secret-tok',
                'gui_public_url': 'http://203.0.113.10:8577/m',
            })
            (dst / 'config.yaml').write_text(yaml.safe_dump(dst_cfg, allow_unicode=True), encoding='utf-8')
            bundle_path = root / 'bundle.zip'
            migration.export_cloud_bundle(bundle_path, base_dir=src, include_messager=False, include_history=False)
            migration.import_cloud_bundle(bundle_path, base_dir=dst, cloud_adapt=False)
            imported = yaml.safe_load((dst / 'config.yaml').read_text(encoding='utf-8'))
            self.assertEqual(imported.get('gui_public_url'), 'http://203.0.113.10:8577/m')
            self.assertEqual(imported.get('gui_token'), 'host-secret-tok')

    def test_remote_info_public_url_public_ip_and_deferred_restart(self):
        import urllib.request
        from core import messager

        with tempfile.TemporaryDirectory(prefix='v1112-remote-') as tmp:
            root = Path(tmp)
            (root / 'data' / 'locks').mkdir(parents=True)
            cfg = copy.deepcopy(FIXTURE)
            cfg['gui_public_url'] = 'http://203.0.113.10:8577'
            with patch.object(config, 'BASE_DIR', root), \
                 patch.object(config, 'CONFIG_PATH', root / 'config.yaml'), \
                 patch.object(gui, 'BASE_DIR', root), \
                 patch.object(gui, 'CONFIG_PATH', root / 'config.yaml'), \
                 patch.dict(gui._RUNTIME_LISTEN, {'host': '127.0.0.1', 'port': 8577, 'token': '', 'dual_stack': False}), \
                 patch.object(gui, '_discover_lan_ips', return_value=['10.0.4.12']):
                config.save_config(cfg)
                gui._invalidate_cfg_cache()
                imsg = messager.MessagerService(gui.read_cfg, lambda: False, base_dir=root, recover_on_init=False)
                client = gui.app.test_client()
                with patch.object(gui, 'MESSAGER', imsg):
                    # 1) /api/remote-info puts normalized public_url before VPC private LAN IP & sets only_private_lan_ips
                    with patch.dict(gui._RUNTIME_LISTEN, {'host': '0.0.0.0', 'port': 8577, 'token': 'tok-r', 'dual_stack': False}):
                        r_info = client.get('/api/remote-info', headers={'X-Token': 'tok-r'})
                    self.assertEqual(r_info.status_code, 200)
                    info = r_info.get_json()
                    self.assertEqual(info['public_url'], 'http://203.0.113.10:8577/m')
                    self.assertTrue(info['only_private_lan_ips'])
                    self.assertEqual(info['suggested_urls'][0], 'http://203.0.113.10:8577/m')
                    self.assertLess(info['suggested_urls'].index('http://203.0.113.10:8577/m'), info['suggested_urls'].index('http://10.0.4.12:8577/m'))

                    # 2) /api/remote-info/public-ip uses empty ProxyHandler, rejects private IP, falls back to next endpoint
                    seen_proxies = []

                    class _FakeResp:
                        def __init__(self, payload):
                            self._payload = payload

                        def read(self, _n=-1):
                            return self._payload

                        def __enter__(self):
                            return self

                        def __exit__(self, *args):
                            return False

                    class _FakeOpener:
                        def open(self, req, timeout=None):
                            url = req.full_url
                            if '4.ipw.cn' in url:
                                return _FakeResp(b'10.0.4.5\n')
                            if 'ipify.org' in url:
                                raise OSError('timeout')
                            return _FakeResp(b'93.184.216.34\n')

                    def _fake_build_opener(*handlers):
                        for h in handlers:
                            if isinstance(h, urllib.request.ProxyHandler):
                                seen_proxies.append(dict(h.proxies))
                        return _FakeOpener()

                    with patch('gui.urllib.request.build_opener', side_effect=_fake_build_opener):
                        r_pub = client.get('/api/remote-info/public-ip')
                    self.assertEqual(r_pub.status_code, 200)
                    pub_data = r_pub.get_json()
                    self.assertEqual(seen_proxies, [{}])
                    self.assertEqual(pub_data['ip'], '93.184.216.34')
                    self.assertEqual(pub_data['mobile_url'], 'http://93.184.216.34:8577/m')

                    class _FailOpener:
                        def open(self, _req, timeout=None):
                            return _FakeResp(b'127.0.0.1\n')

                    with patch('gui.urllib.request.build_opener', return_value=_FailOpener()):
                        r_pub_fail = client.get('/api/remote-info/public-ip')
                    self.assertEqual(r_pub_fail.status_code, 502)
                    self.assertFalse(r_pub_fail.get_json()['ok'])

                    # 3) POST /api/remote-access with only public_url updates gui_public_url without altering gui_host or generating token
                    r_pub_save = client.post('/api/remote-access', json={'public_url': 'http://203.0.113.20:8577', 'generate_token': False, 'restart': False})
                    self.assertEqual(r_pub_save.status_code, 200, r_pub_save.get_data(as_text=True))
                    d_pub_save = r_pub_save.get_json()
                    self.assertEqual(d_pub_save['gui_public_url'], 'http://203.0.113.20:8577/m')
                    self.assertEqual(d_pub_save['gui_host'], '127.0.0.1')
                    self.assertEqual(d_pub_save['generated_token'], '')
                    self.assertFalse(d_pub_save['token_configured'])

                    r_pub_clear = client.post('/api/remote-access', json={'public_url': '', 'restart': False})
                    self.assertEqual(r_pub_clear.status_code, 200)
                    self.assertEqual(r_pub_clear.get_json()['gui_public_url'], '')
                    self.assertEqual(r_pub_clear.get_json()['generated_token'], '')

                    # 4) Busy BOT / active MESSAGER saves remote config & returns 200 deferred_restart=True
                    cb_called = []
                    with patch.object(gui, '_UPDATE_RESTART_CALLBACK', lambda *a, **kw: cb_called.append(True)), \
                         patch.dict(gui.BOT, {'busy': True}):
                        r_def_bot = client.post('/api/remote-access', json={'enable_remote': True, 'restart': True})
                    self.assertEqual(r_def_bot.status_code, 200, r_def_bot.get_data(as_text=True))
                    d_bot = r_def_bot.get_json()
                    self.assertEqual(d_bot['gui_host'], '0.0.0.0')
                    self.assertTrue(d_bot['token_configured'])
                    self.assertTrue(bool(d_bot['generated_token']))
                    self.assertTrue(d_bot['deferred_restart'])
                    self.assertFalse(d_bot['restarting'])
                    self.assertIn('未自动重启', d_bot['message'])
                    self.assertEqual(cb_called, [])

                    # 5) Active MESSAGER with valid token also defers restart cleanly
                    tok = d_bot['generated_token']
                    busy_msg = type('_BusyMsg', (), {'active': True})()
                    with patch.object(gui, 'MESSAGER', busy_msg), \
                         patch.object(gui, '_UPDATE_RESTART_CALLBACK', lambda *a, **kw: cb_called.append(True)):
                        r_def_msg = client.post(
                            '/api/remote-access',
                            headers={'X-Token': tok},
                            json={'enable_remote': True, 'public_url': 'http://203.0.113.10:8577/m', 'restart': True},
                        )
                    self.assertEqual(r_def_msg.status_code, 200, r_def_msg.get_data(as_text=True))
                    d_msg = r_def_msg.get_json()
                    self.assertTrue(d_msg['deferred_restart'])
                    self.assertFalse(d_msg['restarting'])
                    self.assertEqual(d_msg['gui_public_url'], 'http://203.0.113.10:8577/m')
                    self.assertEqual(cb_called, [])


class V1120AuditFixTests(unittest.TestCase):
    def test_gui_host_validation_and_corrupted_status_degrade(self):
        cfg_bad = {'accounts': [], 'gui_host': '0.0.0.0:8577'}
        err = config.validate_config(cfg_bad)
        self.assertIsNotNone(err)
        self.assertIn('gui_host', err)
        self.assertIsNotNone(config.validate_config({'accounts': [], 'gui_host': '127.0.0.1\nbad'}))
        self.assertIsNone(config.validate_config({'accounts': [], 'gui_host': '127.0.0.1'}))
        self.assertIsNone(config.validate_config({'accounts': [], 'gui_host': '[::1]'}))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'config.yaml'
            cfg_path.write_text('accounts: []\ngui_host: "0.0.0.0:9999"\n', encoding='utf-8')
            msg_svc = gui.messager.MessagerService(gui.read_cfg, lambda: False, base_dir=root, recover_on_init=False)
            client = gui.app.test_client()
            with (
                patch.object(gui, 'BASE_DIR', root),
                patch.object(gui, 'CONFIG_PATH', cfg_path),
                patch.object(gui, 'MESSAGER', msg_svc),
                patch('core.config.CONFIG_PATH', cfg_path),
                patch.dict(gui.BOT, {'busy': False, 'scanning': False, 'cfg_error': None}),
                patch.dict(gui._RUNTIME_LISTEN, {'host': '127.0.0.1', 'token': ''}),
            ):
                gui._invalidate_cfg_cache()
                resp = client.get('/api/status')
                self.assertEqual(resp.status_code, 200)
                data = resp.get_json()
                self.assertIn('gui_host', str(data.get('cfg_error') or ''))
                self.assertEqual(data['accounts'], [])

    def test_csrf_origin_sec_fetch_site_and_loopback_host_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'config.yaml'
            cfg_path.write_text('accounts: []\n', encoding='utf-8')
            msg_svc = gui.messager.MessagerService(gui.read_cfg, lambda: False, base_dir=root, recover_on_init=False)
            client = gui.app.test_client()
            with (
                patch.object(gui, 'BASE_DIR', root),
                patch.object(gui, 'CONFIG_PATH', cfg_path),
                patch.object(gui, 'MESSAGER', msg_svc),
                patch('core.config.CONFIG_PATH', cfg_path),
                patch.dict(gui.BOT, {'busy': False, 'scanning': False, 'cfg_error': None}),
                patch.dict(gui._RUNTIME_LISTEN, {'host': '127.0.0.1', 'token': ''}),
                patch.dict(os.environ, {'CHECKIN_GUI_TOKEN': ''}),
            ):
                gui._invalidate_cfg_cache()
                # Local script / test_client without Origin header works
                self.assertEqual(client.get('/api/status', headers={'Host': '127.0.0.1:8577'}).status_code, 200)
                # Cross-site Sec-Fetch-Site or mismatched Origin rejected
                self.assertEqual(client.post('/api/cancel', json={}, headers={'Host': '127.0.0.1:8577', 'Sec-Fetch-Site': 'cross-site'}).status_code, 403)
                self.assertEqual(client.post('/api/cancel', json={}, headers={'Host': '127.0.0.1:8577', 'Origin': 'https://evil.example'}).status_code, 403)
                self.assertEqual(client.post('/api/cancel', json={}, headers={'Host': '127.0.0.1:8577', 'Origin': 'null'}).status_code, 403)
                # DNS rebinding non-loopback Host without token in loopback mode rejected
                self.assertEqual(client.get('/api/status', headers={'Host': 'evil.example:8577'}).status_code, 403)
                # Same-origin allowed
                self.assertEqual(client.post('/api/cancel', json={}, headers={'Host': '127.0.0.1:8577', 'Origin': 'http://127.0.0.1:8577', 'Sec-Fetch-Site': 'same-origin'}).status_code, 200)

    def test_rename_partial_stage_failure_rolls_back_all_moved_and_staged_sessions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'config.yaml'
            prof_dir = root / 'data' / 'web_profiles'
            (prof_dir / 'OldA').mkdir(parents=True, exist_ok=True)
            (prof_dir / 'OldA' / 'marker.txt').write_text('keep-a', encoding='utf-8')
            (prof_dir / 'OldA.loggedin').write_text('1', encoding='utf-8')
            (prof_dir / 'OldB').mkdir(parents=True, exist_ok=True)
            (prof_dir / 'OldB' / 'marker.txt').write_text('keep-b', encoding='utf-8')
            cfg_init = {'accounts': [{'name': 'OldA', 'groups': []}, {'name': 'OldB', 'groups': []}]}
            cfg_path.write_text(json.dumps(cfg_init, ensure_ascii=False), encoding='utf-8')
            msg_svc = gui.messager.MessagerService(gui.read_cfg, lambda: False, base_dir=root, recover_on_init=False)
            client = gui.app.test_client()
            orig_rename = Path.rename
            rename_calls = {'count': 0}

            def flaky_second_phase_rename(self_p, target):
                if 'session-rename' in str(self_p) and str(self_p.name) != 'rb':
                    rename_calls['count'] += 1
                    if rename_calls['count'] == 2:
                        raise OSError('simulated lock during phase 2 rename')
                return orig_rename(self_p, target)

            with (
                patch.object(gui, 'BASE_DIR', root),
                patch.object(gui, 'CONFIG_PATH', cfg_path),
                patch.object(gui, 'MESSAGER', msg_svc),
                patch('core.config.CONFIG_PATH', cfg_path),
                patch.object(web_engine, 'PROFILES_DIR', prof_dir),
                patch.dict(gui.BOT, {'busy': False, 'scanning': False}),
                patch.dict(gui._RUNTIME_LISTEN, {'host': '127.0.0.1', 'token': ''}),
                patch.dict(gui._RESTART_STATE, {'closing': False, 'pending': False}),
                patch.object(Path, 'rename', autospec=True, side_effect=flaky_second_phase_rename),
            ):
                gui._invalidate_cfg_cache()
                resp = client.post('/api/config', json={
                    'cfg': {'accounts': [{'name': 'NewA', 'groups': []}, {'name': 'NewB', 'groups': []}]},
                    'renames': {'OldA': 'NewA', 'OldB': 'NewB'},
                })
                self.assertIn(resp.status_code, (500, 503))
                # Both OldA (already final-moved once) AND OldB (still in staged_moves) must be restored cleanly
                self.assertTrue((prof_dir / 'OldA' / 'marker.txt').is_file())
                self.assertTrue((prof_dir / 'OldA.loggedin').is_file())
                self.assertTrue((prof_dir / 'OldB' / 'marker.txt').is_file())
                self.assertFalse((prof_dir / 'NewA').exists())
                self.assertFalse((prof_dir / 'NewB').exists())

    def test_remote_access_respects_env_token_and_preserves_host_on_port_only_update(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'config.yaml'
            cfg_path.write_text('accounts: []\n', encoding='utf-8')
            msg_svc = gui.messager.MessagerService(gui.read_cfg, lambda: False, base_dir=root, recover_on_init=False)
            client = gui.app.test_client()
            with (
                patch.object(gui, 'BASE_DIR', root),
                patch.object(gui, 'CONFIG_PATH', cfg_path),
                patch.object(gui, 'MESSAGER', msg_svc),
                patch('core.config.CONFIG_PATH', cfg_path),
                patch.dict(gui.BOT, {'busy': False, 'scanning': False}),
                patch.dict(gui._RUNTIME_LISTEN, {'host': '127.0.0.1', 'token': 'env-secret-tok'}),
                patch.dict(gui._RESTART_STATE, {'closing': False, 'pending': False}),
                patch.dict(os.environ, {'CHECKIN_GUI_TOKEN': 'env-secret-tok'}),
            ):
                gui._invalidate_cfg_cache()
                # Reject overwriting CHECKIN_GUI_TOKEN with different token
                r_bad_tok = client.post('/api/remote-access', headers={'X-Token': 'env-secret-tok'}, json={'token': 'new-other-tok', 'restart': False})
                self.assertEqual(r_bad_tok.status_code, 409)
                self.assertIn('CHECKIN_GUI_TOKEN', r_bad_tok.get_json()['error'])
                # Updating port without enable_remote or host keeps 127.0.0.1 instead of exposing 0.0.0.0
                r_port = client.post('/api/remote-access', headers={'X-Token': 'env-secret-tok'}, json={'port': 8688, 'restart': False})
                self.assertEqual(r_port.status_code, 200, r_port.get_data(as_text=True))
                self.assertEqual(r_port.get_json()['gui_host'], '127.0.0.1')
                self.assertEqual(r_port.get_json()['gui_port'], 8688)

    def test_probe_pre_cancel_race_still_releases_job_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'config.yaml'
            cfg_path.write_text('accounts: []\n', encoding='utf-8')
            msg_svc = gui.messager.MessagerService(gui.read_cfg, lambda: False, base_dir=root, recover_on_init=False)
            client = gui.app.test_client()
            loop = asyncio.new_event_loop()

            def run_coro(coro, timeout=90):
                # Simulate cancel arriving before coroutine begins running
                gui.BOT['cancel_requested'] = True
                return loop.run_until_complete(coro)

            try:
                with (
                    patch.object(gui, 'BASE_DIR', root),
                    patch.object(gui, 'CONFIG_PATH', cfg_path),
                    patch.object(gui, 'MESSAGER', msg_svc),
                    patch('core.config.CONFIG_PATH', cfg_path),
                    patch.dict(gui.BOT, {'busy': False, 'scanning': False, 'cancel_requested': False, 'loop': loop, 'job': None, 'task': None}),
                    patch.dict(gui._RUNTIME_LISTEN, {'host': '127.0.0.1', 'token': ''}),
                    patch.dict(gui._RESTART_STATE, {'closing': False, 'pending': False}),
                    patch.object(gui, 'call', side_effect=run_coro),
                ):
                    gui._invalidate_cfg_cache()
                    resp = client.post('/api/messager/probe', json={'account': 'A', 'chat': '-101'})
                    self.assertEqual(resp.status_code, 409)
                    self.assertFalse(gui.BOT['busy'])
                    self.assertFalse(gui.BOT['scanning'])
                    self.assertEqual(gui.BOT['job']['status'], 'cancelled')
            finally:
                loop.close()

    def test_proxy_redaction_pac_localhost_path_and_socks5_env(self):
        from core import proxy
        self.assertEqual(proxy._redact_proxy_url('socks5://user1:topsecretpass@127.0.0.1:1080'), 'socks5://***@127.0.0.1:1080')
        with patch.dict(os.environ, {'SOCKS5_PROXY': '127.0.0.1:1088', 'HTTP_PROXY': '', 'HTTPS_PROXY': ''}, clear=False), \
             patch.object(proxy, '_proxy_is_reachable', return_value=True):
            found = proxy.get_system_proxy_urls(use_cache=False)
            self.assertTrue(any(u == 'socks5://127.0.0.1:1088' for u in found), found)
        with tempfile.TemporaryDirectory() as tmp:
            pac_file = Path(tmp) / 'local-test.pac'
            pac_file.write_text('function FindProxyForURL() { return "PROXY 127.0.0.1:7899"; }', encoding='utf-8')
            pac_url = 'file://localhost/' + pac_file.as_posix().lstrip('/')
            pac = proxy._read_local_pac_proxies(pac_url)
            self.assertTrue(any(u == 'http://127.0.0.1:7899' for u, _ in pac), pac)
        res = proxy.check_network_readiness({'web_proxy': 'http://alice:hunter2secret@bad host:7890'}, include_github=False)
        res_txt = json.dumps(res, ensure_ascii=False)
        self.assertNotIn('hunter2secret', res_txt)

    def test_migration_rejects_traversal_session_and_cleans_backup_files(self):
        import hashlib
        from zipfile import ZipFile, ZIP_DEFLATED
        from core import migration

        def _write_bundle(zip_path, file_map):
            manifest = {
                'format': migration.BUNDLE_FORMAT,
                'bundle_version': 1,
                'files': {k: hashlib.sha256(v).hexdigest() for k, v in file_map.items()},
            }
            with ZipFile(zip_path, 'w', compression=ZIP_DEFLATED) as zf:
                for k, v in file_map.items():
                    zf.writestr(k, v)
                zf.writestr('BUNDLE-MANIFEST.json', json.dumps(manifest).encode('utf-8'))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle = root / 'bad-traversal.zip'
            _write_bundle(bundle, {
                'config.yaml': b'accounts:\n- name: Alice\n  groups: []\n',
                'sessions/..session.json': b'{"origins": [], "cookies": []}',
            })
            with self.assertRaises(ValueError):
                migration.import_cloud_bundle(bundle, base_dir=root / 'target', cloud_adapt=False)

            # Successful import must clean up any .pre-import.bak temporary backup files
            target_dir = root / 'target_ok'
            target_dir.mkdir(parents=True)
            (target_dir / 'config.yaml').write_text('accounts: []\n', encoding='utf-8')
            (target_dir / 'history').mkdir()
            (target_dir / 'history' / '2026-12.csv').write_text('time,account,group,status,detail\n', encoding='utf-8')
            good_bundle = root / 'good.zip'
            _write_bundle(good_bundle, {
                'config.yaml': b'accounts:\n- name: Alice\n  groups: []\n',
                'history/2026-12.csv': b'time,account,group,status,detail\n2026-12-17,Alice,-1,\xe6\x88\x90\xe5\x8a\x9f,ok\n',
            })
            res = migration.import_cloud_bundle(good_bundle, base_dir=target_dir, cloud_adapt=False)
            self.assertTrue(res['ok'])
            self.assertEqual(list(target_dir.rglob('*.pre-import.bak*')), [])

    def test_runner_60s_open_timeout_triggers_retry(self):
        FakeEngine.instances = []
        cfg = {'accounts': [{'name': 'RetryAcc', 'groups': [{'chat': '-101', 'title': 'G', 'message': '签到'}]}]}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            open_calls = {'count': 0}

            class RetryTimeoutEngine(FakeEngine):
                async def open_chat(self, *args, **kwargs):
                    open_calls['count'] += 1
                    if open_calls['count'] == 1:
                        raise RuntimeError('打开会话并定位最新消息超时（超过 60 秒）')

            RetryTimeoutEngine.confirmation = ['签到成功']
            with patch.object(runner, 'BASE_DIR', root), \
                 patch.object(state, 'STATE_PATH', root / 'state.json'), \
                 patch.object(history, 'HISTORY_DIR', root / 'history'), \
                 patch.object(runner, 'append_history'), \
                 patch.object(runner, 'record_title'), \
                 patch.object(state, 'save_state'), \
                 patch.object(runner, 'load_state', return_value={}), \
                 patch.object(web_engine, 'WebEngine', RetryTimeoutEngine):
                run_state = {}
                retries = asyncio.run(runner.run_web_round(cfg, run_state, only='RetryAcc'))
            self.assertEqual(open_calls['count'], 2)
            self.assertEqual(retries, {})
            self.assertEqual(run_state['_last']['RetryAcc']['-101']['confirm'], 'success')

    def test_updater_async_preserves_pre_start_cancel_signal(self):
        from core import updater
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_dir = root / 'app'
            app_dir.mkdir()
            updater._CANCEL_EVENT.clear()
            check_data = {
                'ok': True, 'current_version': '1.0.0', 'latest_version': '1.0.1',
                'update_available': True, 'asset_url': 'https://example.invalid/pkg.zip',
                'sha256_url': 'https://example.invalid/pkg.zip.sha256',
                'mode': 'source', 'target': updater.current_target(), 'app_dir': str(app_dir), 'app_writable': True,
            }
            updater._CANCEL_EVENT.set()
            try:
                with self.assertRaises(updater.UpdateCancelledError):
                    updater.apply_update({}, base_dir=root, app_dir=app_dir, check_data=check_data, _from_async=True)
            finally:
                updater._CANCEL_EVENT.clear()

    def test_qr_submit_password_resets_password_submitting_on_wrong_password(self):
        session = web_engine.HeadlessQrLoginSession({'name': 'TwoFA'}, {})
        session.status = 'awaiting_password'
        session.password_submitting = False
        fake_page = AsyncMock()
        fake_input = AsyncMock()
        fake_input.count = AsyncMock(return_value=1)
        fake_page.locator = lambda sel: fake_input
        fake_page.evaluate = AsyncMock(return_value='PASSWORD_HASH_INVALID')
        session.engine = AsyncMock()
        session.engine.page = fake_page
        session.engine._looks_logged_in_now = AsyncMock(return_value=False)

        async def _run():
            return await session.submit_password('wrongpass')

        with patch.object(session, '_visible_first', AsyncMock(return_value=fake_input)):
            snap = asyncio.run(_run())
        self.assertFalse(snap['password_submitting'])
        self.assertIn('不正确', snap['password_error'])

    def test_v1121_recheck_skips_disabled_and_scan_isolation(self):
        import threading

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profiles_root = root / 'data' / 'profiles'
            (profiles_root / 'AccScan').mkdir(parents=True)
            (profiles_root / 'AccEnabled').mkdir(parents=True)
            cfg_path = root / 'config.yaml'
            cfg_data = {
                'accounts': [
                    {
                        'name': 'AccDisabled',
                        'enabled': False,
                        'groups': [{'chat': '-101', 'title': 'G1', 'message': '签到'}],
                    },
                    {
                        'name': 'AccEnabled',
                        'groups': [
                            {'chat': '-201', 'title': 'G2_Off', 'enabled': False, 'message': '签到'},
                            {'chat': '-202', 'title': 'G2_On', 'message': '签到'},
                        ],
                    },
                    {
                        'name': 'AccScan',
                        'groups': [{'chat': '-301', 'title': 'G3', 'message': '签到'}],
                    },
                ]
            }
            cfg_path.write_text(json.dumps(cfg_data, ensure_ascii=False), encoding='utf-8')
            today_str = f'{gui.local_now(cfg_data):%Y-%m-%d}'
            state_data = {
                '_last': {
                    'AccDisabled': {
                        '-101': {
                            'date': today_str, 'confirm': 'unconfirmed', 'sent': True,
                            'actions': [{'confirm': 'unconfirmed', 'sent': True, 'sent_mids': ['100'], 'boundary': {'peer': '-101'}}],
                        }
                    },
                    'AccEnabled': {
                        '-201': {
                            'date': today_str, 'confirm': 'unconfirmed', 'sent': True,
                            'actions': [{'confirm': 'unconfirmed', 'sent': True, 'sent_mids': ['101'], 'boundary': {'peer': '-201'}}],
                        },
                        '-202': {
                            'date': today_str, 'confirm': 'unconfirmed', 'sent': True,
                            'actions': [{'confirm': 'unconfirmed', 'sent': True, 'sent_mids': ['102'], 'boundary': {'peer': '-202'}}],
                        },
                    },
                }
            }
            msg_svc = gui.messager.MessagerService(gui.read_cfg, lambda: False, base_dir=root, recover_on_init=False)
            client = gui.app.test_client()
            loop = asyncio.new_event_loop()
            observed_modes = []
            trig_ev = threading.Event()

            def run_coro(coro, timeout=90):
                if gui.BOT.get('job'):
                    observed_modes.append(gui.BOT['job'].get('mode'))
                return loop.run_until_complete(coro)

            try:
                with (
                    patch.object(gui, 'BASE_DIR', root),
                    patch.object(web_engine, 'PROFILES_DIR', profiles_root),
                    patch.object(gui, 'CONFIG_PATH', cfg_path),
                    patch.object(gui, 'MESSAGER', msg_svc),
                    patch('core.config.CONFIG_PATH', cfg_path),
                    patch.object(gui, 'load_state', return_value=state_data),
                    patch.dict(gui.BOT, {'busy': False, 'scanning': False, 'cancel_requested': False, 'loop': loop, 'job': None, 'task': None}),
                    patch.dict(gui.TRIGGER, {'event': trig_ev, 'chats_by_account': None, 'only': None, 'chats': None, 'mode': 'checkin'}),
                    patch.dict(gui._RUNTIME_LISTEN, {'host': '127.0.0.1', 'token': ''}),
                    patch.dict(gui._RESTART_STATE, {'closing': False, 'pending': False}),
                    patch.object(gui, 'call', side_effect=run_coro),
                    patch.object(msg_svc, 'probe_target', AsyncMock(return_value={'ok': True, 'composer': True})),
                    patch.object(gui.migration, 'extract_profile_local_storage', AsyncMock(return_value={'user_auth': json.dumps({'id': 711111})})),
                    patch.object(gui, 'write_account_uid_cache', return_value=None),
                ):
                    gui._invalidate_cfg_cache()
                    r_rec = client.post('/api/recheck', json={})
                    self.assertEqual(r_rec.status_code, 202, r_rec.get_data(as_text=True))
                    self.assertEqual(gui.TRIGGER['chats_by_account'], {'AccEnabled': ['-202']})
                    gui.BOT.update(busy=False, scanning=False, job=None, task=None, cancel_requested=False)

                    r_probe = client.post('/api/messager/probe', json={'account': 'AccEnabled', 'chat': '-202'})
                    self.assertEqual(r_probe.status_code, 200, r_probe.get_data(as_text=True))
                    r_uid = client.post('/api/messager/auth/detect_uid', json={'account': 'AccScan'})
                    self.assertEqual(r_uid.status_code, 200, r_uid.get_data(as_text=True))
                    self.assertEqual(observed_modes, ['messager_probe', 'detect_uid'])

                    r_sync_bad = client.post('/api/messager/auth/sync', data='["bad"]', content_type='application/json')
                    self.assertEqual(r_sync_bad.status_code, 400)

                    # Continue by run_id while AccScan is scanning must not falsely block unrelated account
                    gui.BOT.update(busy=True, scanning=True, job={'id': 'scan-1', 'mode': 'scan', 'scan_account': 'AccScan'})
                    summary_runs = {
                        'runs': [
                            {'run_id': 'run-enabled', 'account': 'AccEnabled'},
                            {'run_id': 'run-scan', 'account': 'AccScan'},
                        ]
                    }
                    with (
                        patch.object(msg_svc, 'summary', return_value=summary_runs),
                        patch.object(msg_svc, 'continue_unfinished', return_value='run-enabled'),
                    ):
                        r_cont_ok = client.post('/api/messager/continue', json={'run_id': 'run-enabled'})
                        self.assertEqual(r_cont_ok.status_code, 202, r_cont_ok.get_data(as_text=True))
                        r_cont_blk = client.post('/api/messager/continue', json={'run_id': 'run-scan'})
                        self.assertEqual(r_cont_blk.status_code, 409)
                        self.assertIn('AccScan', r_cont_blk.get_json()['error'])
            finally:
                loop.close()


class V1122AuditFixTests(unittest.TestCase):
    def test_gui_token_ascii_and_loopback_security(self):
        cfg_bad_tok = copy.deepcopy(FIXTURE)
        cfg_bad_tok['gui_token'] = '中文令牌'
        self.assertIn('ASCII', config.validate_config(cfg_bad_tok) or '')
        cfg_bad_tok['gui_token'] = 'bad token'
        self.assertIn('ASCII', config.validate_config(cfg_bad_tok) or '')

        cfg_bad_rev = copy.deepcopy(FIXTURE)
        cfg_bad_rev['messager_auth_revocation_url'] = 'http://127.0.0.1:80@attacker.example/rev.json'
        self.assertTrue(bool(config.validate_config(cfg_bad_rev)))

        from core.messager_auth import _is_allowed_revocation_url
        self.assertFalse(_is_allowed_revocation_url('http://127.0.0.1:80@attacker.example/rev.json'))
        self.assertTrue(_is_allowed_revocation_url('https://example.invalid/rev.json'))
        self.assertTrue(_is_allowed_revocation_url('http://127.0.0.1:8577/rev.json'))

        with tempfile.TemporaryDirectory(prefix='v1122-sec-') as directory:
            root = Path(directory)
            (root / 'data' / 'locks').mkdir(parents=True)
            cfg = copy.deepcopy(FIXTURE)
            cfg['gui_public_url'] = 'https://pub.example.invalid/m'
            with patch.object(config, 'BASE_DIR', root), \
                 patch.object(config, 'CONFIG_PATH', root / 'config.yaml'), \
                 patch.object(gui, 'BASE_DIR', root), \
                 patch.object(gui, 'CONFIG_PATH', root / 'config.yaml'), \
                 patch.dict(gui._RUNTIME_LISTEN, {'host': '127.0.0.1', 'port': 8577, 'token': '', 'dual_stack': False}):
                config.save_config(cfg)
                gui._invalidate_cfg_cache()
                client = gui.app.test_client()
                # 无 token 本机模式即便配置了 gui_public_url，也拒绝非回环 Host
                r_host = client.get('/api/status', headers={'Host': 'pub.example.invalid'})
                self.assertEqual(r_host.status_code, 403)
                # 拒绝无 token 时伪造的 X-Forwarded-Host 污染 Origin 白名单
                r_origin = client.get(
                    '/api/status',
                    headers={'Origin': 'https://evil.example.invalid', 'X-Forwarded-Host': 'evil.example.invalid'},
                )
                self.assertEqual(r_origin.status_code, 403)
                # remote-access 拒绝中文 token
                r_tok = client.post('/api/remote-access', json={'token': '非ASCII令牌', 'restart': False})
                self.assertEqual(r_tok.status_code, 400)

    def test_account_busy_snapshot_avoids_gui_lock_deadlock(self):
        import threading
        gui._sync_account_busy_snapshot()
        done = threading.Event()
        result = []

        def _worker():
            # 即使其他线程正持有 gui._lock，快照检查也必须立刻返回不死锁
            result.append(gui._is_account_busy_for_messager('AnyAccount'))
            done.set()

        with gui._lock:
            t = threading.Thread(target=_worker)
            t.start()
            finished = done.wait(timeout=1.5)
            t.join(timeout=1.5)
        self.assertTrue(finished)
        self.assertEqual(len(result), 1)

    def test_proxy_redaction_and_corrupt_config_overwrite(self):
        from core.proxy import _redact_proxy_url, _sanitize_err_text
        self.assertNotIn('s/ec:ret', _redact_proxy_url('http://user:s/ec:ret@proxy.example:8080'))
        self.assertNotIn('s/ec:ret', _sanitize_err_text('connect failed via http://user:s/ec:ret@proxy.example:8080/path'))

        with tempfile.TemporaryDirectory(prefix='v1122-cfg-') as directory:
            cfg_path = Path(directory) / 'config.yaml'
            cfg_path.write_bytes(b'\xff\xfe\x00broken')
            with patch.object(config, 'CONFIG_PATH', cfg_path):
                config.save_config(copy.deepcopy(FIXTURE))
                reloaded = yaml.safe_load(cfg_path.read_text(encoding='utf-8'))
                self.assertEqual(reloaded['accounts'][0]['name'], FIXTURE['accounts'][0]['name'])

    def test_migration_rejects_duplicate_entries_and_executable_images(self):
        from core import migration
        from zipfile import ZipFile
        with tempfile.TemporaryDirectory(prefix='v1122-mig-') as directory:
            root = Path(directory)
            # 重复 zip 条目
            dup_zip = root / 'dup.zip'
            manifest_data = {'format': migration.BUNDLE_FORMAT, 'files': {'config.yaml': hashlib.sha256(b'a').hexdigest()}}
            with ZipFile(dup_zip, 'w') as z:
                z.writestr('BUNDLE-MANIFEST.json', json.dumps(manifest_data))
                z.writestr('config.yaml', b'a')
                z.writestr('config.yaml', b'a')
            with self.assertRaisesRegex(ValueError, '重复'):
                migration._verify_bundle_entries(dup_zip)
            # 非白名单 images/ 扩展名
            exe_zip = root / 'exe.zip'
            payload = b'MZ'
            manifest_exe = {'format': migration.BUNDLE_FORMAT, 'files': {'images/evil.exe': hashlib.sha256(payload).hexdigest()}}
            with ZipFile(exe_zip, 'w') as z:
                z.writestr('BUNDLE-MANIFEST.json', json.dumps(manifest_exe))
                z.writestr('images/evil.exe', payload)
            with self.assertRaisesRegex(ValueError, '不允许|不支持'):
                migration.import_cloud_bundle(exe_zip, base_dir=root / 'dst', cloud_adapt=False)

    def test_updater_rejects_path_traversal_asset_name(self):
        from core import updater
        fake_info = {
            'ok': True, 'update_available': True, 'latest_version': '9.9.9',
            'current_version': '1.0.0', 'asset_url': 'https://example.invalid/a.zip',
            'sha256_url': 'https://example.invalid/a.zip.sha256',
            'asset_name': '../../evil.zip',
        }
        with tempfile.TemporaryDirectory(prefix='v1122-upd-') as directory:
            (Path(directory) / 'VERSION').write_text('1.0.0\n', encoding='utf-8')
            with patch.object(updater, 'check_for_updates', return_value=fake_info):
                with self.assertRaisesRegex(ValueError, '路径穿越'):
                    updater.apply_update({}, base_dir=Path(directory), app_dir=Path(directory))

    def test_runner_store_rolls_back_today_mark_when_unsent(self):
        from core import runner, state as state_mod
        today = '2026-12-20'
        with tempfile.TemporaryDirectory(prefix='v1122-rb-') as directory:
            sp = Path(directory) / 'state.json'
            with patch.object(state_mod, 'STATE_PATH', sp):
                st = {'AccA': {'-101': today}, '_last': {}}
                res = {'chat': '-101', 'name': 'G', 'ok': False, 'clicked': False, 'confirm': 'failed', 'sent': False, 'error': '未发送'}
                runner._store(st, 'AccA', {'chat': '-101'}, res, today, history=False)
                self.assertNotIn('-101', st.get('AccA', {}))


class V1190StabilityAndAuditTests(unittest.TestCase):
    def test_file_lock_distinguishes_permission_error_from_busy(self):
        from core import locks
        with tempfile.TemporaryDirectory(prefix='v1190-lock-') as directory:
            lock_path = Path(directory) / 'sample.lock'
            # 打开阶段遇到 PermissionError 不得伪装成 LockBusyError
            with patch.object(Path, 'open', side_effect=PermissionError('access denied')):
                with self.assertRaises(PermissionError):
                    locks.FileLock(lock_path).acquire(timeout=0.05)
            # Windows 共享冲突 winerror=33 仍正确抛 LockBusyError
            if os.name == 'nt':
                with patch.object(locks, '_LockFileEx', return_value=0), \
                     patch.object(locks.ctypes, 'get_last_error', return_value=33):
                    with self.assertRaises(locks.LockBusyError):
                        locks.FileLock(lock_path).acquire(timeout=0.05)

    def test_logic_fatal_and_permanent_markers_cover_frozen_and_draft(self):
        from core import logic
        today = '2026-12-20'
        self.assertTrue(logic._account_has_same_day_fatal_error(
            {'-1001': {'date': today, 'confirm': 'failed', 'error': '账号已被冻结，无法发送'}}, today
        ))
        self.assertTrue(logic._account_has_same_day_fatal_error(
            {'-1001': {'date': today, 'confirm': 'failed', 'error': 'USER_DEACTIVATED_BAN'}}, today
        ))
        for msg in ('检测到已有草稿且无法安全备份', '缺少回复引用目标', '仅支持普通回调按钮，不支持网址按钮'):
            self.assertFalse(logic.unsent_retry_eligible(
                {'date': today, 'confirm': 'failed', 'sent': False, 'error': msg}, today
            ), msg)

    def test_recheck_allows_clicked_button_mid_without_server_mid(self):
        from core import runner
        eng = FakeEngine({'name': 'Audit'}, {})
        grp = {'chat': '-100888', 'name': '命令按钮群', 'method': 'command_button', 'message': '/sign', 'button': '签到'}
        prev = {
            'date': '2026-12-20', 'confirm': 'unconfirmed', 'sent': True,
            'sent_at': 1700000000.0,
            'actions': [{
                'method': 'command_button', 'button_only': False, 'confirm': 'unconfirmed',
                'ok': True, 'clicked': True, 'button_mid': 555, 'sent': True,
                'sent_mids': ['123.456'],
                'replies': [], 'trusted_replies': [], 'evidence': [],
                'boundary': {'peer': '-100888', 'cutoff': 1700000000.0},
            }],
        }
        res = asyncio.run(runner._recheck(eng, grp, prev, {'reply_wait_seconds': 1}))
        self.assertEqual(eng.watch_count, 1)
        self.assertEqual(res['confirm'], 'success')

    def test_web_engine_track_sent_mid_timeout_only_false_on_send_error(self):
        eng = web_engine.WebEngine({'name': 'A'}, {})
        eng._mids_chat = '-100123'
        eng._capture_by_chat = {'-100123': {'peer': '-100123', 'seen': set(), 'cutoff': 1700000000.0, 'max_mid': 10}}

        class _FakePage:
            async def evaluate(self, script, arg=None):
                return {'items': [], 'aliases': []}

        eng.page = _FakePage()
        with patch.object(web_engine.asyncio, 'sleep', new=AsyncMock(return_value=None)), \
             patch.object(eng, '_last_out_mid', new=AsyncMock(return_value='10')):
            with patch.object(eng, 'detect_send_restriction', new=AsyncMock(return_value={'kind': 'send_error', 'reason': '气泡发送失败'})):
                with self.assertRaises(RuntimeError) as cm_err:
                    asyncio.run(eng._track_sent_mid('10', timeout=0.02))
                self.assertIs(getattr(cm_err.exception, 'sent', None), False)
                self.assertIs(getattr(cm_err.exception, 'uncertain', None), False)

            with patch.object(eng, 'detect_send_restriction', new=AsyncMock(return_value={'kind': 'slow_mode', 'reason': '慢速模式冷却'})):
                with self.assertRaises(web_engine.ChatRestrictedError) as cm_slow:
                    asyncio.run(eng._track_sent_mid('10', timeout=0.02))
                self.assertIsNone(getattr(cm_slow.exception, 'sent', 'missing'))
                self.assertTrue(getattr(cm_slow.exception, 'uncertain', False))

    def test_web_engine_composer_read_exception_does_not_click_send_twice(self):
        eng = web_engine.WebEngine({'name': 'A'}, {})
        eng._expected_peer = '-100123'

        class _FakePage:
            class _KB:
                async def press(self, _k):
                    return None

                async def type(self, _t, delay=0):
                    return None

            keyboard = _KB()

            async def evaluate(self, script, arg=None):
                return '-100123'

        eng.page = _FakePage()
        click_mock = AsyncMock(return_value='not_found')
        with patch.object(eng, '_assert_media_clear', new=AsyncMock(return_value=None)), \
             patch.object(eng, 'assert_destination', new=AsyncMock(return_value=None)), \
             patch.object(eng, '_composer_text', new=AsyncMock(return_value='')), \
             patch.object(eng, '_assert_pre_send_unrestricted', new=AsyncMock(return_value=None)), \
             patch.object(eng, '_focus_composer', new=AsyncMock(return_value=object())), \
             patch.object(eng, '_last_out_mid', new=AsyncMock(return_value='5')), \
             patch.object(eng, '_read_composer_dom_text', new=AsyncMock(return_value='/sign')), \
             patch.object(eng, '_read_composer_raw_text', new=AsyncMock(return_value=False)), \
             patch.object(eng, '_wait_connection_ready', new=AsyncMock(return_value=None)), \
             patch.object(eng, '_has_new_outgoing_since', new=AsyncMock(return_value=False)), \
             patch.object(eng, '_track_sent_mid', new=AsyncMock(return_value=None)), \
             patch.object(eng, '_click_send_button', click_mock), \
             patch.object(web_engine.asyncio, 'sleep', new=AsyncMock(return_value=None)):
            asyncio.run(eng.send_text('/sign'))
        # 首次探测 not_found 走 Enter 发送；Enter 后 _read_composer_raw_text 返回 False(DOM 异常) 时不得再补点发送按钮
        self.assertEqual(click_mock.await_count, 1)

    def test_gui_disabled_group_error_excluded_and_api_guards(self):
        with tempfile.TemporaryDirectory(prefix='v1190-gui-') as tmp:
            root = Path(tmp)
            (root / 'data' / 'locks').mkdir(parents=True)
            cfg = copy.deepcopy(FIXTURE)
            cfg['accounts'][0]['groups'].append({'chat': '-9999', 'name': '停用群', 'enabled': False, 'method': 'text', 'message': '/sign'})
            st = {
                '_last': {
                    cfg['accounts'][0]['name']: {
                        '-9999': {'date': '2026-12-20', 'confirm': 'failed', 'error': '停用群历史错误'},
                    }
                }
            }
            with patch.object(config, 'BASE_DIR', root), \
                 patch.object(config, 'CONFIG_PATH', root / 'config.yaml'), \
                 patch.object(gui, 'BASE_DIR', root), \
                 patch.object(gui, 'CONFIG_PATH', root / 'config.yaml'), \
                 patch.object(gui, 'load_state', return_value=st), \
                 patch.dict(gui._RUNTIME_LISTEN, {'host': '127.0.0.1', 'port': 8577, 'token': '', 'dual_stack': False}):
                config.save_config(cfg)
                gui._invalidate_cfg_cache()
                client = gui.app.test_client()
                r_st = client.get('/api/status')
                self.assertEqual(r_st.status_code, 200)
                acc_data = r_st.get_json()['accounts'][0]
                self.assertFalse(acc_data.get('last_error'))

                r_net = client.post('/api/network/check', json={'web_proxy': ['bad']})
                self.assertEqual(r_net.status_code, 400)

                with patch.dict(gui.BOT, {'scanning': True, 'job': {'mode': 'scan', 'scan_account': ''}}):
                    r_ms = client.post('/api/messager/start', json={'preset_id': 'x'})
                self.assertEqual(r_ms.status_code, 409)


if __name__=='__main__': unittest.main()
