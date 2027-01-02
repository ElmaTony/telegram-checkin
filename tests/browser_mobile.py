"""Exercise /m mobile remote UI with anonymous, intercepted APIs across 390px and 320px viewports."""
import asyncio
import copy
import os
import sys
from pathlib import Path
from urllib.parse import urlparse
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE_URL = os.environ.get('CHECKIN_TEST_URL', 'http://127.0.0.1:8577')
OUT = ROOT / 'audit' / 'ui-check'
OUT.mkdir(parents=True, exist_ok=True)
sys.stdout.reconfigure(encoding='utf-8')


async def assert_no_overflow(page, width):
    await page.set_viewport_size({'width': width, 'height': 844 if width >= 380 else 568})
    await page.wait_for_timeout(80)
    bounds = await page.evaluate('''()=>({
        width: innerWidth,
        scroll: document.documentElement.scrollWidth,
        buttons: [...document.querySelectorAll('#m-main button, #m-tabbar button, .m-topbar button')]
            .filter(el => el.getBoundingClientRect().width && el.getBoundingClientRect().right > innerWidth + 1)
            .map(el => el.textContent?.trim() || el.id || el.dataset.action || 'btn')
    })''')
    assert bounds['scroll'] <= width + 1 and not bounds['buttons'], (width, bounds)


async def main():
    posts = []
    errors = []
    seen_tokens = []

    status = {
        'today': '2026-12-15',
        'version': '1.9.0',
        'busy': False,
        'scanning': False,
        'server_time': 1797331200,
        'browser': {'visible_available': False},
        'automation': {'settings': {'enabled': True, 'time': '09:00', 'timezone': 'Asia/Hong_Kong'}},
        'job': None,
        'accounts': [
            {
                'name': '示例账号甲',
                'status': '上次已登录',
                'groups': [
                    {
                        'chat': '-100101',
                        'name': '日常交流群',
                        'method': 'text',
                        'methods': ['text'],
                        'confirm': 'success',
                        'done': True,
                        'sent': True,
                        'replies': ['签到成功 +10 积分'],
                        'evidence': [{'mid': '11', 't': '签到成功 +10 积分'}],
                    },
                    {
                        'chat': '-100102',
                        'name': '技术讨论群',
                        'method': 'text',
                        'methods': ['text'],
                        'confirm': 'failed',
                        'done': False,
                        'sent': False,
                        'error': '网络短暂超时',
                        'feedback_hint': '可尝试单群立即签到或只读补查',
                    },
                ],
            },
            {
                'name': '示例账号乙',
                'status': '需重新登录',
                'last_error': '会话已失效',
                'groups': [
                    {'chat': '-100201', 'name': '资料备份群', 'method': 'text', 'methods': ['text'], 'confirm': None, 'done': False},
                ],
            },
        ],
        'messager': {
            'run_id': '',
            'active': False,
            'status': 'idle',
            'runs': [],
            'queued_ids': [],
            'upcoming_reservations': [],
            'tasks_summary': [],
        },
        'update_status': {'current_version': '1.9.0', 'update_available': False, 'progress': {}},
    }

    messager_data = {
        'ok': True,
        'tasks': [
            {
                'id': 'preset-m1',
                'name': '晚间交流方案',
                'account': '示例账号甲',
                'chat': '-100101',
                'title': '日常交流群',
                'messages': ['大家好', '晚上好', '聊聊近况'],
                'order': 'random',
                'total_count': 20,
                'batch_size': 5,
                'interval_min_seconds': 5,
                'interval_max_seconds': 10,
                'rest_min_seconds': 120,
                'rest_max_seconds': 240,
                'stop_time': '23:00',
                'delete_after_enabled': True,
                'delete_after_seconds': 120,
                'join_checkin': True,
                'reservation': {'enabled': False, 'schedule_mode': 'manual', 'start_time': '20:00', 'end_time': '20:30', 'stop_time': '23:00', 'weekdays': [], 'random_start': False},
            }
        ],
        'runs': [],
        'state': {'run_id': None, 'status': 'idle', 'pending_deletes': [], 'logs': []},
        'corpus_files': [],
        'today_task_counts': {'preset-m1': 3},
        'upcoming_reservations': [],
        'guardrails': {'max_total_count': 5000},
        'auth': {
            'enforced': True,
            'account_count': 2,
            'authorized_count': 1,
            'known_uid_count': 1,
            'has_any_active_license': True,
            'license_count': 1,
            'corrupted_license_file': False,
            'clock_rollback_detected': False,
            'accounts': {
                '示例账号甲': {
                    'account': '示例账号甲', 'uid': '711111111', 'uid_known': True,
                    'uid_source': 'test', 'authorized': True, 'status': 'active',
                    'jti': 'm_demo_1', 'expires_at': 0, 'expires_label': '永久有效',
                    'permanent': True, 'note': '移动测试', 'reason': '',
                },
                '示例账号乙': {
                    'account': '示例账号乙', 'uid': '', 'uid_known': False,
                    'uid_source': '', 'authorized': False, 'status': 'uid_unknown',
                    'jti': '', 'expires_at': 0, 'expires_label': '待识别真实 UID',
                    'permanent': False, 'note': '', 'reason': '尚未缓存 UID',
                },
            },
            'licenses': [
                {
                    'jti': 'm_demo_1', 'kid': 'k1', 'uids': ['711111111'],
                    'iat': 1760000000, 'nbf': 0, 'exp': 0, 'permanent': True,
                    'expires_label': '永久有效', 'note': '移动测试', 'status': 'active',
                }
            ],
            'revocation': {
                'seq': 1, 'synced_at': 1760000000, 'synced_label': '2026-12-15 09:00 UTC',
                'revoked_jti_count': 0, 'revoked_uid_count': 0, 'last_error': '',
            },
        },
    }

    automation_data = {
        'ok': True,
        'revision': 'auto-rev-1',
        'settings': {'enabled': True, 'time': '09:00', 'timezone': 'Asia/Hong_Kong', 'accounts': []},
        'notifications': {'enabled': True, 'only_on_issues': False},
        'key': {'configured': True, 'masked': 'SCT***'},
        'messager_windows': [],
        'update_status': {'current_version': '1.9.0', 'update_available': False, 'progress': {}},
    }

    qr_state = {'account': '示例账号乙', 'status': 'awaiting_password', 'phase': '请输入两步验证密码', 'password_hint': '4位数字', 'remaining_seconds': 240}
    messager_data['corpus_files'] = [{'id': 'cf_a', 'name': '默认语料包.txt', 'line_count': 20}, {'id': 'cf_b', 'name': '备用语料包.txt', 'line_count': 50}]
    checkin_fail_once = False
    status_403_once = False
    expect_403_console = False
    auto_409_once = False
    expect_409_console = False
    logs_fail_once = False
    expect_500_console = False
    log_calls = 0
    messager_get_queries = []

    async def intercept(route):
        nonlocal checkin_fail_once, status_403_once, expect_403_console, auto_409_once, expect_409_console, logs_fail_once, expect_500_console, log_calls
        req = route.request
        url = urlparse(req.url)
        tok = req.headers.get('x-token', '')
        if tok:
            seen_tokens.append(tok)
        if req.method != 'GET':
            body = req.post_data_json or {}
            posts.append({'path': url.path, 'body': copy.deepcopy(body)})
            if url.path == '/api/web_login':
                qr_state['status'] = 'awaiting_password'
                return await route.fulfill(json=qr_state)
            if url.path == '/api/web_login/password':
                if body.get('password') == 'bad':
                    qr_state['password_error'] = '密码错误，请重试'
                    return await route.fulfill(json=qr_state)
                qr_state['status'] = 'completed'
                qr_state['phase'] = '登录成功'
                qr_state.pop('password_error', None)
                return await route.fulfill(json=qr_state)
            if url.path == '/api/messager/tasks':
                messager_data['tasks'] = copy.deepcopy(body.get('tasks', []))
                return await route.fulfill(json=messager_data)
            if url.path == '/api/messager/adjust':
                for r in messager_data['runs']:
                    if r.get('status') == 'paused':
                        r['total_count'] = int(r.get('sent_count') or 0) + int(body.get('remaining_count') or 1)
                        if 'stop_time' in body:
                            r['stop_time'] = body['stop_time']
                            r['hard_stop_time'] = body['stop_time']
                        if 'max_per_minute' in body:
                            r['max_per_minute'] = int(body['max_per_minute'] or 0)
                        if 'corpus_file' in body:
                            r['corpus_file'] = str(body['corpus_file'] or '')
                status['messager']['runs'] = copy.deepcopy(messager_data['runs'])
                return await route.fulfill(json={'ok': True, 'active': True})
            if url.path == '/api/messager/stop':
                acc = body.get('account')
                for r in messager_data['runs']:
                    if (not acc or acc == '__all__' or r.get('account') == acc) and r.get('status') in ('running', 'waiting', 'waiting_checkin', 'paused', 'stopping'):
                        r['status'] = 'stopped'
                        r['paused'] = False
                status['messager']['runs'] = copy.deepcopy(messager_data['runs'])
                status['messager']['active'] = any(r.get('status') in ('running', 'waiting', 'waiting_checkin', 'paused', 'stopping') for r in messager_data['runs'])
                return await route.fulfill(json={'ok': True, 'active': status['messager']['active']})
            if url.path == '/api/messager/reserve':
                for t in messager_data['tasks']:
                    if t['id'] == body.get('preset_id'):
                        t['reservation'] = {
                            'enabled': body.get('schedule_mode') != 'manual',
                            'schedule_mode': body.get('schedule_mode', 'once'),
                            'start_time': body.get('start_time', '20:00'),
                            'end_time': body.get('end_time', '20:30'),
                            'stop_time': t.get('stop_time', ''),
                            'weekdays': body.get('weekdays', []),
                            'random_start': bool(body.get('random_start')),
                        }
                return await route.fulfill(json=messager_data)
            if url.path == '/api/automation':
                if auto_409_once:
                    auto_409_once = False
                    expect_409_console = True
                    automation_data['revision'] = 'rev-409-reloaded'
                    return await route.fulfill(status=409, json={'ok': False, 'error': '配置已被其他窗口修改，请重新载入并合并你的草稿'})
                automation_data['settings'] = copy.deepcopy(body.get('schedule', automation_data['settings']))
                automation_data['notifications'] = copy.deepcopy(body.get('notifications', automation_data['notifications']))
                return await route.fulfill(json={'ok': True, 'revision': 'auto-rev-2'})
            if url.path == '/api/notifications/test':
                return await route.fulfill(json={'ok': True, 'message': '测试通知发送成功'})
            if url.path == '/api/network/check':
                return await route.fulfill(json={
                    'ok': True,
                    'telegram': {'ok': True, 'via': '直连', 'latency_ms': 42},
                    'github': {'ok': True, 'latency_ms': 85},
                })
            if url.path in ('/api/checkin_now', '/api/recheck', '/api/probe'):
                if checkin_fail_once and url.path == '/api/checkin_now':
                    checkin_fail_once = False
                    return await route.fulfill(status=200, json={'ok': False, 'error': '模拟并发冲突，请稍后重试'})
                return await route.fulfill(status=202, json={'ok': True, 'job_id': 'm-job'})
            if url.path == '/api/messager/auth/import':
                auth_obj = messager_data['auth']
                if not any(x.get('jti') == 'm_demo_2' for x in auth_obj['licenses']):
                    auth_obj['licenses'].append({
                        'jti': 'm_demo_2', 'kid': 'k1', 'uids': ['722222222'],
                        'iat': 1765000000, 'nbf': 0, 'exp': 0, 'permanent': True,
                        'expires_label': '永久有效', 'note': '移动导入', 'status': 'active',
                    })
                    auth_obj['license_count'] = len(auth_obj['licenses'])
                if auth_obj['accounts'].get('示例账号乙', {}).get('uid') == '722222222':
                    auth_obj['accounts']['示例账号乙'].update(authorized=True, status='active', jti='m_demo_2', expires_label='永久有效', permanent=True)
                    auth_obj['authorized_count'] = 2
                return await route.fulfill(json={'ok': True, 'imported_count': 1, 'rejected': [], 'auth': copy.deepcopy(auth_obj)})
            if url.path == '/api/messager/auth/remove':
                jti = str(body.get('jti') or '')
                auth_obj = messager_data['auth']
                auth_obj['licenses'] = [x for x in auth_obj['licenses'] if x.get('jti') != jti]
                auth_obj['license_count'] = len(auth_obj['licenses'])
                if jti == 'm_demo_2' and auth_obj['accounts'].get('示例账号乙', {}).get('uid') == '722222222':
                    auth_obj['accounts']['示例账号乙'].update(authorized=False, status='unauthorized', jti='', expires_label='未获授权', permanent=False)
                    auth_obj['authorized_count'] = sum(1 for v in auth_obj['accounts'].values() if v.get('authorized'))
                return await route.fulfill(json={'ok': True, 'removed': True, 'auth': copy.deepcopy(auth_obj)})
            if url.path == '/api/messager/auth/sync':
                auth_obj = messager_data['auth']
                auth_obj['revocation']['seq'] = 2
                return await route.fulfill(json={'ok': True, 'sync': {'ok': True, 'updated': True, 'seq': 2}, 'auth': copy.deepcopy(auth_obj)})
            if url.path == '/api/messager/auth/detect_uid':
                acc = str(body.get('account') or '示例账号乙')
                auth_obj = messager_data['auth']
                auth_obj['accounts'][acc] = {
                    'account': acc, 'uid': '722222222', 'uid_known': True, 'uid_source': 'test',
                    'authorized': True, 'status': 'active', 'jti': 'm_demo_2',
                    'expires_at': 0, 'expires_label': '永久有效', 'permanent': True, 'note': '', 'reason': '',
                }
                auth_obj['known_uid_count'] = 2
                auth_obj['authorized_count'] = 2
                return await route.fulfill(json={'ok': True, 'uid': '722222222', 'auth': copy.deepcopy(auth_obj)})
            return await route.fulfill(json={'ok': True})

        if url.path == '/api/status':
            if status_403_once:
                status_403_once = False
                expect_403_console = True
                return await route.fulfill(status=403, json={'ok': False, 'error': '403 拒绝跨站请求'})
            return await route.fulfill(json=status)
        if url.path == '/api/messager':
            messager_get_queries.append(url.query)
            return await route.fulfill(json=messager_data)
        if url.path == '/api/messager/auth':
            return await route.fulfill(json={'ok': True, 'auth': copy.deepcopy(messager_data['auth'])})
        if url.path == '/api/automation':
            return await route.fulfill(json=automation_data)
        if url.path == '/api/web_login/state':
            return await route.fulfill(json=qr_state)
        if url.path == '/api/logs':
            log_calls += 1
            if logs_fail_once:
                logs_fail_once = False
                expect_500_console = True
                return await route.fulfill(status=500, json={'ok': False, 'error': '模拟日志暂不可用'})
            return await route.fulfill(json={'ok': True, 'text': f'2026-12-15 09:00:0{log_calls} INFO 示例运行日志正常 #{log_calls}\n'})
        raise AssertionError('Unexpected GET: ' + url.path)

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            **({} if Path(p.chromium.executable_path).is_file() else ({'channel': 'msedge'} if sys.platform == 'win32' else {})),
            headless=True,
        )
        page = await browser.new_page(viewport={'width': 390, 'height': 844})
        page.on('pageerror', lambda e: errors.append('pageerror: ' + str(e)))
        def on_console(m):
            nonlocal expect_403_console, expect_409_console, expect_500_console
            if m.type != 'error':
                return
            if expect_403_console and '403 (Forbidden)' in m.text:
                expect_403_console = False
                return
            if expect_409_console and '409 (Conflict)' in m.text:
                expect_409_console = False
                return
            if expect_500_console and '500 (Internal Server Error)' in m.text:
                expect_500_console = False
                return
            errors.append('console: ' + m.text)

        page.on('console', on_console)
        await page.route('**/api/**', intercept)

        # 1) Open /m#token=demo-secret-123 and assert URL token stripped + sessionStorage set + sent via X-Token
        await page.goto(BASE_URL + '/m#token=demo-secret-123')
        await page.get_by_text('今日已完成', exact=True).wait_for()
        assert 'demo-secret-123' in seen_tokens, seen_tokens
        assert await page.evaluate("sessionStorage.getItem('gui_token')") == 'demo-secret-123'
        assert 'token=' not in page.url, page.url

        # Theme switch syncs to dataset.theme and localStorage
        await page.locator('#theme-dark').click()
        assert await page.evaluate("document.documentElement.dataset.theme === 'dark' && localStorage.getItem('theme') === 'dark'")
        await page.locator('#theme-light').click()
        assert await page.evaluate("document.documentElement.dataset.theme === 'light' && localStorage.getItem('theme') === 'light'")

        await assert_no_overflow(page, 390)
        await assert_no_overflow(page, 320)
        await page.set_viewport_size({'width': 390, 'height': 844})

        # 2) Check-in tab & inspect bottom sheet (verifies error block display + direct send from sheet)
        await page.locator('[data-action="filter-checkin"][data-filter="attention"]').click()
        await page.locator('.m-row-card').filter(has_text='技术讨论群').wait_for()
        await page.locator('.m-row-card').filter(has_text='技术讨论群').get_by_role('button', name='详情与证据', exact=True).click()
        await page.locator('#sheet').wait_for(state='visible')
        await page.locator('#sheet').get_by_text('网络短暂超时', exact=False).wait_for()
        await page.locator('#sheet').get_by_role('button', name='立即签到此群', exact=True).click()
        assert any(x['path'] == '/api/checkin_now' and x['body'].get('chats') == ['-100102'] for x in posts), posts
        await assert_no_overflow(page, 390)

        # Verify completed group requires anti-resend confirmation instead of firing immediately
        await page.locator('[data-action="set-status-filter"][data-filter="all"]').click()
        done_card = page.locator('.m-row-card').filter(has_text='日常交流群')
        before_cnt = len([p for p in posts if p['path'] == '/api/checkin_now'])
        await done_card.get_by_role('button', name='单群重签', exact=True).click()
        await page.locator('#sheet').get_by_text('防重发风险确认', exact=False).wait_for()
        assert len([p for p in posts if p['path'] == '/api/checkin_now']) == before_cnt
        await page.locator('#sheet').get_by_role('button', name='取消', exact=True).click()

        # 3) Messager tab: scheme preset quick-edit stop_time + paused adjust stop_time + retry banner / sent==0 resume
        await page.locator('#tab-messager').click()
        await page.locator('.messager-preset-card').filter(has_text='晚间交流方案').wait_for()
        await page.locator('.messager-preset-card').filter(has_text='23:00 停止').wait_for()
        await page.get_by_role('button', name='快捷编辑', exact=True).click()
        await page.locator('#m-preset-edit-form').wait_for(state='visible')
        await page.locator('#m-edit-stop-time').fill('23:40')
        await page.locator('#m-preset-edit-form').get_by_role('button', name='保存方案', exact=True).click()
        await page.locator('.messager-preset-card').filter(has_text='23:40 停止').wait_for()

        # Reserve sheet keeps stop_time read-only
        await page.get_by_role('button', name='预约执行', exact=True).click()
        await page.locator('#m-reserve-form').get_by_text('方案最晚停止时间（只读）', exact=False).wait_for()
        await page.locator('#m-reserve-form').get_by_text('23:40', exact=False).wait_for()
        await page.locator('#sheet').get_by_role('button', name='取消', exact=True).click()

        # Inject paused run + recoverable failed run (sent==0) and check UI controls + overflow
        messager_data['runs'] = [
            {
                'run_id': 'm-paused-1',
                'account': '示例账号甲',
                'chat': '-100101',
                'target_name': '日常交流群',
                'status': 'paused',
                'sent_count': 4,
                'total_count': 20,
                'batch_size': 5,
                'interval_min_seconds': 5,
                'interval_max_seconds': 10,
                'rest_min_seconds': 120,
                'rest_max_seconds': 240,
                'stop_time': '23:40',
                'hard_stop_time': '23:40',
                'can_adjust': True,
                'adjustable_remaining': 16,
                'task': messager_data['tasks'][0],
                'logs': [],
            },
            {
                'run_id': 'm-fail0-1',
                'account': '示例账号乙',
                'chat': '-100201',
                'target_name': '资料备份群',
                'status': 'failed',
                'sent_count': 0,
                'total_count': 10,
                'recoverable_failure': True,
                'auto_retry_count': 0,
                'max_auto_retries': 6,
                'next_auto_retry_at': '2026-12-15T18:45:00+08:00',
                'can_continue': True,
                'task': {'account': '示例账号乙', 'chat': '-100201', 'messages': ['a']},
                'logs': [],
            },
        ]
        status['messager']['runs'] = copy.deepcopy(messager_data['runs'])
        status['messager']['active'] = True
        await page.locator('#m-refresh-btn').click()
        await page.locator('.messager-adjust-box').wait_for(state='visible')
        await page.locator('.messager-adjust-box input[data-adjust-field="stop_time"]').fill('23:55')
        await page.locator('.messager-adjust-box').get_by_role('button', name='应用调整', exact=True).click()
        adj_post = next(reversed([p['body'] for p in posts if p['path'] == '/api/messager/adjust']))
        assert adj_post.get('stop_time') == '23:55', adj_post
        await page.locator('.messager-retry-banner').get_by_text('自动续发重试（第 1/6 次）', exact=False).wait_for()
        await page.get_by_role('button', name='继续发送全部 10 条', exact=True).wait_for()
        await assert_no_overflow(page, 390)
        await assert_no_overflow(page, 320)
        await page.set_viewport_size({'width': 390, 'height': 844})

        # Stop active paused slot so System automation save is unlocked
        await page.locator('.messager-runtime-slot[data-run-account="示例账号甲"]').get_by_role('button', name='停止', exact=True).click()
        await page.locator('.messager-runtime-slot[data-run-account="示例账号甲"] .status-badge').filter(has_text='已手动停止').wait_for()

        # 4) System tab: logs, network check, automation save
        await page.locator('#tab-system').click()
        await page.locator('#m-log-output').get_by_text('示例运行日志正常', exact=False).wait_for()
        await page.get_by_role('button', name='网络与代理体检', exact=True).click()
        await page.locator('#m-main').get_by_text('42 ms', exact=False).wait_for()
        await page.locator('#m-automation-form').get_by_role('button', name='保存设置', exact=True).click()
        assert any(p['path'] == '/api/automation' for p in posts)
        await assert_no_overflow(page, 390)
        await assert_no_overflow(page, 320)

        # 5) Validate static/qrcode.js ISO/IEC 18004 dark module + symmetric BCH format info bits
        qr_check = await page.evaluate('''async ()=>{
            const {encodeQrMatrix} = await import('/static/qrcode.js');
            const g = encodeQrMatrix('http://192.168.10.25:8577/m#token=demo-secret-123');
            if(!g) return {ok:false, reason:'null matrix'};
            const n = g.length;
            const darkMod = g[n - 8][8];
            const copy1 = [];
            for(let i=0;i<6;i++) copy1.push(g[8][i]);
            copy1.push(g[8][7], g[8][8], g[7][8]);
            for(let i=0;i<6;i++) copy1.push(g[5-i][8]);
            const copy2 = [];
            for(let i=0;i<7;i++) copy2.push(g[n-1-i][8]);
            for(let i=0;i<8;i++) copy2.push(g[8][n-8+i]);
            const val1 = copy1.reduce((acc,b)=>(acc<<1)|b, 0) ^ 0x5412;
            const val2 = copy2.reduce((acc,b)=>(acc<<1)|b, 0) ^ 0x5412;
            // BCH(15,5) generator check (poly 0x537)
            let rem = val1;
            for(let i=14;i>=10;i--) if((rem>>i)&1) rem ^= (0x537<<(i-10));
            return {ok: darkMod===1 && val1===val2 && rem===0, n, darkMod, eq:val1===val2, rem};
        }''')
        assert qr_check['ok'], qr_check

        # 6) v1.10.0 mobile stability & max_per_minute regressions:
        await page.locator('#tab-checkin').click()
        await page.locator('[data-action="set-status-filter"][data-filter="all"]').click()
        await page.locator('.m-row-card').first.wait_for()
        first_meta = await page.locator('.m-row-card .m-row-meta').first.inner_text()
        assert 'group' not in first_meta and 'channel' not in first_meta, first_meta
        await page.locator('#m-checkin-query').focus()
        await page.evaluate("window.__qNode = document.querySelector('#m-checkin-query')")
        await page.locator('#m-checkin-query').type('技术')
        assert await page.evaluate("document.querySelector('#m-checkin-query') === window.__qNode && document.activeElement?.id === 'm-checkin-query'")
        await page.locator('#m-checkin-query').fill('')
        status['accounts'][0]['groups'][0]['feedback_hint'] = {'message': '对象形式回执说明'}
        async with page.expect_response('**/api/status'):
            await page.locator('#m-refresh-btn').click()
        await page.locator('.m-row-card').first.get_by_role('button', name='详情与证据', exact=True).click()
        sheet_txt = await page.locator('#sheet').inner_text()
        assert '[object Object]' not in sheet_txt and '对象形式回执说明' in sheet_txt, sheet_txt
        await page.locator('#sheet').get_by_role('button', name='关闭', exact=True).click()

        await page.locator('#tab-messager').click()
        await page.get_by_role('button', name='快捷编辑', exact=True).click()
        await page.locator('#m-edit-mpm-enabled').check()
        await page.locator('#m-edit-mpm-value').fill('4')
        async with page.expect_response(lambda r: urlparse(r.url).path == '/api/messager/tasks' and r.request.method == 'POST'):
            await page.locator('#m-preset-edit-form').get_by_role('button', name='保存方案', exact=True).click()
        mpm_task_post = next(reversed([p['body'] for p in posts if p['path'] == '/api/messager/tasks']))
        assert mpm_task_post['tasks'][0].get('max_per_minute') == 4, mpm_task_post
        await page.locator('.messager-preset-card').get_by_text('≤4 条/分', exact=False).wait_for()

        messager_data['runs'] = [{
            'run_id': 'm-paused-2',
            'account': '示例账号甲',
            'chat': '-100101',
            'target_name': '日常交流群',
            'status': 'paused',
            'sent_count': 4,
            'total_count': 20,
            'batch_size': 5,
            'interval_min_seconds': 5,
            'interval_max_seconds': 10,
            'rest_min_seconds': 120,
            'rest_max_seconds': 240,
            'max_per_minute': 4,
            'corpus_file': 'cf_a',
            'can_adjust': True,
            'adjustable_remaining': 16,
            'task': {**messager_data['tasks'][0], 'corpus_file': 'cf_a'},
            'logs': [],
        }]
        status['messager']['runs'] = copy.deepcopy(messager_data['runs'])
        status['messager']['active'] = True
        await page.locator('#m-refresh-btn').click()
        await page.locator('.messager-adjust-box').wait_for(state='visible')
        await page.locator('.messager-adjust-box select[data-adjust-field="corpus_file"]').select_option('cf_b')
        await page.locator('.messager-adjust-box input[data-adjust-field="max_per_minute"]').fill('6')
        status['messager']['runs'][0]['phase'] = '轮询保护中'
        async with page.expect_response('**/api/status'):
            await page.locator('#m-refresh-btn').click()
        assert await page.locator('.messager-adjust-box input[data-adjust-field="max_per_minute"]').input_value() == '6'
        await page.locator('.messager-adjust-box').get_by_role('button', name='应用调整', exact=True).click()
        adj_mpm_post = next(reversed([p['body'] for p in posts if p['path'] == '/api/messager/adjust']))
        assert adj_mpm_post.get('max_per_minute') == 6 and adj_mpm_post.get('corpus_file') == 'cf_b', adj_mpm_post
        messager_data['runs'] = []
        status['messager']['runs'] = []
        status['messager']['active'] = False

        await page.locator('#tab-overview').click()
        await page.locator('.m-row-card').filter(has_text='示例账号乙').get_by_role('button', name='扫码登录', exact=True).click()
        await page.locator('#m-qr-pwd-input').wait_for(state='visible')
        await page.evaluate("window.__pwdNode = document.querySelector('#m-qr-pwd-input')")
        await page.locator('#m-qr-pwd-input').type('pass12')
        await page.wait_for_timeout(1300)
        assert await page.evaluate("document.querySelector('#m-qr-pwd-input') === window.__pwdNode && document.querySelector('#m-qr-pwd-input').value === 'pass12'")
        await page.locator('#sheet').get_by_role('button', name='关闭', exact=True).click()
        await page.goto('about:blank')
        await page.goto(BASE_URL + '/m#messager?token=%E0%A4%A')
        await page.locator('.messager-preset-card').wait_for(state='visible')

        # 7) Mobile messager auth bar + bottom sheet (detect UID, import token, sync, remove) across 390px & 320px
        await page.locator('#m-messager-auth').wait_for(state='visible')
        await page.locator('#m-messager-auth').get_by_text('已授权 1 / 2 个账号', exact=False).wait_for()
        await assert_no_overflow(page, 390)
        await assert_no_overflow(page, 320)
        await page.set_viewport_size({'width': 390, 'height': 844})

        await page.locator('#m-messager-auth [data-action="messager-open-auth-modal"]').click()
        await page.locator('#messager-auth-import-form').wait_for(state='visible')
        m_auth_txt = await page.locator('#sheet').inner_text()
        assert '未启用' not in m_auth_txt and '已授权 · 永久有效' in m_auth_txt, m_auth_txt
        await page.evaluate("() => { window.__mAuthDraftNode = document.querySelector('#messager-auth-tokens-input'); }")
        await page.locator('#messager-auth-tokens-input').focus()
        await page.locator('#messager-auth-tokens-input').fill('MOBILE-DRAFT-KEEP')
        async with page.expect_response('**/api/messager**'):
            await page.evaluate("() => window.dispatchEvent(new Event('hashchange'))")
        await page.wait_for_timeout(150)
        assert await page.evaluate("() => document.querySelector('#messager-auth-tokens-input') === window.__mAuthDraftNode && document.querySelector('#messager-auth-tokens-input').value === 'MOBILE-DRAFT-KEEP' && document.activeElement?.id === 'messager-auth-tokens-input'")
        await page.locator('#messager-auth-import-form [data-action="messager-detect-uid"]').click()
        await page.locator('#messager-auth-import-form').get_by_text('UID 722222222', exact=False).wait_for()
        await page.locator('#messager-auth-tokens-input').fill('TCML1.mobile2.sig')
        await page.locator('#messager-auth-import-form').get_by_role('button', name='验证并激活授权码', exact=True).click()
        await page.locator('#messager-auth-import-form').get_by_text('m_demo_2', exact=False).wait_for()
        await page.locator('#messager-auth-import-form [data-action="messager-sync-auth"]').click()
        await page.locator('#messager-auth-import-form .messager-auth-rev-foot').get_by_text('seq 2', exact=False).wait_for()
        await page.locator('#messager-auth-import-form [data-action="messager-remove-auth"][data-jti="m_demo_2"]').click()
        await assert_no_overflow(page, 390)
        await assert_no_overflow(page, 320)
        await page.locator('#sheet [data-action="close-sheet"]').first.click()

        # 8) v1.11.0 regression checks: mobile.css 390px 2-col layout + m-span-2 button, V1-V15 QR (incl. V11-M 230B URL), live busy banner, and preset card auth badge sync
        await page.set_viewport_size({'width': 390, 'height': 844})
        await page.locator('#tab-overview').click()
        await page.locator('.m-quick-actions [data-action="run-checkin-messager"]').wait_for(state='visible', timeout=6000)
        overview_layout = await page.evaluate('''() => {
            const qa = document.querySelector('.m-quick-actions');
            const spanBtn = document.querySelector('[data-action="run-checkin-messager"]');
            const cols = qa ? getComputedStyle(qa).gridTemplateColumns.trim().split(/\\s+/).length : 0;
            const qaRect = qa ? qa.getBoundingClientRect() : null;
            const btnRect = spanBtn ? spanBtn.getBoundingClientRect() : null;
            return {
                cols,
                hasSpanClass: Boolean(spanBtn && spanBtn.classList.contains('m-span-2')),
                spansFull: Boolean(qaRect && btnRect && Math.abs(btnRect.right - (qaRect.right - parseFloat(getComputedStyle(qa).paddingRight || '0'))) < 6 && btnRect.width > qaRect.width * 0.7),
            };
        }''')
        assert overview_layout['cols'] == 2 and overview_layout['hasSpanClass'] and overview_layout['spansFull'], overview_layout

        await page.locator('#tab-checkin').click()
        await page.locator('.m-filter-row').wait_for(state='visible', timeout=6000)
        filter_cols = await page.evaluate('''() => {
            const fr = document.querySelector('.m-filter-row');
            return fr ? getComputedStyle(fr).gridTemplateColumns.trim().split(/\\s+/).length : 0;
        }''')
        assert filter_cols == 2, filter_cols

        # Live busy banner reads s.progress & s.activity accurately instead of static '处理中'
        status['busy'] = True
        status['activity'] = '正在读取会话进度'
        status['job'] = {'mode': 'checkin', 'status': 'running'}
        status['progress'] = {'示例账号甲': {'chat': '-100102', 'name': '技术讨论群', 'stage': '等待机器人回复'}}
        await page.locator('#m-refresh-btn').click()
        await page.locator('#m-banner').get_by_text('等待机器人回复', exact=False).wait_for(timeout=6000)
        banner_txt = await page.locator('#m-banner').inner_text()
        assert '示例账号甲' in banner_txt and '技术讨论群' in banner_txt and '等待机器人回复' in banner_txt, banner_txt
        status['busy'] = False
        status['job'] = None
        status['progress'] = {}
        await page.locator('#m-refresh-btn').click()
        await page.locator('#m-banner').wait_for(state='hidden', timeout=6000)

        # Verify V1-V15 QR matrix encoding including V11-M (230 bytes) produces valid matrices & format BCH
        v11_check = await page.evaluate('''async () => {
            const {encodeQrMatrix} = await import('/static/qrcode.js');
            const lengths = [12, 24, 40, 60, 80, 100, 120, 150, 175, 210, 230, 270, 320, 355, 400];
            for (const len of lengths) {
                const payload = 'https://example.invalid/m#' + 'a'.repeat(Math.max(1, len - 26));
                const g = encodeQrMatrix(payload);
                if (!g) return {ok: false, reason: 'null at ' + len};
                const n = g.length;
                if (g[n - 8][8] !== 1) return {ok: false, reason: 'dark module fail at ' + len};
                const c1 = [];
                for (let i = 0; i < 6; i++) c1.push(g[8][i]);
                c1.push(g[8][7], g[8][8], g[7][8]);
                for (let i = 0; i < 6; i++) c1.push(g[5 - i][8]);
                const val = c1.reduce((a, b) => (a << 1) | b, 0) ^ 0x5412;
                let rem = val;
                for (let i = 14; i >= 10; i--) if ((rem >> i) & 1) rem ^= (0x537 << (i - 10));
                if (rem !== 0) return {ok: false, reason: 'bch fail at ' + len};
                if (len === 230 && n !== (4 * 11 + 17)) return {ok: false, reason: 'expected V11 size 61, got ' + n};
            }
            return {ok: true};
        }''')
        assert v11_check['ok'], v11_check

        # Verify preset card auth badge syncs live while bottom sheet is open (no close needed)
        messager_data['tasks'].append({
            'id': 'preset-m2', 'name': '乙账号未授权方案', 'account': '示例账号乙',
            'chat': '-100201', 'title': '资料备份群', 'messages': ['你好'], 'order': 'random',
            'total_count': 5, 'batch_size': 5, 'interval_min_seconds': 5, 'interval_max_seconds': 10,
            'rest_min_seconds': 120, 'rest_max_seconds': 240,
        })
        messager_data['auth']['accounts']['示例账号乙'].update(authorized=False, status='unauthorized', reason='未获授权')
        await page.locator('#tab-messager').click()
        await page.locator('[data-preset-id="preset-m2"] .tag-auth-failed').wait_for(state='visible')
        await page.locator('#m-messager-auth [data-action="messager-open-auth-modal"]').click()
        await page.locator('#messager-auth-tokens-input').fill('TCML1.mobile2.sig')
        await page.locator('#messager-auth-import-form').get_by_role('button', name='验证并激活授权码', exact=True).click()
        await page.locator('[data-preset-id="preset-m2"] .tag-auth-failed').wait_for(state='detached')
        await page.locator('#messager-auth-import-form [data-action="messager-remove-auth"][data-jti="m_demo_2"]').click()
        await page.locator('[data-preset-id="preset-m2"] .tag-auth-failed').wait_for(state='visible')
        await page.locator('#sheet [data-action="close-sheet"]').first.click()

        # 9) v1.11.1 mobile fixes: can_recheck gating, quick-edit uncheck auto-delete, log <details> open preservation across 1s tick, and logout clears #token-input
        await page.locator('#tab-checkin').click()
        await page.locator('[data-action="set-status-filter"][data-filter="all"]').click()
        tech_card = page.locator('.m-row-card').filter(has_text='技术讨论群')
        assert await tech_card.locator('[data-action="recheck-chat"]').is_disabled()
        status['accounts'][0]['groups'][1]['can_recheck'] = True
        async with page.expect_response('**/api/status'):
            await page.locator('#m-refresh-btn').click()
        await tech_card.locator('[data-action="recheck-chat"]:not([disabled])').wait_for(state='visible')
        assert not await tech_card.locator('[data-action="recheck-chat"]').is_disabled()
        status['accounts'][0]['groups'][1]['can_recheck'] = False

        await page.locator('#tab-messager').click()
        await page.locator('[data-preset-id="preset-m1"]').get_by_role('button', name='快捷编辑', exact=True).click()
        await page.locator('#m-edit-del-enabled').uncheck()
        assert await page.locator('#m-edit-del-seconds').is_disabled()
        async with page.expect_response(lambda r: urlparse(r.url).path == '/api/messager/tasks' and r.request.method == 'POST'):
            await page.locator('#m-preset-edit-form').get_by_role('button', name='保存方案', exact=True).click()
        del_post = next(reversed([p['body'] for p in posts if p['path'] == '/api/messager/tasks']))
        assert del_post['tasks'][0].get('delete_after_enabled') is False, del_post

        # Keep <details class="messager-logs"> open across 1s runtime countdown refresh
        running_slot = [{
            'run_id': 'm-logs-keep-1',
            'account': '示例账号甲',
            'chat': '-100101',
            'target_name': '日常交流群',
            'status': 'waiting',
            'sent_count': 1,
            'total_count': 5,
            'batch_size': 5,
            'next_send_at': '2026-12-30T12:00:00Z',
            'task': messager_data['tasks'][0],
            'logs': [{'time': '2026-12-15T20:00:00Z', 'ok': True, 'index': 1, 'text': '示例已发送消息'}],
        }]
        messager_data['runs'] = copy.deepcopy(running_slot)
        status['messager']['runs'] = copy.deepcopy(running_slot)
        status['messager']['active'] = True
        async with page.expect_response('**/api/status'):
            await page.locator('#m-refresh-btn').click()
        await page.locator('#m-messager-runtime details.messager-logs summary').click()
        assert await page.evaluate("Boolean(document.querySelector('#m-messager-runtime details.messager-logs')?.open)")
        await page.wait_for_timeout(1300)
        assert await page.evaluate("Boolean(document.querySelector('#m-messager-runtime details.messager-logs')?.open)")
        messager_data['runs'] = []
        status['messager']['runs'] = []
        status['messager']['active'] = False

        # Logout clears #token-input and opens token dialog cleanly
        await page.evaluate("() => { const inp = document.querySelector('#token-input'); if (inp) inp.value = 'leftover-tok'; }")
        await page.locator('#logout-token-btn').click()
        await page.locator('#token-dialog').wait_for(state='visible')
        assert await page.locator('#token-input').input_value() == ''
        await page.evaluate("() => { const d = document.querySelector('#token-dialog'); if (d?.open) d.close(); }")

        # System automation draft persists across background refresh & static active tab pill visible
        await page.locator('#tab-system').click()
        await page.locator('#m-sch-time').fill('11:25')
        async with page.expect_response('**/api/automation'):
            await page.locator('#m-refresh-btn').click()
        assert await page.locator('#m-sch-time').input_value() == '11:25'
        assert await page.evaluate("document.querySelectorAll('#lg-optical-defs, .lg-lens').length === 0")
        tab_cur_bg = await page.locator('#m-tabbar button[aria-current="page"]').evaluate('el => getComputedStyle(el).backgroundColor')
        assert tab_cur_bg not in ('', 'transparent', 'rgba(0, 0, 0, 0)'), tab_cur_bg

        # v1.12.1 mobile fixes: sheet stays open when API fails, quick-edit rejects non-integer interval, and time normalizes on focusout
        await page.locator('#m-sch-time').fill('9:05')
        await page.locator('#m-sch-time').dispatch_event('focusout')
        assert await page.locator('#m-sch-time').input_value() == '09:05'
        await page.locator('#tab-overview').click()
        checkin_fail_once = True
        await page.locator('[data-action="run-todo"]').click()
        await page.locator('#sheet [data-action="confirm-run-todo"]').click()
        await page.locator('.toast.error').filter(has_text='模拟并发冲突').wait_for(state='visible')
        assert await page.evaluate("Boolean(document.querySelector('#sheet')?.open)")
        await page.locator('#sheet [data-action="close-sheet"]').first.click()
        await page.locator('#tab-messager').click()
        await page.locator('[data-preset-id="preset-m1"] [data-action="m-edit-preset"]').click()
        await page.evaluate("() => { const f = document.querySelector('#m-preset-edit-form'); if (f) f.noValidate = true; }")
        await page.locator('#m-preset-edit-form input[name="interval_min_seconds"]').fill('5.5')
        await page.locator('#m-preset-edit-form button[type="submit"]').click()
        await page.locator('#m-preset-edit-err').filter(has_text='整数').wait_for(state='visible')
        assert await page.evaluate("Boolean(document.querySelector('#sheet')?.open)")
        await page.locator('#sheet [data-action="close-sheet"]').first.click()

        # v1.12.3 mobile fixes: .m-seg keeps #m-checkin-query focused, automation dirty reverts + reset button, and paused adjust unblocks when resumed externally
        await page.locator('#tab-checkin').click()
        await page.locator('#m-checkin-query').focus()
        await page.evaluate("window.__segQNode = document.querySelector('#m-checkin-query')")
        await page.locator('[data-action="set-status-filter"][data-filter="todo"]').click()
        assert await page.evaluate("document.querySelector('#m-checkin-query') === window.__segQNode")
        assert await page.locator('[data-action="set-status-filter"][data-filter="todo"]').get_attribute('aria-pressed') == 'true'
        await page.locator('[data-action="set-status-filter"][data-filter="all"]').click()

        await page.locator('#tab-system').click()
        await page.locator('#m-sch-time').fill('11:25')
        await page.locator('[data-action="reset-automation-draft"]').wait_for(state='visible')
        assert await page.locator('[data-action="test-notification"]').is_disabled()
        await page.locator('#m-sch-time').fill('09:00')
        await page.locator('[data-action="reset-automation-draft"]').wait_for(state='hidden')
        assert not await page.locator('[data-action="test-notification"]').is_disabled()
        await page.locator('#m-sch-time').fill('10:15')
        await page.locator('[data-action="reset-automation-draft"]').click()
        assert await page.locator('#m-sch-time').input_value() == '09:00'

        messager_data['runs'] = [{
            'run_id': 'm-paused-ext', 'account': '示例账号甲', 'chat': '-100101',
            'target_name': '日常交流群', 'status': 'paused', 'sent_count': 2, 'total_count': 10,
            'batch_size': 5, 'interval_min_seconds': 5, 'interval_max_seconds': 10,
            'rest_min_seconds': 120, 'rest_max_seconds': 240, 'can_adjust': True,
            'adjustable_remaining': 8, 'task': messager_data['tasks'][0], 'logs': [],
        }]
        status['messager']['runs'] = copy.deepcopy(messager_data['runs'])
        status['messager']['active'] = True
        await page.locator('#tab-messager').click()
        await page.locator('.messager-adjust-box input[data-adjust-field="remaining_count"]').fill('12')
        messager_data['runs'][0]['status'] = 'waiting'
        messager_data['runs'][0]['can_adjust'] = False
        status['messager']['runs'] = copy.deepcopy(messager_data['runs'])
        async with page.expect_response('**/api/status'):
            await page.locator('#m-refresh-btn').click()
        await page.locator('.messager-adjust-box').wait_for(state='detached')
        messager_data['runs'] = []
        status['messager']['runs'] = []
        status['messager']['active'] = False
        async with page.expect_response('**/api/status'):
            await page.locator('#m-refresh-btn').click()

        # v1.12.4 mobile fixes: 403 banner auto-clears after recovery, system refresh reloads logs, sheet errors clear on input & times zero-pad
        status_403_once = True
        async with page.expect_response('**/api/status'):
            await page.locator('#m-refresh-btn').click()
        await page.locator('#m-banner').get_by_text('403', exact=False).wait_for(state='visible')
        async with page.expect_response('**/api/status'):
            await page.locator('#m-refresh-btn').click()
        await page.locator('#m-banner').wait_for(state='hidden')

        before_tab_logs = log_calls
        async with page.expect_response('**/api/logs**'):
            await page.locator('#tab-system').click()
        assert log_calls > before_tab_logs, (before_tab_logs, log_calls)
        before_logs = log_calls
        async with page.expect_response('**/api/logs**'):
            await page.locator('#m-refresh-btn').click()
        assert log_calls > before_logs, (before_logs, log_calls)

        await page.locator('#tab-messager').click()
        await page.locator('[data-preset-id="preset-m1"] [data-action="m-edit-preset"]').click()
        await page.evaluate("() => { const f = document.querySelector('#m-preset-edit-form'); if (f) f.noValidate = true; }")
        await page.locator('#m-preset-edit-form input[name="interval_min_seconds"]').fill('5.5')
        await page.locator('#m-preset-edit-form button[type="submit"]').click()
        await page.locator('#m-preset-edit-err').wait_for(state='visible')
        await page.locator('#m-preset-edit-form input[name="interval_min_seconds"]').fill('5')
        await page.locator('#m-preset-edit-err').wait_for(state='hidden')
        await page.locator('#m-edit-stop-enabled').check()
        await page.locator('#m-edit-stop-time').fill('9:5')
        await page.locator('#m-edit-stop-time').dispatch_event('focusout')
        assert await page.locator('#m-edit-stop-time').input_value() == '09:05'
        await page.locator('#sheet [data-action="close-sheet"]').first.click()

        await page.locator('[data-preset-id="preset-m1"] [data-action="messager-preset-reserve"]').click()
        await page.evaluate("() => { const f = document.querySelector('#m-reserve-form'); if (f) f.noValidate = true; }")
        await page.locator('#m-reserve-form input[name="start_time"]').fill('8:5')
        await page.locator('#m-reserve-form input[name="start_time"]').dispatch_event('focusout')
        assert await page.locator('#m-reserve-form input[name="start_time"]').input_value() == '08:05'
        await page.locator('#m-reserve-form input[name="end_time"]').fill('08:05')
        await page.locator('#m-reserve-form button[type="submit"]').click()
        await page.locator('#m-reserve-err').wait_for(state='visible')
        await page.locator('#m-reserve-form input[name="end_time"]').fill('08:30')
        await page.locator('#m-reserve-err').wait_for(state='hidden')
        await page.locator('#sheet [data-action="close-sheet"]').first.click()

        # v1.13.0: mobile /api/messager requests omit local_corpus payload
        assert messager_get_queries and all('include_local_corpus=0' in q for q in messager_get_queries), messager_get_queries

        # v1.14.0: 409 conflict triggers auto-reload toast; native Liquid Glass toggle styling active on #m-sch-enabled
        await page.locator('#tab-system').click()
        await page.locator('#m-sch-enabled').wait_for(state='visible')
        toggle_style = await page.evaluate('''() => {
            const el = document.querySelector('#m-sch-enabled');
            const cs = el ? getComputedStyle(el) : null;
            return {
                appearance: cs?.appearance || cs?.webkitAppearance || '',
                width: el ? el.getBoundingClientRect().width : 0,
            };
        }''')
        assert toggle_style['appearance'] == 'none' and toggle_style['width'] >= 36, toggle_style
        auto_409_once = True
        await page.locator('#m-automation-form button[type="submit"]').click()
        await page.locator('.toast').filter(has_text='自动重载最新配置').wait_for(state='visible')

        # v1.14.1: .m-banner position/overflow 约束、无 SendKey 取消勾选不锁死、phase/logs 变化触发同步、预约表单脏保护
        banner_box = await page.evaluate('''() => {
            const el = document.querySelector('#m-banner');
            const cs = el ? getComputedStyle(el) : null;
            return {pos: cs?.position || '', ov: cs?.overflow || ''};
        }''')
        assert banner_box['pos'] == 'relative' and 'hidden' in banner_box['ov'], banner_box

        automation_data['key'] = {'configured': False, 'masked': ''}
        automation_data['notifications'] = {'enabled': True, 'only_on_issues': True}
        await page.locator('#tab-overview').click()
        await page.locator('#tab-system').click()
        await page.locator('#m-noti-enabled').wait_for(state='visible')
        assert not await page.locator('#m-noti-enabled').is_disabled()
        await page.locator('#m-noti-enabled').uncheck()
        await page.locator('#m-refresh-btn').click()
        await page.wait_for_timeout(120)
        assert not await page.locator('#m-noti-enabled').is_disabled()
        automation_data['key'] = {'configured': True, 'masked': 'SCT***'}

        # 仅 phase / logs 变化时 mobileMessagerSummarySig 立即触发 /api/messager 同步刷新
        async with page.expect_response('**/api/messager**'):
            await page.locator('#tab-messager').click()
        live_slot = [{
            'run_id': 'm-phase-sig', 'account': '示例账号甲', 'chat': '-100101',
            'target_name': '日常交流群', 'status': 'running', 'phase': '阶段一初始化',
            'sent_count': 1, 'total_count': 5, 'batch_size': 5,
            'task': messager_data['tasks'][0],
            'logs': [{'time': '2026-12-15T20:00:00Z', 'ok': True, 'index': 1, 'text': '首条消息'}],
        }]
        messager_data['runs'] = copy.deepcopy(live_slot)
        status['messager']['runs'] = copy.deepcopy(live_slot)
        status['messager']['active'] = True
        async with page.expect_response('**/api/messager**'):
            await page.locator('#m-refresh-btn').click()
        await page.locator('#m-messager-runtime').get_by_text('阶段一初始化', exact=False).wait_for(state='visible')
        before_msg_reqs = len(messager_get_queries)
        live_slot[0]['phase'] = '阶段二等待下句'
        live_slot[0]['logs'].append({'time': '2026-12-15T20:00:10Z', 'ok': True, 'index': 1, 'text': '已记录第二条事件'})
        messager_data['runs'] = copy.deepcopy(live_slot)
        status['messager']['runs'] = copy.deepcopy(live_slot)
        await page.locator('#m-messager-runtime').get_by_text('阶段二等待下句', exact=False).wait_for(state='visible', timeout=10000)
        assert len(messager_get_queries) > before_msg_reqs
        messager_data['runs'] = []
        status['messager']['runs'] = []
        status['messager']['active'] = False
        async with page.expect_response('**/api/status'):
            await page.locator('#m-refresh-btn').click()

        # #m-reserve-form 有输入修改时触发 cancel 保护，不被 Esc 静默丢弃
        await page.locator('[data-preset-id="preset-m1"] [data-action="messager-preset-reserve"]').click()
        await page.locator('#m-reserve-form input[name="start_time"]').fill('21:15')
        await page.evaluate("() => document.querySelector('#sheet')?.dispatchEvent(new Event('cancel', {cancelable: true}))")
        await page.locator('.toast').filter(has_text='未保存输入').wait_for(state='visible')
        await page.locator('#sheet [data-action="close-sheet"]').first.click()

        # v1.14.2: 移动端启动已过子时段方案时自动提示并勾选 #m-start-ignore-wins；系统 Tab 自动同步远端 automation 变更
        orig_preset0 = copy.deepcopy(messager_data['tasks'][0])
        messager_data['tasks'][0]['windows_enabled'] = True
        messager_data['tasks'][0]['windows'] = [{'id': 'w-past', 'start_time': '00:05', 'end_time': '00:15', 'count': 5}]
        status['server_time'] = 1797336000  # 2026-12-15 20:00 HKT，远晚于 00:15
        async with page.expect_response('**/api/messager**'):
            await page.locator('#m-refresh-btn').click()
        await page.locator('[data-preset-id="preset-m1"] [data-action="m-start-preset"]').click()
        await page.locator('#m-start-ignore-wins').wait_for(state='visible')
        assert await page.locator('#m-start-ignore-wins').is_checked()
        assert '已过结束时间' in (await page.locator('#sheet').inner_text())
        await page.locator('#sheet [data-action="close-sheet"]').first.click()
        messager_data['tasks'][0] = orig_preset0

        await page.locator('#tab-system').click()
        await page.locator('#m-sch-time').wait_for(state='visible')
        if await page.locator('[data-action="reset-automation-draft"]').is_visible():
            await page.locator('[data-action="reset-automation-draft"]').click()
        automation_data['settings']['time'] = '11:25'
        status['automation']['settings']['time'] = '11:25'
        async with page.expect_response('**/api/automation'):
            await page.locator('#m-refresh-btn').click()
        await page.wait_for_function("document.querySelector('#m-sch-time')?.value === '11:25'", timeout=5000)

        # v1.14.3: 移动端 draft_warning 顶部横幅显示 + 1 秒倒计时原地更新不重建 #m-messager-runtime + 暂停调参关闭撤回不传 delete_after_seconds
        status['accounts'][0]['groups'][0]['draft_warning'] = '草稿未能自动恢复'
        async with page.expect_response('**/api/status'):
            await page.locator('#m-refresh-btn').click()
        await page.locator('#m-banner').filter(has_text='原草稿恢复待核对').wait_for(state='visible')
        status['accounts'][0]['groups'][0].pop('draft_warning', None)

        await page.locator('#tab-messager').click()
        paused_m_slot = [{
            'run_id': 'm-v1143-p', 'account': '示例账号甲', 'chat': '-100101',
            'target_name': '日常交流群', 'status': 'paused', 'paused': True,
            'phase': '已暂停等待调整', 'sent_count': 1, 'total_count': 6,
            'adjustable_remaining': 5, 'batch_size': 5,
            'interval_min_seconds': 5, 'interval_max_seconds': 10,
            'rest_min_seconds': 60, 'rest_max_seconds': 120,
            'delete_after_enabled': True, 'delete_after_seconds': 60,
            'next_send_at': '2099-01-01T00:00:00Z',
            'task': copy.deepcopy(messager_data['tasks'][0]),
            'logs': [],
        }]
        messager_data['runs'] = copy.deepcopy(paused_m_slot)
        status['messager']['runs'] = copy.deepcopy(paused_m_slot)
        status['messager']['active'] = True
        async with page.expect_response('**/api/status'):
            await page.locator('#m-refresh-btn').click()
        await page.locator('#m-messager-runtime .messager-adjust-box').wait_for(state='visible')
        await page.evaluate("() => { window.__mRtHeadRef = document.querySelector('#m-messager-runtime .messager-runtime-head'); }")
        await page.wait_for_timeout(1200)
        assert await page.evaluate("() => window.__mRtHeadRef === document.querySelector('#m-messager-runtime .messager-runtime-head')"), 'mobile 1s countdown should patch in-place'
        await page.locator('#m-messager-runtime [data-adjust-field="delete_after_seconds"]').fill('')
        await page.locator('#m-messager-runtime [data-adjust-field="delete_after_enabled"]').uncheck()
        m_adj_before = len([p for p in posts if p['path'] == '/api/messager/adjust'])
        await page.locator('#m-messager-runtime [data-action="apply-messager-adjust"]').click()
        await page.wait_for_timeout(200)
        m_adj_posts = [p for p in posts if p['path'] == '/api/messager/adjust']
        assert len(m_adj_posts) > m_adj_before
        assert 'delete_after_seconds' not in m_adj_posts[-1]['body'], m_adj_posts[-1]['body']
        messager_data['runs'] = []
        status['messager']['runs'] = []
        status['messager']['active'] = False

        # v1.14.4: 移动端打开底部抽屉后触发 hashchange 切页时自动关闭抽屉，不悬空遮挡
        await page.locator('[data-preset-id="preset-m1"] [data-action="m-start-preset"]').click()
        await page.locator('#sheet[open]').wait_for(state='visible')
        await page.evaluate("window.location.hash='#overview'")
        await page.locator('#sheet').wait_for(state='hidden')

        # v1.14.5: 1) 群聊发言运行期间移动端「保存设置」保持可用而重启/更新禁用；2) 聚焦输入时跨 Tab hashchange 不卡死；3) 后台更新态不误锁普通业务按钮
        active_m_slot = [{
            'run_id': 'm-v1145-run', 'account': '示例账号甲', 'chat': '-100101',
            'target_name': '日常交流群', 'status': 'running', 'phase': '发送中',
            'sent_count': 1, 'total_count': 5, 'batch_size': 5,
            'task': copy.deepcopy(messager_data['tasks'][0]), 'logs': [],
        }]
        messager_data['runs'] = copy.deepcopy(active_m_slot)
        status['messager']['runs'] = copy.deepcopy(active_m_slot)
        status['messager']['active'] = True
        await page.locator('#tab-system').click()
        await page.locator('#m-automation-form button[type="submit"]').wait_for(state='visible')
        assert not await page.locator('#m-automation-form button[type="submit"]').is_disabled()
        if await page.locator('[data-action="apply-update"]').count() > 0:
            assert await page.locator('[data-action="apply-update"]').first.is_disabled()
        # 聚焦系统页输入框时触发 hashchange 切到签到 Tab，立即切换渲染不卡死
        await page.locator('#m-sch-time').focus()
        await page.evaluate("window.location.hash='#checkin'")
        await page.locator('#m-checkin-query').wait_for(state='visible')
        # 后台更新中时普通刷新/操作锁释放不被误锁死
        status['update_status'] = {'current_version': '1.14.4', 'progress': {'in_progress': True, 'phase': 'downloading'}}
        messager_data['runs'] = []
        status['messager']['runs'] = []
        status['messager']['active'] = False
        async with page.expect_response('**/api/status'):
            await page.locator('#m-refresh-btn').click()
        await page.wait_for_function("() => !document.querySelector('#m-refresh-btn')?.disabled", timeout=3000)
        status['update_status'] = {'current_version': '1.14.4', 'progress': {}}

        # v1.19.0: 1) 移动端全页零动效（无动画/无过渡/无背景模糊/无 SVG 折射与滑动透镜）
        m_static = await page.evaluate(r'''() => {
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
            return {
                opticalDefs: document.querySelectorAll('#lg-optical-defs').length,
                lensCount: document.querySelectorAll('.lg-lens').length,
                offenders,
            };
        }''')
        assert m_static['opticalDefs'] == 0 and m_static['lensCount'] == 0 and not m_static['offenders'], m_static

        # 2) 同系统阻断行：直接点击卡片主体即打开详情抽屉，且详情抽屉与确认抽屉均提示同系统防重发风险
        status['accounts'][0]['groups'][0]['share_group'] = '同系统测试'
        status['accounts'][0]['groups'].append({
            'chat': '-100103', 'name': '同系统副群', 'method': 'text', 'methods': ['text'],
            'share_group': '同系统测试', 'confirm': None, 'done': False,
        })
        await page.locator('#tab-checkin').click()
        async with page.expect_response('**/api/status'):
            await page.locator('#m-refresh-btn').click()
        await page.locator('.m-row-card', has_text='同系统副群').locator('.m-row-title').click()
        await page.locator('#sheet').filter(has_text='同系统其他会话今日已有发送或待核对记录').wait_for(state='visible')
        await page.locator('#sheet [data-action="run-chat-confirm-prompt"]').click()
        await page.locator('#sheet').filter(has_text='触发同系统重复签到').wait_for(state='visible')
        await page.locator('#sheet [data-action="close-sheet"]').first.click()
        status['accounts'][0]['groups'].pop()
        status['accounts'][0]['groups'][0].pop('share_group', None)

        # 3) 退出令牌立即清敏并渲染「工作台已锁定」空态（先拍摄亮/暗双主题实拍图供目视复核）
        await page.locator('#tab-overview').click()
        await page.set_viewport_size({'width': 390, 'height': 844})
        await page.evaluate("() => { document.querySelector('#notifications')?.replaceChildren(); }")
        await page.locator('#theme-light').click()
        await page.wait_for_timeout(150)
        await page.screenshot(path=str(OUT / 'm-overview-light.png'))
        await page.locator('#theme-dark').click()
        await page.wait_for_timeout(150)
        await page.screenshot(path=str(OUT / 'm-overview-dark.png'))
        await page.locator('#tab-checkin').click()
        await page.wait_for_timeout(150)
        await page.screenshot(path=str(OUT / 'm-checkin-dark.png'))
        await page.locator('#theme-light').click()

        await page.evaluate("() => { localStorage.setItem('checkin_gui_token', 'demo-tok-m'); const b = document.querySelector('#logout-token-btn'); if (b) b.hidden = false; }")
        await page.locator('#logout-token-btn').click()
        await page.locator('#token-dialog').wait_for(state='visible')
        assert '工作台已锁定' in await page.locator('#m-main').inner_text()
        assert await page.locator('.m-row-card').count() == 0
        await page.evaluate("() => { const d = document.querySelector('#token-dialog'); if (d?.open) d.close(); }")

        # v1.17.0: 单批方案（缺少/反转 rest_min/max）快捷编辑自动禁用批间休息且保存零报错，切多批后实时启用
        messager_data['tasks'].append({
            'id': 'preset-single-batch', 'name': '单批无休息方案', 'account': '示例账号甲',
            'chat': '-100101', 'title': '日常交流群', 'messages': ['你好呀'], 'order': 'random',
            'total_count': 5, 'batch_size': 5, 'interval_min_seconds': 5, 'interval_max_seconds': 10,
            'rest_min_seconds': 300, 'rest_max_seconds': 100,
        })
        await page.locator('#tab-messager').click()
        await page.locator('#m-refresh-btn').click()
        await page.locator('[data-preset-id="preset-single-batch"] [data-action="m-edit-preset"]').click()
        await page.locator('#m-preset-edit-form').wait_for(state='visible')
        assert await page.locator('#m-preset-edit-form input[name="rest_min_seconds"]').is_disabled()
        assert await page.locator('#m-preset-edit-form input[name="rest_max_seconds"]').is_disabled()
        async with page.expect_response(lambda r: urlparse(r.url).path == '/api/messager/tasks' and r.request.method == 'POST'):
            await page.locator('#m-preset-edit-form').get_by_role('button', name='保存方案', exact=True).click()
        await page.locator('#sheet').wait_for(state='hidden')
        # 切为多批时批间休息输入框实时恢复可用
        await page.locator('[data-preset-id="preset-single-batch"] [data-action="m-edit-preset"]').click()
        await page.locator('#m-preset-edit-form input[name="total_count"]').fill('10')
        assert not await page.locator('#m-preset-edit-form input[name="rest_min_seconds"]').is_disabled()
        await page.locator('#sheet [data-action="close-sheet"]').first.click()
        messager_data['tasks'] = [t for t in messager_data['tasks'] if t.get('id') != 'preset-single-batch']

        # v1.16.0: 移动端日志拉取失败展示错误重试提示，重新刷新可恢复
        await page.locator('#tab-system').click()
        await page.locator('#m-log-output').wait_for(state='visible')
        await page.evaluate("() => { const el = document.querySelector('#m-log-output'); if (el) el.textContent = ''; }")
        logs_fail_once = True
        await page.locator('[data-action="refresh-logs"]').click()
        await page.locator('.toast.error').filter(has_text='模拟日志暂不可用').wait_for(state='visible')
        await page.locator('[data-action="refresh-logs"]').click()
        await page.locator('#m-log-output').filter(has_text='示例运行日志正常').wait_for(state='visible')

        # v1.18.0: 1) 时间输入 0930 / 全角 ９：３０ 规范化；2) 日志级别含 CRITICAL 且切级失败不残留旧级日志；3) 详情抽屉防重发二次复核；4) Liquid Glass 3.0 光学防嵌套与顶栏折射
        await page.locator('#m-sch-time').fill('0930')
        await page.locator('#m-sch-time').dispatch_event('focusout')
        assert await page.locator('#m-sch-time').input_value() == '09:30'
        await page.locator('#m-sch-time').fill('９：０５')
        await page.locator('#m-sch-time').dispatch_event('focusout')
        assert await page.locator('#m-sch-time').input_value() == '09:05'
        if await page.locator('[data-action="reset-automation-draft"]').is_visible():
            await page.locator('[data-action="reset-automation-draft"]').click()

        log_sel_info = await page.evaluate('''() => {
            const sel = document.querySelector('#m-log-level');
            return {
                hasCritical: Boolean(sel && [...sel.options].some(o => o.value === 'CRITICAL')),
                inlineStyle: sel ? (sel.getAttribute('style') || '') : '',
            };
        }''')
        assert log_sel_info['hasCritical'] and 'font-size' not in log_sel_info['inlineStyle'], log_sel_info
        logs_fail_once = True
        async with page.expect_response(lambda r: urlparse(r.url).path == '/api/logs' and r.status == 500):
            await page.locator('#m-log-level').select_option('ERROR')
        await page.locator('#m-log-output').filter(has_text='日志加载失败').wait_for(state='visible')
        assert '示例运行日志正常' not in await page.locator('#m-log-output').inner_text()
        await page.locator('#m-log-level').select_option('')
        await page.locator('#m-log-output').filter(has_text='示例运行日志正常').wait_for(state='visible')

        # 详情抽屉打开时后台状态从 failed 变为 success，点击「立即签到」必须二次复核弹防重发确认框
        await page.locator('#tab-checkin').click()
        await page.locator('[data-action="set-status-filter"][data-filter="all"]').click()
        await page.locator('.m-row-card', has_text='技术讨论群').locator('.m-row-title').click()
        await page.locator('#sheet [data-action="run-chat"]').wait_for(state='visible')
        status['accounts'][0]['groups'][1]['confirm'] = 'success'
        status['accounts'][0]['groups'][1]['done'] = True
        status['accounts'][0]['groups'][1]['sent'] = True
        async with page.expect_response('**/api/status'):
            await page.evaluate("() => document.querySelector('#m-refresh-btn')?.click()")
        before_ci_posts = len([p for p in posts if p['path'] == '/api/checkin_now'])
        await page.locator('#sheet [data-action="run-chat"]').click()
        await page.locator('#sheet').filter(has_text='确认单群重签').wait_for(state='visible')
        assert len([p for p in posts if p['path'] == '/api/checkin_now']) == before_ci_posts
        await page.locator('#sheet [data-action="close-sheet"]').first.click()
        status['accounts'][0]['groups'][1]['confirm'] = 'failed'
        status['accounts'][0]['groups'][1]['done'] = False
        status['accounts'][0]['groups'][1]['sent'] = False

        # v1.19.0 移动端静态视觉层级与交互细节验收：无折射无模糊、选中态清晰静态高亮、风险确认按钮互斥不叠 primary+danger
        await page.locator('#tab-checkin').click()
        seg_cur_bg = await page.locator('.m-seg button[aria-pressed="true"]').evaluate('el => getComputedStyle(el).backgroundColor')
        assert seg_cur_bg not in ('', 'transparent', 'rgba(0, 0, 0, 0)'), seg_cur_bg
        await page.locator('#tab-overview').click()
        static_mob = await page.evaluate('''() => {
            const tb = document.querySelector('.m-topbar');
            const tabCur = document.querySelector('#m-tabbar button[aria-current="page"]');
            const staticKpi = document.querySelector('.m-kpi.is-static');
            return {
                refractReady: document.documentElement.classList.contains('lg-refract-ready'),
                topbarBackdrop: tb ? (getComputedStyle(tb).backdropFilter || getComputedStyle(tb).webkitBackdropFilter || 'none') : 'none',
                tabLensCount: document.querySelectorAll('.lg-lens').length,
                tabCurBg: tabCur ? getComputedStyle(tabCur).backgroundColor : '',
                hasStaticKpi: Boolean(staticKpi),
            };
        }''')
        assert (not static_mob['refractReady']) and static_mob['topbarBackdrop'] in ('', 'none') and static_mob['tabLensCount'] == 0, static_mob
        assert static_mob['tabCurBg'] not in ('', 'transparent', 'rgba(0, 0, 0, 0)'), static_mob
        assert static_mob['hasStaticKpi'], static_mob
        # 校验风险确认按钮不混用 primary 与 danger
        await page.locator('[data-action="run-todo"]').click()
        await page.locator('#sheet [data-action="confirm-run-todo"]').wait_for(state='visible')
        has_both_cls = await page.locator('#sheet [data-action="confirm-run-todo"]').evaluate("el => el.classList.contains('primary') && el.classList.contains('danger')")
        assert not has_both_cls, 'risk confirm button must not have both primary and danger classes'
        await page.locator('#sheet [data-action="close-sheet"]').first.click()

        # v1.20.0: 1) 预约倒计时每秒刷新不归零；2) 预约抽屉 .account-scope 共享样式生效且 .m-sheet-grab 具 touch-action:none；3) 抽屉关闭不残留 history.state；4) 详情抽屉按 source 渲染真实证据标签
        demo_res = [{
            'task_id': 'preset-m1',
            'task_name': '晚间交流方案',
            'account': '示例账号甲',
            'chat': '-100101',
            'target_name': '日常交流群',
            'count': 20,
            'kind': 'scheme',
            'window_id': '__scheme__',
            'schedule_mode': 'daily',
            'start_time': '20:00',
            'end_time': '20:30',
            'stop_time': '23:00',
            'anchor_date': '2026-12-15',
            'active_now': False,
            'seconds_until_start': 600,
        }]
        status['messager']['upcoming_reservations'] = demo_res
        messager_data['upcoming_reservations'] = demo_res
        await page.locator('#tab-messager').click()
        await page.locator('#m-refresh-btn').click()
        await page.locator('.messager-res-cd').first.wait_for(state='visible')
        await page.wait_for_timeout(1300)
        cd_text = (await page.locator('.messager-res-cd').first.inner_text()).strip()
        assert cd_text and '约 0 秒' not in cd_text and ('分' in cd_text), cd_text

        await page.locator('[data-preset-id="preset-m1"] [data-action="messager-preset-reserve"]').click()
        await page.locator('#sheet').wait_for(state='visible')
        sheet_check = await page.evaluate('''() => {
            const grab = document.querySelector('.m-sheet-grab');
            const scope = document.querySelector('#sheet .account-scope');
            return {
                grabTouch: grab ? getComputedStyle(grab).touchAction : '',
                scopeBorder: scope ? getComputedStyle(scope).borderTopWidth : '',
                inSheetHistory: Boolean(window.history.state && window.history.state.mSheet),
            };
        }''')
        assert sheet_check['grabTouch'] == 'none', sheet_check
        assert sheet_check['scopeBorder'] in ('', '0px'), sheet_check
        assert sheet_check['inSheetHistory'], sheet_check
        await page.locator('#sheet [data-action="close-sheet"]').first.click()
        await page.locator('#sheet').wait_for(state='hidden')
        await page.wait_for_timeout(150)
        after_close_state = await page.evaluate('() => Boolean(window.history.state && window.history.state.mSheet)')
        assert not after_close_state, 'closing sheet must unwind history.state.mSheet'
        status['messager']['upcoming_reservations'] = []
        messager_data['upcoming_reservations'] = []

        # 详情抽屉按 item.source 分类并渲染可信回执标签（非 unrelated 为可信，unrelated 入参考区）
        status['accounts'][0]['groups'][0]['evidence'] = [
            {'mid': '21', 't': '弹窗确认签到成功', 'source': 'button_popup'},
            {'mid': '22', 't': '回复本人：+10 积分', 'source': 'reply_to_sent'},
            {'mid': '23', 't': '路人群友闲聊消息', 'source': 'unrelated'},
        ]
        await page.locator('#tab-checkin').click()
        async with page.expect_response('**/api/status'):
            await page.locator('#m-refresh-btn').click()
        await page.locator('.m-row-card', has_text='日常交流群').locator('.m-row-title').click()
        await page.locator('#sheet').wait_for(state='visible')
        sheet_txt = await page.locator('#sheet').inner_text()
        assert '按钮弹窗' in sheet_txt and '回复本人' in sheet_txt and '路人群友闲聊消息' in sheet_txt, sheet_txt
        await page.locator('#sheet [data-action="close-sheet"]').first.click()
        await page.locator('#sheet').wait_for(state='hidden')

        assert not errors, errors
        await browser.close()
        print('Mobile UI verification passed across 390px and 320px viewports')


if __name__ == '__main__':
    asyncio.run(main())
