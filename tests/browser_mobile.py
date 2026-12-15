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

    async def intercept(route):
        req = route.request
        url = urlparse(req.url)
        tok = req.headers.get('x-token', '')
        if tok:
            seen_tokens.append(tok)
        if req.method != 'GET':
            body = req.post_data_json or {}
            posts.append({'path': url.path, 'body': copy.deepcopy(body)})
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
                return await route.fulfill(status=202, json={'ok': True, 'job_id': 'm-job'})
            return await route.fulfill(json={'ok': True})

        if url.path == '/api/status':
            return await route.fulfill(json=status)
        if url.path == '/api/messager':
            return await route.fulfill(json=messager_data)
        if url.path == '/api/automation':
            return await route.fulfill(json=automation_data)
        if url.path == '/api/logs':
            return await route.fulfill(json={'ok': True, 'text': '2026-12-15 09:00:01 INFO 示例运行日志正常\n'})
        raise AssertionError('Unexpected GET: ' + url.path)

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            **({} if Path(p.chromium.executable_path).is_file() else ({'channel': 'msedge'} if sys.platform == 'win32' else {})),
            headless=True,
        )
        page = await browser.new_page(viewport={'width': 390, 'height': 844})
        page.on('pageerror', lambda e: errors.append('pageerror: ' + str(e)))
        page.on('console', lambda m: errors.append('console: ' + m.text) if m.type == 'error' else None)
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

        # 2) Check-in tab & inspect bottom sheet
        await page.locator('[data-action="filter-checkin"][data-filter="attention"]').click()
        await page.locator('.m-row-card').filter(has_text='技术讨论群').wait_for()
        await page.locator('.m-row-card').filter(has_text='技术讨论群').get_by_role('button', name='详情与证据', exact=True).click()
        await page.locator('#sheet').wait_for(state='visible')
        await page.locator('#sheet').get_by_role('button', name='立即签到此群', exact=True).click()
        assert any(x['path'] == '/api/checkin_now' and x['body'].get('chats') == ['-100102'] for x in posts), posts
        await assert_no_overflow(page, 390)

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

        assert not errors, errors
        await browser.close()
        print('Mobile UI verification passed across 390px and 320px viewports')


if __name__ == '__main__':
    asyncio.run(main())
