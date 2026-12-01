"""Exercise the group chat messager UI with anonymous, intercepted APIs. Never sends to Telegram."""
import asyncio
import copy
import json
import os
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE_URL = os.environ.get('CHECKIN_TEST_URL', 'http://127.0.0.1:8577')
OUT = ROOT / 'audit' / 'ui-messager'
OUT.mkdir(parents=True, exist_ok=True)


async def main():
    cfg = {
        'accounts': [
            {
                'name': '示例账号甲',
                'groups': [
                    {'chat': '-101', 'title': '日常交流群', 'method': 'text', 'message': '签到'},
                ],
            }
        ]
    }
    messager_data = {
        'ok': True,
        'tasks': [],
        'today': '2026-12-01',
        'today_counts': {'示例账号甲::-101': 2},
        'state': {
            'run_id': None,
            'status': 'idle',
            'phase': '',
            'task': None,
            'sent_count': 0,
            'total_count': 0,
            'next_send_at': None,
            'stop_reason': '',
            'risk_error': '',
            'logs': [],
        },
        'guardrails': {
            'min_interval_seconds': 60,
            'max_interval_seconds': 86400,
            'max_total_count': 200,
            'max_batch_size': 3,
            'default_daily_limit': 60,
            'max_daily_limit': 200,
            'max_rest_every': 50,
        },
    }
    status = {
        'today': '2026-12-01',
        'busy': False,
        'accounts': [
            {
                'name': '示例账号甲',
                'status': '上次已登录',
                'done': 1,
                'total': 1,
                'groups': [{'chat': '-101', 'name': '日常交流群', 'method': 'text', 'confirm': 'success', 'done': True}],
            }
        ],
        'browser': {'visible_available': True},
        'server_time': 1000,
        'progress': {},
        'job': None,
        'probe': {},
        'messager': {'active': False, 'paused': False, 'status': 'idle', 'sent_count': 0, 'total_count': 0, 'run_id': None},
    }
    posts = []
    errors = []

    async def intercept(route):
        req = route.request
        url = urlparse(req.url)
        query = parse_qs(url.query)
        if req.method != 'GET':
            body = req.post_data_json
            posts.append({'path': url.path, 'body': copy.deepcopy(body)})
            if url.path == '/api/messager/tasks':
                messager_data['tasks'] = copy.deepcopy(body['tasks'])
                for i, t in enumerate(messager_data['tasks'], 1):
                    t['id'] = t.get('id') or f'preset-{i}'
                return await route.fulfill(json=messager_data)
            if url.path == '/api/messager/probe':
                return await route.fulfill(json={
                    'ok': True,
                    'account': body['account'],
                    'chat': body['chat'],
                    'name': body.get('title') or body['chat'],
                    'topic': body.get('topic') or '',
                    'composer': True,
                    'error': '',
                    'elapsed': 0.85,
                })
            if url.path == '/api/messager/start':
                rt = {
                    'run_id': 'run-1',
                    'status': 'waiting',
                    'phase': '安全间隔等待中（约 120 秒）',
                    'task': copy.deepcopy(body),
                    'sent_count': 1,
                    'total_count': body['total_count'],
                    'next_send_at': '1970-01-01T00:18:40Z',
                    'stop_reason': '',
                    'risk_error': '',
                    'logs': [{'index': 1, 'time': '2026-12-01T10:00:00+08:00', 'text': body['messages'][0], 'mid': '881', 'ok': True}],
                }
                messager_data['state'] = rt
                status['messager'] = {
                    'run_id': 'run-1', 'active': True, 'paused': False, 'status': 'waiting',
                    'phase': rt['phase'], 'sent_count': 1, 'total_count': body['total_count'],
                    'account': body['account'], 'chat': body['chat'], 'target_name': body.get('title') or body['chat'],
                    'topic': body.get('topic', ''), 'next_send_at': '1970-01-01T00:18:40Z',
                }
                return await route.fulfill(status=202, json={'ok': True, 'run_id': 'run-1'})
            if url.path == '/api/messager/pause':
                messager_data['state'].update(status='paused', next_send_at=None, phase='已暂停发送（保留当前进度与语料队列）')
                status['messager'].update(active=True, paused=True, status='paused', next_send_at=None, phase='已暂停发送（保留当前进度与语料队列）')
                return await route.fulfill(json={'ok': True, 'active': True, 'paused': True, 'status': 'paused'})
            if url.path == '/api/messager/resume':
                messager_data['state'].update(status='waiting', next_send_at='1970-01-01T00:18:40Z', phase='已恢复发言任务，继续遵守安全间隔等待…')
                status['messager'].update(active=True, paused=False, status='waiting', next_send_at='1970-01-01T00:18:40Z', phase='已恢复发言任务，继续遵守安全间隔等待…')
                return await route.fulfill(json={'ok': True, 'active': True, 'paused': False, 'status': 'waiting'})
            if url.path == '/api/messager/stop':
                messager_data['state'].update(status='stopped', next_send_at=None, phase='已手动停止（已完成 1 / 3 条）', stop_reason='已手动停止')
                status['messager'].update(active=False, paused=False, status='stopped', next_send_at=None, phase='已手动停止（已完成 1 / 3 条）')
                return await route.fulfill(json={'ok': True, 'active': False, 'status': 'stopped'})
            raise AssertionError('Unexpected POST: ' + url.path)

        if url.path == '/api/config':
            return await route.fulfill(json={**cfg, '_revision': 'fixture'})
        if url.path == '/api/status':
            return await route.fulfill(json=status)
        if url.path == '/api/messager':
            return await route.fulfill(json=messager_data)
        if url.path == '/api/dialogs':
            return await route.fulfill(json={
                'ok': True,
                'dialogs': [
                    {'id': '-201', 'title': '匿名论坛群', 'type': '论坛群 · 含话题', 'is_forum': True},
                    {'id': '-101', 'title': '日常交流群', 'type': '群组/频道', 'is_forum': False},
                ],
                'folders': [],
                'cached': True,
            })
        if url.path == '/api/topics':
            return await route.fulfill(json={
                'ok': True,
                'is_forum': query.get('chat') == ['-201'],
                'topics': [{'id': '31', 'title': '水群区'}, {'id': '32', 'title': '技术区'}] if query.get('chat') == ['-201'] else [],
            })
        raise AssertionError('Unexpected GET: ' + url.path)

    async with async_playwright() as p:
        browser = await p.chromium.launch(**({} if Path(p.chromium.executable_path).is_file() else ({'channel': 'msedge'} if sys.platform == 'win32' else {})), headless=True)
        page = await browser.new_page(viewport={'width': 1440, 'height': 1020})
        page.on('pageerror', lambda e: errors.append(str(e)))
        await page.route('**/api/**', intercept)
        await page.goto(BASE_URL + '/#messager')
        await page.get_by_role('heading', name='群聊定量发言', exact=True).wait_for()

        # Select from chooser (forum chat + required topic) and run read-only target precheck
        await page.get_by_role('button', name='从会话列表选择', exact=True).click()
        await page.get_by_role('button', name='选择话题', exact=True).click()
        await page.get_by_role('combobox', name='发言目标话题', exact=True).select_option('31')
        await page.get_by_role('button', name='只读检查此群', exact=True).click()
        await page.get_by_text('只读检查通过', exact=False).wait_for()

        # Fill custom messages with duplicates, test deduplicate tool & live stats
        await page.locator('#messager-messages').fill('早上好各位\n\n早上好各位\n今天天气不错\n祝大家顺顺利利')
        assert await page.locator('#messager-corpus-count').text_content() == '4'
        assert await page.locator('#messager-corpus-unique').text_content() == '3'
        await page.get_by_role('button', name='去重清理', exact=True).click()
        assert await page.locator('#messager-corpus-count').text_content() == '3'

        # Trigger below-60s risk block
        await page.locator('#messager-interval-min').fill('30')
        await page.get_by_text('绝对禁止低于 60 秒', exact=False).wait_for()
        assert await page.get_by_role('button', name='启动发言任务', exact=True).is_disabled()

        # Verify polling does not wipe draft input
        await page.wait_for_timeout(1500)
        assert await page.locator('#messager-interval-min').input_value() == '30'

        # Apply preset interval
        await page.get_by_role('button', name='3–5 分钟', exact=True).click()
        assert await page.locator('#messager-interval-min').input_value() == '180'
        assert await page.get_by_text('防风控安全校验通过', exact=True).is_visible()

        # Test daily quota block (total > daily_limit)
        await page.locator('#messager-daily-limit').fill('2')
        await page.get_by_text('不能超过单群单日安全上限', exact=False).wait_for()
        assert await page.get_by_role('button', name='启动发言任务', exact=True).is_disabled()
        await page.locator('#messager-daily-limit').fill('60')
        assert await page.get_by_text('防风控安全校验通过', exact=True).is_visible()

        # Switch to window mode, use custom time picker popover, and verify capacity block (09:00-09:05 max 6)
        await page.get_by_role('radio', name='在指定时间段内定量发完', exact=True).check()
        await page.get_by_role('button', name='选择开始时间（HH:MM）', exact=True).click()
        await page.locator('.time-popover [data-action="pick-time"][data-time="09:00"]').click()
        assert await page.locator('#messager-start-time').input_value() == '09:00'
        await page.locator('#messager-end-time').fill('09:05')
        await page.locator('#messager-total').fill('10')
        await page.get_by_text('最多支持 6 条', exact=False).wait_for()
        assert await page.get_by_role('button', name='启动发言任务', exact=True).is_disabled()

        # Switch back to interval with total=3, save & duplicate preset
        await page.locator('#messager-total').fill('3')
        await page.get_by_role('radio', name='按安全间隔定量发送', exact=True).check()
        await page.locator('#messager-name').fill('水群日常预设')
        await page.get_by_role('button', name='保存为常用预设', exact=True).click()
        await page.locator('.messager-preset-card').filter(has_text='水群日常预设').wait_for()
        await page.get_by_role('button', name='复制', exact=True).click()
        await page.locator('.messager-preset-card').filter(has_text='水群日常预设（副本）').wait_for()

        await page.evaluate('document.querySelector("#notifications").replaceChildren()')
        await page.screenshot(path=str(OUT / 'messager-desktop.png'), full_page=True)

        # Start -> Pause -> Resume -> Stop lifecycle
        await page.get_by_role('button', name='启动发言任务', exact=True).click()
        await page.get_by_role('heading', name='确认启动群聊定量发言？', exact=True).wait_for()
        await page.get_by_role('button', name='确认启动', exact=True).click()
        await page.locator('#messager-runtime-card').wait_for(state='visible')
        await page.get_by_text('距离下次发送：约 2 分', exact=False).wait_for()

        await main_action(page, '暂停发言')
        await page.locator('#messager-runtime-card .status-badge').filter(has_text='已暂停').wait_for()
        await main_action(page, '继续发言')
        await page.locator('#messager-runtime-card .status-badge').filter(has_text='安全间隔等待中').wait_for()

        await main_action(page, '停止发言任务')
        await page.locator('#messager-runtime-card .status-badge').filter(has_text='已手动停止').wait_for()

        # Simulate halted_risk state update via status poll
        messager_data['state'].update(status='halted_risk', risk_error='检测到慢速模式限制', phase='风控/异常熔断已停止')
        status['messager'].update(run_id='run-risk', active=False, paused=False, status='halted_risk', risk_error='检测到慢速模式限制')
        await page.locator('#messager-runtime-card .status-badge').filter(has_text='触发风控/限制熔断').wait_for(timeout=6000)

        await page.evaluate('document.querySelector("#notifications").replaceChildren()')
        for width in (1024, 390, 320):
            await page.set_viewport_size({'width': width, 'height': 950})
            await page.wait_for_timeout(80)
            bounds = await page.evaluate('''()=>({width:innerWidth,scroll:document.documentElement.scrollWidth,buttons:[...document.querySelectorAll('main button,.sidebar button')].filter(el=>el.getBoundingClientRect().width && el.getBoundingClientRect().right>innerWidth+1).length})''')
            assert bounds['scroll'] <= width + 1 and bounds['buttons'] == 0, bounds
        await page.screenshot(path=str(OUT / 'messager-mobile.png'), full_page=True)

        await page.set_viewport_size({'width': 1440, 'height': 1020})
        await page.get_by_role('combobox', name='外观', exact=True).select_option('dark')
        await page.screenshot(path=str(OUT / 'messager-dark.png'), full_page=True)
        await browser.close()

    assert not errors, errors
    result = {
        'passed': True,
        'js_errors': errors,
        'writes_intercepted': len(posts),
        'checks': [
            'forum_chooser', 'target_probe', 'corpus_dedup', 'risk_block_below_60s',
            'daily_quota_block', 'window_time_picker', 'window_capacity_block',
            'preset_save_duplicate', 'start_pause_resume_stop', 'halted_risk_banner',
            'responsive_320px', 'dark_theme',
        ],
    }
    (OUT / 'results.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result))


async def main_action(page, label):
    await page.locator('main .page-heading').get_by_role('button', name=label, exact=True).click()


if __name__ == '__main__':
    asyncio.run(main())
