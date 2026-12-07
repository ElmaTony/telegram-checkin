"""Local deployment checks; never open account profiles or contact external sites unless requested."""
import os
import platform
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .paths import BASE_DIR, RESOURCE_DIR, configure_browser_path, visible_browser_available


def _resource_snapshot():
    disk_free_gb = None
    try:
        target = BASE_DIR if BASE_DIR.exists() else Path(BASE_DIR).anchor or '/'
        usage = shutil.disk_usage(target)
        disk_free_gb = round(usage.free / (1024 ** 3), 2)
    except OSError:
        pass

    mem_total_mb = None
    mem_avail_mb = None
    if sys.platform == 'linux':
        try:
            info = {}
            for line in Path('/proc/meminfo').read_text(encoding='utf-8').splitlines():
                if ':' in line:
                    k, v = line.split(':', 1)
                    parts = v.strip().split()
                    if parts and parts[0].isdigit():
                        info[k] = int(parts[0])
            if 'MemTotal' in info:
                mem_total_mb = info['MemTotal'] // 1024
            if 'MemAvailable' in info:
                mem_avail_mb = info['MemAvailable'] // 1024
        except OSError:
            pass

    from . import updater
    app_dir = updater.app_root_dir()
    return {
        'disk_free_gb': disk_free_gb,
        'memory_total_mb': mem_total_mb,
        'memory_available_mb': mem_avail_mb,
        'service_manager': 'systemd' if os.environ.get('INVOCATION_ID', '').strip() else 'foreground',
        'visible_browser': visible_browser_available(),
        'app_writable': updater._is_dir_writable(app_dir),
    }


def _check_telegram_http(proxy_dict=None, timeout=8):
    url = 'https://web.telegram.org/k/'
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 telegram-checkin-doctor'}, method='GET')
    if proxy_dict and proxy_dict.get('server'):
        srv = str(proxy_dict['server'])
        parsed = urllib.parse.urlsplit(srv)
        if parsed.scheme not in ('http', 'https'):
            return None, 'socks_proxy_requires_browser'
        if proxy_dict.get('username') or proxy_dict.get('password'):
            user = urllib.parse.quote(str(proxy_dict.get('username') or ''), safe='')
            pwd = urllib.parse.quote(str(proxy_dict.get('password') or ''), safe='')
            netloc = f"{user}:{pwd}@{parsed.hostname}"
            if parsed.port:
                netloc += f":{parsed.port}"
            srv = urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({'http': srv, 'https': srv}))
    else:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    t0 = time.monotonic()
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = getattr(resp, 'status', 200)
            ms = int(round((time.monotonic() - t0) * 1000))
            return True, f'连接正常（HTTP {status}，耗时 {ms} ms）'
    except urllib.error.HTTPError as err:
        ms = int(round((time.monotonic() - t0) * 1000))
        if 200 <= err.code < 500:
            return True, f'连接正常（HTTP {err.code}，耗时 {ms} ms）'
        return False, f'连接返回 HTTP {err.code}'
    except Exception as err:
        return False, f'无法连接 web.telegram.org（{err}）'


async def diagnose(browser=False, network=False, cfg=None):
    configure_browser_path()
    checks = []

    def add(name, ok, detail):
        checks.append({'name': name, 'ok': bool(ok), 'detail': detail})

    web_ok = (RESOURCE_DIR / 'gui.html').is_file() and (RESOURCE_DIR / 'static/app.js').is_file()
    add('web_resources', web_ok, '网页资源完整' if web_ok else '网页资源缺失')
    try:
        BASE_DIR.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=BASE_DIR) as stream:
            stream.write(b'local write check')
        add('data_writable', True, str(BASE_DIR))
    except OSError:
        add('data_writable', False, '数据目录不可写，请设置 CHECKIN_HOME')
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo('Asia/Hong_Kong')
        add('timezone', True, 'Asia/Hong_Kong')
    except Exception:
        add('timezone', False, '时区数据不可用')

    proxy_dict = None
    if network:
        try:
            from web_engine import resolve_proxy
            proxy_dict = resolve_proxy(cfg if isinstance(cfg, dict) else {})
        except Exception:
            proxy_dict = None

    net_checked = False
    net_done = False
    try:
        from playwright.async_api import async_playwright
        async with async_playwright() as p:
            installed = Path(p.chromium.executable_path).is_file()
            add('chromium_installed', installed, 'Chromium 已安装' if installed else '先运行 --install-browser，Linux 还需安装浏览器系统依赖')
            if browser and installed:
                launch_args = ['--disable-dev-shm-usage', '--no-first-run', '--no-default-browser-check', '--disable-gpu'] if sys.platform == 'linux' else []
                instance = await p.chromium.launch(headless=True, args=launch_args)
                try:
                    page = await instance.new_page()
                    await page.set_content('<title>local-check</title><p>ready</p>')
                    add('browser_launch', await page.title() == 'local-check', '无界面浏览器可运行')
                    if network and proxy_dict and urllib.parse.urlsplit(str(proxy_dict.get('server') or '')).scheme not in ('', 'http', 'https'):
                        t0 = time.monotonic()
                        ctx = await instance.new_context(proxy=proxy_dict)
                        try:
                            npage = await ctx.new_page()
                            resp = await npage.goto('https://web.telegram.org/k/', wait_until='domcontentloaded', timeout=10000)
                            ms = int(round((time.monotonic() - t0) * 1000))
                            code = resp.status if resp else 200
                            add('telegram_network', True, f'经代理连通（HTTP {code}，耗时 {ms} ms）')
                        except Exception as err:
                            add('telegram_network', False, f'经代理连接 web.telegram.org 失败：{err}')
                        finally:
                            await ctx.close()
                        net_done = True
                        net_checked = True
                finally:
                    await instance.close()
    except Exception:
        add('browser_launch' if browser else 'playwright_driver', False, '浏览器或驱动不可运行，请检查安装和 Linux 系统依赖')

    if network and not net_done:
        ok_net, detail_net = _check_telegram_http(proxy_dict)
        if ok_net is None:
            add('telegram_network', False, '使用 SOCKS 代理时请配合 --browser 进行网络检测')
        else:
            proxy_note = f"（代理 {proxy_dict['server']}）" if (proxy_dict and proxy_dict.get('server')) else '（直连）'
            add('telegram_network', ok_net, f'{detail_net} {proxy_note}')
        net_checked = True

    try:
        version = (RESOURCE_DIR / 'VERSION').read_text(encoding='utf-8').strip()
    except OSError:
        version = 'unknown'
    return {
        'ok': all(row['ok'] for row in checks),
        'version': version,
        'system': platform.system(),
        'architecture': platform.machine(),
        'data_home': str(BASE_DIR),
        'network_checked': net_checked,
        'resources': _resource_snapshot(),
        'checks': checks,
    }
