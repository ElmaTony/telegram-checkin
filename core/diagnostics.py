"""Local deployment checks; never open account profiles or contact external sites unless requested."""
import asyncio
import ctypes
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .paths import BASE_DIR, RESOURCE_DIR, configure_browser_path, resolve_image_path, visible_browser_available
from .proxy import build_opener_for_proxy, format_proxy_url, resolve_proxy


def _memory_snapshot_mb():
    if sys.platform == 'linux':
        try:
            info = {}
            for line in Path('/proc/meminfo').read_text(encoding='utf-8').splitlines():
                if ':' in line:
                    k, v = line.split(':', 1)
                    parts = v.strip().split()
                    if parts and parts[0].isdigit():
                        info[k] = int(parts[0])
            total = info['MemTotal'] // 1024 if 'MemTotal' in info else None
            avail = info['MemAvailable'] // 1024 if 'MemAvailable' in info else None
            return total, avail
        except OSError:
            return None, None
    if sys.platform == 'win32':
        try:
            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ('dwLength', ctypes.c_ulong),
                    ('dwMemoryLoad', ctypes.c_ulong),
                    ('ullTotalPhys', ctypes.c_ulonglong),
                    ('ullAvailPhys', ctypes.c_ulonglong),
                    ('ullTotalPageFile', ctypes.c_ulonglong),
                    ('ullAvailPageFile', ctypes.c_ulonglong),
                    ('ullTotalVirtual', ctypes.c_ulonglong),
                    ('ullAvailVirtual', ctypes.c_ulonglong),
                    ('ullAvailExtendedVirtual', ctypes.c_ulonglong),
                ]
            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return int(stat.ullTotalPhys // (1024 * 1024)), int(stat.ullAvailPhys // (1024 * 1024))
        except Exception:
            return None, None
    if sys.platform == 'darwin':
        try:
            out = subprocess.check_output(['sysctl', '-n', 'hw.memsize'], text=True, timeout=2).strip()
            if out.isdigit():
                return int(out) // (1024 * 1024), None
        except Exception:
            return None, None
    return None, None


def _swap_snapshot_mb():
    if sys.platform == 'linux':
        try:
            info = {}
            for line in Path('/proc/meminfo').read_text(encoding='utf-8').splitlines():
                if ':' in line:
                    k, v = line.split(':', 1)
                    parts = v.strip().split()
                    if parts and parts[0].isdigit():
                        info[k] = int(parts[0])
            total = info['SwapTotal'] // 1024 if 'SwapTotal' in info else None
            free = info['SwapFree'] // 1024 if 'SwapFree' in info else None
            return total, free
        except OSError:
            return None, None
    return None, None


def _resource_snapshot():
    disk_free_gb = None
    try:
        target = BASE_DIR if BASE_DIR.exists() else Path(BASE_DIR).anchor or '/'
        usage = shutil.disk_usage(target)
        disk_free_gb = round(usage.free / (1024 ** 3), 2)
    except OSError:
        pass

    mem_total_mb, mem_avail_mb = _memory_snapshot_mb()
    swap_total_mb, swap_free_mb = _swap_snapshot_mb()

    from . import updater
    app_dir = updater.app_root_dir()
    return {
        'disk_free_gb': disk_free_gb,
        'memory_total_mb': mem_total_mb,
        'memory_available_mb': mem_avail_mb,
        'swap_total_mb': swap_total_mb,
        'swap_free_mb': swap_free_mb,
        'service_manager': 'systemd' if updater.is_systemd_managed() else 'foreground',
        'visible_browser': visible_browser_available(),
        'app_writable': updater._is_dir_writable(app_dir),
    }


def _cloud_readiness_snapshot(cfg, resources):
    from .config import safe_name
    from .migration import _is_loopback_proxy, _port_listening, detect_installed_browsers, is_low_resource_mode

    cfg_dict = cfg if isinstance(cfg, dict) else {}
    accounts = [a for a in (cfg_dict.get('accounts') or []) if isinstance(a, dict) and isinstance(a.get('name'), str)]
    profiles_dir = BASE_DIR / 'data' / 'web_profiles'
    logged_in = 0
    staged = 0
    for acc in accounts:
        try:
            sname = safe_name(acc['name'])
        except ValueError:
            continue
        if (profiles_dir / f'{sname}.loggedin').is_file():
            logged_in += 1
        if (profiles_dir / f'{sname}.session.json').is_file():
            staged += 1

    raw_conc = cfg_dict.get('messager_max_concurrency')
    max_conc = int(raw_conc) if isinstance(raw_conc, int) and not isinstance(raw_conc, bool) else 3
    browsers = detect_installed_browsers(BASE_DIR)
    if browsers['full_chromium'] and browsers['headless_shell']:
        kernel_mode = 'dual'
    elif browsers['headless_shell']:
        kernel_mode = 'headless_shell'
    elif browsers['full_chromium']:
        kernel_mode = 'single_full'
    elif browsers['system_edge'] or browsers['system_chrome']:
        kernel_mode = 'system_browser'
    else:
        kernel_mode = 'missing'

    advisories = []
    proxy_raw = str(cfg_dict.get('web_proxy') or '').strip()
    is_loop, host, port = _is_loopback_proxy(proxy_raw)
    if is_loop and not _port_listening(host, port):
        advisories.append(f'当前配置了本地回环代理 ({proxy_raw}) 但端口 {port} 未监听，可执行 --adapt-cloud 或在全局设置中改为 direct')
    mem_total = resources.get('memory_total_mb')
    swap_total = resources.get('swap_total_mb')
    if isinstance(mem_total, int) and mem_total <= 2600 and max_conc > 2:
        advisories.append(f'当前主机总内存约 {mem_total} MB，建议将最大并发浏览器上限调低至 1–2 以防内存不足')
    if isinstance(mem_total, int) and 0 < mem_total <= 2200 and isinstance(swap_total, int) and swap_total < 256:
        advisories.append(f'当前主机内存约 {mem_total} MB 且未开启足够 Swap（当前 {swap_total} MB），建议启用 1024–2048 MB Swap 防并发 OOM')
    if kernel_mode == 'headless_shell' and not bool(cfg_dict.get('web_headless', False)):
        advisories.append('当前仅安装了无头内核 (headless_shell)，但 web_headless 为 false；建议开启无头模式或执行 --install-browser --no-shell')
    gui_host = str(cfg_dict.get('gui_host') or os.environ.get('CHECKIN_GUI_HOST') or '127.0.0.1').strip()
    gui_token = str(cfg_dict.get('gui_token') or os.environ.get('CHECKIN_GUI_TOKEN') or '').strip()
    if gui_host not in ('127.0.0.1', 'localhost', '::1') and not gui_token:
        advisories.append(f'检测到控制台监听非回环地址 ({gui_host}) 且未配置 gui_token / CHECKIN_GUI_TOKEN，远程启动前请先设置访问令牌')
    missing_imgs = []
    for acc in accounts:
        for grp in (acc.get('groups') or []):
            if not isinstance(grp, dict):
                continue
            targets = grp.get('actions') if isinstance(grp.get('actions'), list) and grp.get('actions') else [grp]
            for act in targets:
                if not isinstance(act, dict) or act.get('image') is None:
                    continue
                imgs = act['image'] if isinstance(act['image'], list) else [act['image']]
                for item in imgs:
                    txt = str(item or '').strip()
                    if not txt:
                        continue
                    try:
                        if not resolve_image_path(txt, base_dir=BASE_DIR).is_file():
                            missing_imgs.append(txt)
                    except OSError:
                        missing_imgs.append(txt)
    if missing_imgs:
        preview = '、'.join(dict.fromkeys(missing_imgs[:3]))
        more = f' 等 {len(set(missing_imgs))} 张' if len(set(missing_imgs)) > 3 else ''
        advisories.append(f'配置中引用的签到图片文件缺失：{preview}{more}')
    disk_free = resources.get('disk_free_gb')
    if isinstance(disk_free, (int, float)) and disk_free < 1.0:
        advisories.append(f'数据分区剩余磁盘空间仅 {disk_free} GB，建议清理日志或扩容以免升级/浏览器写入失败')

    return {
        'accounts_total': len(accounts),
        'accounts_logged_in': logged_in,
        'staged_sessions': staged,
        'max_concurrency': max_conc,
        'low_resource_mode': is_low_resource_mode(cfg_dict, headless=bool(cfg_dict.get('web_headless', False)), memory_total_mb=mem_total),
        'browser_kernel_mode': kernel_mode,
        'advisories': advisories,
    }


def _check_telegram_http(proxy_dict=None, timeout=8):
    url = 'https://web.telegram.org/k/'
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 telegram-checkin-doctor'}, method='GET')
    proxy_url = format_proxy_url(proxy_dict) if (proxy_dict and proxy_dict.get('server')) else None
    if proxy_url:
        scheme = urllib.parse.urlsplit(proxy_url).scheme.lower()
        if scheme not in ('http', 'https', 'socks5', 'socks5h', 'socks'):
            return None, 'socks_proxy_requires_browser'
        opener = build_opener_for_proxy(proxy_url)
    else:
        opener = build_opener_for_proxy(None)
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
    tz_name = 'Asia/Hong_Kong'
    if isinstance(cfg, dict) and isinstance(cfg.get('schedule'), dict) and isinstance(cfg['schedule'].get('timezone'), str) and cfg['schedule']['timezone'].strip():
        tz_name = cfg['schedule']['timezone'].strip()
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(tz_name)
        add('timezone', True, tz_name)
    except Exception:
        add('timezone', False, f'时区数据不可用：{tz_name}')

    proxy_dict = None
    if network:
        try:
            proxy_dict = resolve_proxy(cfg if isinstance(cfg, dict) else {})
        except Exception:
            proxy_dict = None

    channel = str((cfg or {}).get('web_browser_channel') or '').strip().lower() if isinstance(cfg, dict) else ''
    net_checked = False
    net_done = False
    try:
        from playwright.async_api import async_playwright
        from .migration import detect_installed_browsers, resolve_chromium_launch_options

        b_info = detect_installed_browsers(BASE_DIR)
        async with async_playwright() as p:
            default_ok = Path(p.chromium.executable_path).is_file()
            channel_ok = (channel == 'msedge' and bool(b_info.get('system_edge'))) or (channel == 'chrome' and bool(b_info.get('system_chrome')))
            installed = bool(default_ok or b_info['full_chromium'] or b_info['headless_shell'] or channel_ok)
            if channel_ok:
                detail_msg = f'将复用系统浏览器通道：{channel}'
            elif b_info['headless_shell'] and not b_info['full_chromium'] and not default_ok:
                detail_msg = 'Chromium 无头内核已安装（Headless Shell 轻量模式）'
            elif b_info['full_chromium'] and not b_info['headless_shell']:
                detail_msg = 'Chromium 已安装（单内核精简模式）'
            elif installed:
                detail_msg = 'Chromium 已安装'
            else:
                detail_msg = '先运行 --install-browser，Linux 还需安装浏览器系统依赖'
            add('chromium_installed', installed, detail_msg)
            if browser and installed:
                from .migration import build_chromium_launch_args
                launch_args = build_chromium_launch_args(cfg, headless=True, low_resource=True)
                launch_opts = resolve_chromium_launch_options(p, headless=True, channel=channel or None, base_dir=BASE_DIR)
                instance = await p.chromium.launch(headless=True, args=launch_args, **launch_opts)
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
    except Exception as err:
        raw_err = ' '.join(str(err).strip().splitlines()[-2:])
        raw_err = re.sub(r'(https?|socks\d*h?)://[^@\s]+@', r'\1://***@', raw_err)
        short_err = (raw_err[:177] + '…') if len(raw_err) > 180 else raw_err
        base_tip = '浏览器或驱动不可运行，请检查安装和 Linux 系统依赖'
        add('browser_launch' if browser else 'playwright_driver', False, f'{base_tip}（{short_err}）' if short_err else base_tip)

    if network and not net_done:
        ok_net, detail_net = await asyncio.to_thread(_check_telegram_http, proxy_dict)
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
    resources = _resource_snapshot()
    return {
        'ok': all(row['ok'] for row in checks),
        'version': version,
        'system': platform.system(),
        'architecture': platform.machine(),
        'data_home': str(BASE_DIR),
        'network_checked': net_checked,
        'resources': resources,
        'cloud_readiness': _cloud_readiness_snapshot(cfg, resources),
        'checks': checks,
    }
