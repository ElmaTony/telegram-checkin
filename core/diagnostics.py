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
from pathlib import Path

from .paths import BASE_DIR, RESOURCE_DIR, configure_browser_path, resolve_image_path, visible_browser_available
from .proxy import verify_telegram_connectivity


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

    from core.migration import resolve_max_concurrency
    from core.proxy import _redact_proxy_url
    max_conc = resolve_max_concurrency(cfg_dict)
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
        safe_proxy = _redact_proxy_url(proxy_raw)
        advisories.append(f'当前配置了本地回环代理 ({safe_proxy}) 但端口 {port} 未监听，可执行 --adapt-cloud 或在全局设置中清空代理以恢复自动探测')
    au_cfg = cfg_dict.get('auto_update')
    if isinstance(au_cfg, dict):
        au_proxy_raw = str(au_cfg.get('proxy') or '').strip()
        au_loop, au_host, au_port = _is_loopback_proxy(au_proxy_raw)
        if au_loop and not _port_listening(au_host, au_port):
            safe_au_proxy = _redact_proxy_url(au_proxy_raw)
            advisories.append(f'自动更新配置了本地回环代理 ({safe_au_proxy}) 但端口 {au_port} 未监听，可执行 --adapt-cloud 清理')
    mem_total = resources.get('memory_total_mb')
    swap_total = resources.get('swap_total_mb')
    if isinstance(mem_total, int) and mem_total <= 2600 and max_conc > 2:
        advisories.append(f'当前主机总内存约 {mem_total} MB，建议将最大并发浏览器上限调低至 1–2 以防内存不足')
    if isinstance(mem_total, int) and 0 < mem_total <= 2200 and isinstance(swap_total, int) and swap_total < 256:
        advisories.append(f'当前主机内存约 {mem_total} MB 且未开启足够 Swap（当前 {swap_total} MB），建议启用 1024–2048 MB Swap 防并发 OOM')
    if kernel_mode == 'headless_shell' and not bool(cfg_dict.get('web_headless', False)):
        advisories.append('当前仅安装了无头内核 (headless_shell)，但 web_headless 为 false；建议开启无头模式或执行 --install-browser --no-shell')
    gui_host = str(os.environ.get('CHECKIN_GUI_HOST') or cfg_dict.get('gui_host') or '127.0.0.1').strip()
    gui_host_norm = gui_host.lower().strip('[]')
    gui_token = str(os.environ.get('CHECKIN_GUI_TOKEN') or cfg_dict.get('gui_token') or '').strip()
    if gui_host_norm not in ('127.0.0.1', 'localhost', '::1', '') and not gui_token:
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


async def diagnose(browser=False, network=False, cfg=None):
    configure_browser_path()
    checks = []

    def add(name, ok, detail):
        checks.append({'name': name, 'ok': bool(ok), 'detail': detail})

    req_res = (
        (RESOURCE_DIR / 'gui.html').is_file()
        and (RESOURCE_DIR / 'mobile.html').is_file()
        and (RESOURCE_DIR / 'static/app.js').is_file()
        and (RESOURCE_DIR / 'static/mobile.js').is_file()
    )
    rev_ok = (RESOURCE_DIR / 'auth/revocation.json').is_file()
    web_ok = req_res and rev_ok
    add('web_resources', web_ok, '网页与授权基线资源完整' if web_ok else ('随包基线吊销清单 auth/revocation.json 缺失' if req_res else '网页资源缺失'))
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

    channel = str((cfg or {}).get('web_browser_channel') or '').strip().lower() if isinstance(cfg, dict) else ''
    net_checked = False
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
                finally:
                    await instance.close()
    except Exception as err:
        raw_err = ' '.join(str(err).strip().splitlines()[-2:])
        raw_err = re.sub(r'(https?|socks\d*h?)://[^@\s]+@', r'\1://***@', raw_err)
        short_err = (raw_err[:177] + '…') if len(raw_err) > 180 else raw_err
        base_tip = '浏览器或驱动不可运行，请检查安装和 Linux 系统依赖'
        add('browser_launch' if browser else 'playwright_driver', False, f'{base_tip}（{short_err}）' if short_err else base_tip)

    if network:
        net_res = await asyncio.to_thread(
            verify_telegram_connectivity,
            cfg if isinstance(cfg, dict) else {},
        )
        if net_res.get('ok'):
            via_txt = str(net_res.get('via') or '').strip()
            ms_txt = f"，耗时 {net_res['latency_ms']} ms" if net_res.get('latency_ms') is not None else ''
            tls_warn = str(net_res.get('tls_warning') or '').strip()
            warn_txt = f"（{tls_warn}）" if tls_warn else ''
            add('telegram_network', True, f'{via_txt or "连接正常"}{ms_txt}{warn_txt}')
        else:
            add('telegram_network', False, str(net_res.get('error') or '无法连接 web.telegram.org'))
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
