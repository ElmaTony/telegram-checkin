"""Cloud preview, remote QR/2FA login, token lock, and bundle import UI checks."""
import asyncio
import base64
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlparse
from zipfile import ZipFile
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
TINY_PNG = base64.b64encode(
    b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01'
    b'\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc`\x00\x00\x00\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82'
).decode('ascii')


async def main():
    cfg = {
        'accounts': [
            {
                'name': '示例账号',
                'groups': [
                    {'chat': '-101', 'title': '社区甲', 'message': '签到'},
                    {'chat': '-102', 'title': '社区乙', 'message': '签到'},
                ],
            }
        ]
    }
    groups = [{'chat': g['chat'], 'name': g['title'], 'method': 'text', 'done': False, 'confirm': None} for g in cfg['accounts'][0]['groups']]
    status = {
        'today': '2026-11-08',
        'busy': False,
        'version': '1.6.2',
        'accounts': [{'name': '示例账号', 'status': '待扫码', 'total': 2, 'done': 0, 'groups': groups}],
        'browser': {'visible_available': False},
        'server_time': 1000,
        'progress': {},
        'job': None,
        'automation': {'settings': {'enabled': False, 'time': '09:00', 'timezone': 'Asia/Hong_Kong'}},
    }
    automation_data = {
        'ok': True,
        'settings': {'enabled': False, 'time': '09:00', 'timezone': 'Asia/Hong_Kong', 'headless': True, 'catch_up': True, 'accounts': []},
        'notifications': {'enabled': False, 'only_on_issues': False, 'messager_alerts': True},
        'key': {'configured': False},
        'notification': {},
        'revision': 'rev1',
        'active': True,
        'schedule_extra': {'auto_recheck': True, 'auto_recheck_delay_seconds': 45, 'auto_resume_messager': False},
        'auto_update': {'enabled': False, 'check_interval_hours': 24, 'apply_automatically': False},
        'update_status': {'current_version': '1.6.2', 'latest_version': '1.6.2', 'update_available': False, 'mode': 'portable', 'target': 'linux-x64', 'app_writable': True},
        'messager_max_concurrency': 3,
    }
    qr_state = {'status': 'idle', 'polls': 0}
    posts = []
    errors = []
    auth_state = {'required_token': '', 'delay_next_unauth': False}

    async def intercept(route):
        request = route.request
        path = urlparse(request.url).path
        if auth_state['required_token'] and request.headers.get('x-token', '') != auth_state['required_token']:
            if auth_state.get('delay_next_unauth') and not request.headers.get('x-token', '') and path == '/api/status':
                auth_state['delay_next_unauth'] = False
                await asyncio.sleep(0.25)
            return await route.fulfill(status=401, json={'ok': False, 'error': '需要访问令牌'})

        if request.method == 'POST':
            if path == '/api/cloud/import':
                posts.append({'path': path, 'data': 'multipart'})
                return await route.fulfill(json={
                    'ok': True,
                    'restored_files': 3,
                    'sessions_staged': 1,
                    'sessions_with_auth': 1,
                    'adaptations': ['已清除桌面端本地回环代理'],
                })
            if path == '/api/cloud/diagnose':
                posts.append({'path': path, 'data': {}})
                return await route.fulfill(json={
                    'ok': True,
                    'network_checked': True,
                    'checks': [
                        {'name': 'web_resources', 'ok': True, 'detail': '网页资源完整'},
                        {'name': 'browser_launch', 'ok': True, 'detail': '无界面浏览器可运行'},
                        {'name': 'telegram_network', 'ok': True, 'detail': '连接正常（HTTP 200，耗时 95 ms）'},
                    ],
                    'resources': {'disk_free_gb': 18.5, 'memory_available_mb': 1420, 'memory_total_mb': 2048, 'service_manager': 'systemd', 'app_writable': True},
                    'cloud_readiness': {'accounts_total': 1, 'accounts_logged_in': 1, 'staged_sessions': 1, 'max_concurrency': 2, 'browser_kernel_mode': 'headless_shell', 'advisories': ['建议开启每日自动补查']},
                })
            if path == '/api/network/check':
                net_req = request.post_data_json or {}
                posts.append({'path': path, 'data': net_req})
                wp = str(net_req.get('web_proxy') or '')
                tls_warn = '代理通道可达，本机 Python 证书校验存在差异，已由 Chromium 独立校验' if wp == 'http://127.0.0.1:7898' else ''
                return await route.fulfill(json={
                    'ok': True,
                    'tls_warning': tls_warn,
                    'error': '',
                    'telegram': {'ok': True, 'via': f"代理 {wp or '127.0.0.1:7897'}", 'latency_ms': 42, 'tls_warning': tls_warn},
                    'github': {'ok': True, 'via': '直连', 'latency_ms': 88},
                })
            if path == '/api/config':
                body_cfg = (request.post_data_json or {}).get('cfg') or {}
                posts.append({'path': path, 'data': body_cfg})
                cfg.clear()
                cfg.update(body_cfg)
                return await route.fulfill(json={'ok': True, 'revision': 'rev2'})
            data = request.post_data_json
            posts.append({'path': path, 'data': data})
            if path == '/api/checkin_now':
                status.update(busy=True, job={'id': 'fixture', 'status': 'running', 'mode': 'checkin', 'show_browser': False}, progress={'示例账号': {'chat': '-102', 'name': '社区乙', 'stage': '等待反馈', 'sent_at': 997}})
                return await route.fulfill(status=202, json={'ok': True, 'job_id': 'fixture'})
            if path == '/api/cancel':
                status.update(busy=False, job=None, progress={})
                qr_state['status'] = 'cancelled'
                return await route.fulfill(json={'ok': True})
            if path == '/api/web_login':
                qr_state.update(status='waiting_qr', polls=0)
                return await route.fulfill(status=202, json={'ok': True, 'job_id': 'qr-1', 'login_mode': 'qr'})
            if path == '/api/web_login/password':
                if data.get('password') != 'right-2fa':
                    return await route.fulfill(json={'ok': True, 'active': True, 'account': '示例账号', 'status': 'awaiting_password', 'phase': '密码错误', 'qr_image': '', 'qr_seq': 1, 'password_hint': '云端提示', 'password_submitting': False, 'password_error': '两步验证密码不正确，请核对后重试', 'error': '', 'remaining_seconds': 240})
                qr_state['status'] = 'completed'
                status['accounts'][0]['status'] = '上次已登录'
                return await route.fulfill(json={'ok': True, 'active': False, 'account': '示例账号', 'status': 'completed', 'phase': '登录成功', 'qr_image': '', 'qr_seq': 1, 'password_hint': '', 'password_submitting': False, 'password_error': '', 'error': '', 'remaining_seconds': 0})
            if path == '/api/update/check':
                posts.append({'path': path, 'data': data})
                return await route.fulfill(json={
                    'ok': True,
                    'update_available': True,
                    'current_version': '1.6.2',
                    'latest_version': '9.9.9',
                    'asset_name': 'telegram-checkin-v9.9.9-linux-x64.tar.gz',
                    'asset_url': 'https://example.invalid/pkg.tar.gz',
                    'sha256_url': 'https://example.invalid/pkg.tar.gz.sha256',
                    'release_url': 'javascript:alert(1)',
                    'notes': '测试更新摘要',
                    'app_writable': True,
                    'progress': {},
                })
            if path == '/api/update/cancel':
                posts.append({'path': path, 'data': data})
                status['update_status'] = {
                    'current_version': '1.6.2', 'latest_version': '9.9.9', 'update_available': True,
                    'restart_required': True, 'applied_version': '9.9.9', 'last_error': '上一次网络中断提示',
                    'progress': {'in_progress': False, 'phase': 'cancelled'},
                }
                return await route.fulfill(json={'ok': True, 'cancelled': True, 'progress': {'in_progress': False, 'phase': 'cancelled'}})
            return await route.fulfill(json={'ok': True})

        if path == '/api/web_login/state':
            qr_state['polls'] += 1
            if qr_state['polls'] >= 2 and qr_state['status'] == 'waiting_qr':
                qr_state['status'] = 'awaiting_password'
            if qr_state['status'] == 'waiting_qr':
                return await route.fulfill(json={'ok': True, 'active': True, 'account': '示例账号', 'status': 'waiting_qr', 'phase': '请扫码', 'qr_image': f'data:image/png;base64,{TINY_PNG}', 'qr_seq': 1, 'password_hint': '', 'password_submitting': False, 'password_error': '', 'error': '', 'remaining_seconds': 290})
            if qr_state['status'] == 'awaiting_password':
                return await route.fulfill(json={'ok': True, 'active': True, 'account': '示例账号', 'status': 'awaiting_password', 'phase': '请输入两步验证密码', 'qr_image': '', 'qr_seq': 1, 'password_hint': '云端提示', 'password_submitting': False, 'password_error': '', 'error': '', 'remaining_seconds': 250})
            return await route.fulfill(json={'ok': True, 'active': False, 'status': qr_state['status'], 'account': '示例账号', 'phase': '已完成'})
        if path == '/api/config':
            return await route.fulfill(json={**cfg, '_revision': 'fixture'})
        if path == '/api/automation':
            payload_au = dict(automation_data)
            if 'update_status' in status:
                payload_au['update_status'] = status['update_status']
            return await route.fulfill(json=payload_au)
        if path == '/api/status':
            return await route.fulfill(json=status)
        return await route.fulfill(json={'ok': True})

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(**({} if Path(pw.chromium.executable_path).is_file() else ({'channel': 'msedge'} if sys.platform == 'win32' else {})), headless=True)
        page = await browser.new_page(viewport={'width': 1440, 'height': 1000})
        page.on('pageerror', lambda error: errors.append(str(error)))
        await page.route('**/api/**', intercept)
        base_url = os.environ.get('CHECKIN_TEST_URL', 'http://127.0.0.1:8577')
        await page.goto(base_url)

        # 1) Headless preview & follow running chat
        await page.get_by_role('button', name='签到全部待办', exact=True).click()
        control = page.get_by_role('checkbox', name='显示签到过程', exact=False)
        assert not await control.is_checked() and await control.is_disabled()
        assert await page.get_by_text('当前服务器没有可视桌面，本轮使用后台浏览器。', exact=True).is_visible()
        await page.get_by_role('button', name='确认发送', exact=True).click()
        await page.locator('.is-running .row-stage').filter(has_text='发送后 3 秒').wait_for()
        assert posts[0]['data'] == {'show_browser': False}
        await page.get_by_role('textbox', name='搜索会话或账号').fill('社区甲')
        await page.get_by_role('button', name='查看当前会话', exact=True).click()
        await page.locator('.inspector').get_by_role('heading', name='社区乙', exact=True).wait_for()
        assert await page.get_by_role('textbox', name='搜索会话或账号').input_value() == ''
        assert await page.locator('.task-table tbody tr').count() == 2
        output = ROOT / 'audit/ui-check'
        output.mkdir(parents=True, exist_ok=True)
        await page.screenshot(path=str(output / 'running-navigation.png'), full_page=True)
        await page.set_viewport_size({'width': 390, 'height': 844})
        assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
        await page.get_by_role('button', name='取消任务', exact=True).first.click()

        # 2) Remote QR + 2FA login modal in cloud mode
        await page.set_viewport_size({'width': 1440, 'height': 1000})
        await page.locator('#nav-accounts').click()
        await page.get_by_role('button', name='扫码登录', exact=True).click()
        await page.locator('.qr-img').wait_for()
        await page.locator('#qr-2fa-password').wait_for(timeout=6000)
        await page.locator('#qr-2fa-password').fill('wrong')
        await page.get_by_role('button', name='验证并登录', exact=True).click()
        await page.locator('#qr-pwd-error').filter(has_text='不正确').wait_for()
        await page.locator('#qr-2fa-password').fill('right-2fa')
        await page.get_by_role('button', name='验证并登录', exact=True).click()
        await page.get_by_text('登录成功', exact=False).first.wait_for()
        await page.locator('#modal').get_by_role('button', name='完成', exact=True).click()
        await page.locator('.account-card p').filter(has_text='上次已登录').wait_for()

        # 2b) Global settings proxy test, tls_warning banner & skip_proxy_preflight in Accounts view
        if not await page.locator('[data-global="web_proxy"]').is_visible():
            await page.locator('.global-settings summary').click()
        await page.locator('[data-global="skip_proxy_preflight"]').check()
        async with page.expect_response(lambda r: urlparse(r.url).path == '/api/config' and r.request.method == 'POST'):
            await page.get_by_role('button', name='保存所有配置', exact=True).click()
        await page.locator('.save-bar:not(.is-dirty)').wait_for()
        assert cfg.get('skip_proxy_preflight') is True
        if not await page.locator('[data-global="web_proxy"]').is_visible():
            await page.locator('.global-settings summary').click()
        await page.locator('[data-global="web_proxy"]').fill('http://127.0.0.1:7898')
        await page.get_by_role('button', name='测试代理连通性', exact=True).click()
        await page.locator('#proxy-check-result').filter(has_text='42 ms').wait_for()
        await page.locator('#proxy-check-result .proxy-tls-note').filter(has_text='Chromium 独立校验').wait_for()

        # 3) Cloud diagnose, isolated proxy check, Escape tz-search & bundle import in Automation view
        await page.locator('#nav-automation').click()
        await page.get_by_role('button', name='环境与网络自检', exact=True).click()
        await page.locator('.cloud-diagnose-box').filter(has_text='Telegram 连通性').wait_for()
        await page.locator('.cloud-diagnose-box').filter(has_text='待注入离线会话').wait_for()
        await page.get_by_role('button', name='测通 Telegram / GitHub 代理', exact=True).click()
        await page.locator('.proxy-check-box').filter(has_text='GitHub 更新通道').wait_for()
        # Changing draft web_proxy clears draft proxy result without wiping cloud proxy result
        await page.locator('#nav-accounts').click()
        if not await page.locator('[data-global="web_proxy"]').is_visible():
            await page.locator('.global-settings summary').click()
        await page.locator('[data-global="web_proxy"]').fill('http://127.0.0.1:7897')
        assert await page.locator('#proxy-check-result .proxy-check-box').count() == 0
        await page.get_by_role('button', name='放弃草稿', exact=True).first.click()
        await page.locator('#modal').get_by_role('button', name='放弃草稿并载入', exact=True).click()
        await page.locator('#modal').wait_for(state='hidden')
        await page.locator('.save-bar:not(.is-dirty)').wait_for()
        await page.locator('#nav-automation').click()
        await page.locator('.proxy-check-box').filter(has_text='GitHub 更新通道').wait_for()
        # Escape on #tz-search first clears query while keeping popover open, second Escape closes popover
        await page.locator('[data-action="toggle-tz-picker"]').click()
        await page.locator('#tz-search').fill('Tokyo')
        await page.locator('#tz-search').press('Escape')
        assert await page.locator('#tz-search').input_value() == ''
        assert await page.locator('.tz-popover').is_visible()
        await page.locator('#tz-search').press('Escape')
        assert await page.locator('.tz-popover').count() == 0
        assert await page.locator('#cloud-export-include-history').is_checked()
        bundle_bytes_path = output / 'dummy-cloud-bundle.zip'
        with ZipFile(bundle_bytes_path, 'w') as zf:
            zf.writestr('BUNDLE-MANIFEST.json', '{}')
        await page.locator('#cloud-bundle-file').set_input_files(str(bundle_bytes_path))
        await page.get_by_role('heading', name='云端迁移数据包导入成功').wait_for()
        await page.locator('#modal').get_by_role('button', name='完成', exact=True).click()
        bundle_bytes_path.unlink(missing_ok=True)

        # 3b) Update card live status: unsafe release_url blocked, download speed/ETA/proxy via & cancel button, non-masking error + restart button
        await page.get_by_role('button', name='检查新版本', exact=True).click()
        await page.locator('.release-notes-preview').wait_for()
        assert await page.locator('#update-live-box a.btn-link').count() == 0
        status['update_status'] = {
            'current_version': '1.6.2', 'latest_version': '9.9.9', 'update_available': True,
            'asset_name': 'telegram-checkin-v9.9.9-linux-x64.tar.gz',
            'asset_url': 'https://example.invalid/pkg.tar.gz',
            'sha256_url': 'https://example.invalid/pkg.tar.gz.sha256',
            'app_writable': True,
            'progress': {
                'in_progress': True, 'phase': 'downloading', 'phase_text': '正在经代理下载 v9.9.9…',
                'percent': 42, 'downloaded_bytes': 4200000, 'total_bytes': 10000000,
                'speed_bps': 1250000, 'eta_seconds': 5, 'via': '代理 SOCKS5 127.0.0.1:7890', 'cancellable': True,
            },
        }
        await page.locator('#nav-overview').click()
        await page.locator('#nav-automation').click()
        await page.locator('#update-live-box .update-progress-meta').filter(has_text='代理 SOCKS5 127.0.0.1:7890').wait_for()
        await page.locator('#update-live-box').get_by_role('button', name='取消下载', exact=True).click()
        await page.locator('#update-live-box .update-error-box').filter(has_text='上一次网络中断提示').wait_for()
        assert await page.locator('#update-live-box').get_by_role('button', name='立即重启启用 v9.9.9', exact=True).is_visible()
        status['update_status'] = {
            'current_version': '1.6.2', 'latest_version': '9.9.9', 'update_available': True,
            'restart_required': False, 'last_swap_result': 'failed', 'last_error': '文件被占用无法替换',
            'asset_name': 'telegram-checkin-v9.9.9-windows-x64.zip',
            'asset_url': 'https://example.invalid/pkg.zip',
            'sha256_url': 'https://example.invalid/pkg.zip.sha256',
            'app_writable': True, 'progress': {},
        }
        await page.locator('#nav-overview').click()
        await page.locator('#nav-automation').click()
        await page.locator('#update-live-box .update-error-box').filter(has_text='已回滚保留原版本').wait_for()
        assert await page.locator('#update-live-box').get_by_role('button', name='重新安装并重启（v9.9.9）', exact=True).is_visible()
        del status['update_status']

        # 4) Token authentication remember + topbar lock button
        auth_state['required_token'] = 'secret-token-123'
        await page.goto(f'{base_url}#token=secret-token-123')
        await page.locator('#logout-token-btn').wait_for()
        assert 'token=' not in page.url
        await page.locator('#logout-token-btn').click()
        await page.locator('#token-dialog').wait_for()
        await page.locator('#token-input').fill('wrong-tok')
        await page.locator('#token-form button[type="submit"]').click()
        await page.locator('#token-error').filter(has_text='不正确').wait_for()
        await page.locator('#token-input').fill('secret-token-123')
        await page.locator('#token-form button[type="submit"]').click()
        await page.locator('#logout-token-btn').wait_for()

        # Stale in-flight 401 carrying an empty token must not wipe a newly submitted valid token.
        await page.locator('#logout-token-btn').click()
        await page.locator('#token-dialog').wait_for()
        auth_state['delay_next_unauth'] = True
        await page.evaluate("() => import('/static/core.js').then(m => { void m.api('/api/status').catch(() => {}); return new Promise(r => setTimeout(r, 25)); })")
        await page.locator('#token-input').fill('secret-token-123')
        await page.locator('#token-form button[type="submit"]').click()
        await page.locator('#logout-token-btn').wait_for()
        await asyncio.sleep(0.35)
        assert await page.locator('#logout-token-btn').is_visible()
        assert not await page.locator('#token-dialog').is_visible()

        assert not errors, errors
        await browser.close()
    print(json.dumps({
        'passed': True,
        'checks': ['headless_preview', 'remote_qr_2fa', 'cloud_diagnose_and_import', 'token_lock_and_hash', 'mobile_width'],
        'api_writes_intercepted': len(posts),
        'telegram_calls': 0,
        'js_errors': errors,
    }))


if __name__ == '__main__':
    asyncio.run(main())
