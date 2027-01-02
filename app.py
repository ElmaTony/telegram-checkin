"""The same entry point is used by source installations and standalone packages."""
import argparse
import asyncio
import json
import os
import sys
from pathlib import Path


def _collect_cli_locks(locks_dir, op_label, *, update_mode=False):
    """枚举系统锁、发言运行锁及全部真实账号锁（兼容 <safe_name>.lock 与旧命名）。"""
    fixed_locks = [
        ('gui.lock', '控制台服务正在运行；请在工作台内点击更新，或先退出控制台后再执行 --update' if update_mode else f'控制台服务正在运行，请先停止服务后再执行 {op_label}'),
        ('round.lock', '当前有签到或体检任务正在运行，请等待结束后再执行 --update' if update_mode else f'当前有签到或体检任务正在运行，请等待结束后再执行 {op_label}'),
        ('scheduler.lock', '定时签到守护进程正在运行，请先停止后再执行 --update' if update_mode else f'定时签到守护进程正在运行，请先停止后再执行 {op_label}'),
        ('messager-scheduler.lock', '群聊自动发言定时守护正在运行，请先停止后再执行 --update' if update_mode else f'群聊自动发言定时守护正在运行，请先停止后再执行 {op_label}'),
    ]
    skip_names = {name for name, _ in fixed_locks} | {'updater.lock', 'config.lock', 'messager-state.lock', 'messager-auth.lock', 'messager-corpus.lock'}
    run_locks = []
    acc_locks = []
    if locks_dir.is_dir():
        for p in sorted(locks_dir.glob('*.lock')):
            pname = p.name
            if pname in skip_names:
                continue
            if pname.startswith('messager-run-'):
                run_locks.append((pname, f'当前有群聊发言任务正在运行，请先停止后再执行 {op_label}'))
            else:
                acc_locks.append((pname, f'当前有账号浏览器会话正在运行，请先停止后再执行 {op_label}'))
    return fixed_locks, run_locks, acc_locks


def main():
    parser = argparse.ArgumentParser(description='Telegram 签到工作台')
    parser.add_argument('--home', help='配置、登录会话和状态的数据目录')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--gui', action='store_true', help='启动网页工作台（默认）')
    mode.add_argument('--login', metavar='ACCOUNT', help='为已保存账号打开扫码浏览器')
    mode.add_argument('--run', action='store_true', help='执行一轮签到')
    mode.add_argument('--recheck', action='store_true', help='只读补查今日未确认的会话（不重发）')
    mode.add_argument('--probe', action='store_true', help='只读体检账号登录与目标会话（不发送）')
    mode.add_argument('--schedule', action='store_true', help='常驻每日调度服务')
    mode.add_argument('--install-browser', action='store_true', help='下载 Chromium 浏览器')
    mode.add_argument('--install-browser-deps', action='store_true', help='安装 Linux 浏览器系统依赖（需要管理员权限）')
    mode.add_argument('--doctor', action='store_true', help='检查本机运行环境，不连接 Telegram')
    mode.add_argument('--status', action='store_true', help='快速查看本地配置、今日签到、定时计划与发言任务状态（不启动浏览器）')
    mode.add_argument('--selftest', action='store_true', help='执行纯逻辑自检')
    mode.add_argument('--notify-test', action='store_true', help='测试 Server酱微信推送')
    mode.add_argument('--check-update', action='store_true', help='检查是否有可用新版本')
    mode.add_argument('--update', action='store_true', help='校验并更新程序文件（保留配置与账号数据）')
    mode.add_argument('--export-data', metavar='PATH', help='离线导出可跨平台迁移的配置、会话与可选群聊发言数据')
    mode.add_argument('--import-data', metavar='PATH', help='验证并导入跨平台云端迁移数据包')
    mode.add_argument('--inspect-bundle', metavar='PATH', help='只读校验云端迁移数据包完整性并查看内容摘要')
    mode.add_argument('--adapt-cloud', action='store_true', help='幂等适配当前主机环境（清理未监听回环代理、不可用浏览器渠道与低内存并发）')
    mode.add_argument('--pack-cloud-ready', metavar='PATH', help='一键生成纯净无锁的 Windows/独立版云端开箱即用包 (.zip)')
    mode.add_argument('--version', action='store_true', help='显示版本')
    parser.add_argument('--browser', action='store_true', help='诊断时实际启动无界面浏览器')
    parser.add_argument('--network', action='store_true', help='诊断时检测 Telegram Web 网络与代理连通性')
    parser.add_argument('--account', help='只执行指定账号，与 --run、--recheck 或 --probe 配合使用')
    parser.add_argument('--no-messager', action='store_true', help='导出云端包时不包含群聊发言预设与自定义语料')
    parser.add_argument('--no-history', action='store_true', help='导出云端包时不包含历史记录 CSV')
    parser.add_argument('--no-cloud-adapt', action='store_true', help='导入云端迁移包时不自动改写浏览器渠道与死代理配置')
    parser.add_argument('--only-shell', action='store_true', help='安装浏览器时仅下载轻量无头内核（适合无桌面云服务器，立省约 200 MB）')
    parser.add_argument('--no-shell', action='store_true', help='安装浏览器时仅下载单内核完整 Chromium（省去重复 headless_shell）')
    parser.add_argument('--if-missing', action='store_true', help='仅在尚未安装 Playwright Chromium 内核时执行下载（防脚本重复拉取）')
    parser.add_argument('--headless', action='store_true', help='环境适配时强制开启无头浏览器模式（适合无人值守云服务器）')
    parser.add_argument('--app-dir', metavar='DIR', help='构建云端开箱即用包时指定已编译独立程序目录')
    parser.add_argument('--with-browser', action='store_true', help='构建云端开箱即用包时内嵌单一浏览器内核供纯离线启动')
    args = parser.parse_args()
    if args.browser and not args.doctor:
        parser.error('--browser 需要同时使用 --doctor')
    if args.network and not args.doctor:
        parser.error('--network 需要同时使用 --doctor')
    if args.account and not (args.run or args.recheck or args.probe):
        parser.error('--account 需要同时使用 --run、--recheck 或 --probe')
    if args.no_messager and not (args.export_data or args.pack_cloud_ready):
        parser.error('--no-messager 需要同时使用 --export-data 或 --pack-cloud-ready')
    if args.no_history and not (args.export_data or args.pack_cloud_ready):
        parser.error('--no-history 需要同时使用 --export-data 或 --pack-cloud-ready')
    if args.no_cloud_adapt and not args.import_data:
        parser.error('--no-cloud-adapt 需要同时使用 --import-data')
    if (args.only_shell or args.no_shell or args.if_missing) and not args.install_browser:
        parser.error('--only-shell / --no-shell / --if-missing 需要同时使用 --install-browser')
    if args.only_shell and args.no_shell:
        parser.error('--only-shell 与 --no-shell 不能同时使用')
    if args.headless and not (args.adapt_cloud or args.import_data):
        parser.error('--headless 需要同时使用 --adapt-cloud 或 --import-data')
    if (args.app_dir or args.with_browser) and not args.pack_cloud_ready:
        parser.error('--app-dir / --with-browser 需要同时使用 --pack-cloud-ready')
    if args.home:
        os.environ['CHECKIN_HOME'] = str(Path(args.home).expanduser().resolve())
    from core.locks import FileLock, disable_windows_quick_edit
    from core.paths import BASE_DIR, RESOURCE_DIR, configure_browser_path
    disable_windows_quick_edit()
    configure_browser_path()
    if args.version:
        print((RESOURCE_DIR/'VERSION').read_text(encoding='utf-8').strip())
    elif args.install_browser or args.install_browser_deps:
        if args.install_browser and args.if_missing:
            from core.migration import detect_installed_browsers
            b_info = detect_installed_browsers(base_dir=BASE_DIR)
            if args.no_shell:
                ready = bool(b_info.get('full_chromium'))
            elif args.only_shell:
                ready = bool(b_info.get('headless_shell'))
            else:
                ready = bool(b_info.get('full_chromium') or b_info.get('headless_shell'))
            if ready:
                print('Chromium 内核已就绪，跳过重复下载')
                return 0
        if args.install_browser and not any(os.environ.get(k, '').strip() for k in ('HTTPS_PROXY', 'https_proxy', 'HTTP_PROXY', 'http_proxy')):
            try:
                from core.config import read_config
                from core.proxy import resolve_update_proxy_candidates
                try:
                    pw_cfg = read_config()
                except Exception:
                    pw_cfg = {}
                for p_url, _p_lbl in resolve_update_proxy_candidates(pw_cfg):
                    if p_url is None:
                        break
                    if p_url.lower().startswith(('http://', 'https://')):
                        os.environ['HTTP_PROXY'] = p_url
                        os.environ['HTTPS_PROXY'] = p_url
                        break
            except Exception:
                pass
        from playwright.__main__ import main as playwright_main
        pw_cmd = ['playwright', 'install-deps' if args.install_browser_deps else 'install']
        if args.install_browser and args.only_shell:
            pw_cmd.append('--only-shell')
        elif args.install_browser and args.no_shell:
            pw_cmd.append('--no-shell')
        pw_cmd.append('chromium')
        sys.argv = pw_cmd
        return playwright_main() or 0
    elif args.doctor:
        from core.config import read_config
        from core.diagnostics import diagnose
        try:
            cfg = read_config()
        except (Exception, SystemExit):
            cfg = {}
        try:
            result = asyncio.run(diagnose(browser=args.browser, network=args.network, cfg=cfg))
        except KeyboardInterrupt:
            return 130
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result['ok'] else 1
    elif args.status:
        from core.config import CONFIG_PATH, read_config, safe_name
        from core.state import load_state
        from core.timeutil import now as local_now
        from core import messager, notifications, scheduler, updater
        try:
            ver = (RESOURCE_DIR / 'VERSION').read_text(encoding='utf-8').strip()
        except OSError:
            ver = ''
        cfg = {}
        cfg_error = ''
        if CONFIG_PATH.is_file():
            try:
                cfg = read_config()
            except (Exception, SystemExit) as err:
                cfg_error = str(err)
        st = {}
        state_error = ''
        try:
            st = load_state()
        except Exception as err:
            state_error = str(err)
        today = f'{local_now(cfg):%Y-%m-%d}'
        accounts = cfg.get('accounts') or []
        profiles_dir = BASE_DIR / 'data' / 'web_profiles'
        logged_in_count = 0
        staged_sessions = 0
        pending_draft_backups = 0
        if profiles_dir.is_dir():
            for prof in profiles_dir.iterdir():
                drafts_dir = prof / 'checkin-drafts'
                if drafts_dir.is_dir():
                    try:
                        pending_draft_backups += sum(1 for f in drafts_dir.glob('*.json') if f.is_file())
                    except OSError:
                        pass
        counts = {'success': 0, 'unconfirmed': 0, 'failed': 0, 'pending': 0}
        total_groups = 0
        disabled_groups = 0
        for acc in accounts:
            if not isinstance(acc, dict) or not isinstance(acc.get('name'), str):
                continue
            try:
                sname = safe_name(acc['name'])
            except ValueError:
                sname = ''
            if sname and (profiles_dir / f'{sname}.loggedin').is_file():
                logged_in_count += 1
            if sname and (profiles_dir / f'{sname}.session.json').is_file():
                staged_sessions += 1
            acc_disabled = acc.get('enabled') is False
            for grp in acc.get('groups') or []:
                if not isinstance(grp, dict):
                    continue
                if acc_disabled or grp.get('enabled') is False:
                    disabled_groups += 1
                    continue
                total_groups += 1
                chat = str(grp.get('chat') or '')
                latest = (st.get('_last') or {}).get(acc['name'], {}).get(chat, {})
                if not isinstance(latest, dict) or latest.get('date') != today:
                    latest = {}
                done = (st.get(acc['name']) or {}).get(chat) == today
                confirm = latest.get('confirm') or ('success' if done else 'pending')
                if confirm not in counts:
                    confirm = 'pending'
                counts[confirm] += 1
        msg_svc = messager.MessagerService(lambda: cfg, lambda: False, recover_on_init=False)
        auth_summary = msg_svc.auth_service.get_status_summary(cfg)
        from core.migration import detect_installed_browsers, is_low_resource_mode
        b_info = detect_installed_browsers(BASE_DIR)
        if b_info['full_chromium'] and b_info['headless_shell']:
            kernel_mode = 'dual'
        elif b_info['headless_shell']:
            kernel_mode = 'headless_shell'
        elif b_info['full_chromium']:
            kernel_mode = 'single_full'
        elif b_info['system_edge'] or b_info['system_chrome']:
            kernel_mode = 'system_browser'
        else:
            kernel_mode = 'missing'
        gui_lock_probe = FileLock(BASE_DIR / 'data' / 'locks' / 'gui.lock')
        service_running = False
        if gui_lock_probe.try_acquire():
            gui_lock_probe.release()
        else:
            service_running = True
        print(json.dumps({
            'ok': not cfg_error and not state_error,
            'version': ver,
            'data_home': str(BASE_DIR),
            'service_running': service_running,
            'browser_kernel_mode': kernel_mode,
            'low_resource_mode': is_low_resource_mode(cfg, headless=bool(cfg.get('web_headless', False))),
            'config_exists': CONFIG_PATH.is_file(),
            'config_error': cfg_error,
            'state_error': state_error,
            'pending_draft_backups': pending_draft_backups,
            'today': today,
            'accounts_total': len(accounts),
            'accounts_logged_in': logged_in_count,
            'staged_sessions': staged_sessions,
            'groups_total': total_groups,
            'disabled_groups': disabled_groups,
            'today_counts': counts,
            'schedule': scheduler.describe(cfg),
            'messager': msg_svc.summary(cfg),
            'messager_auth': {
                **{
                    key: val for key, val in auth_summary.items()
                    if key in ('enforced', 'account_count', 'authorized_count', 'known_uid_count', 'license_count', 'revocation')
                },
                'accounts': {
                    name: {
                        'uid': info.get('uid', ''),
                        'authorized': bool(info.get('authorized')),
                        'status': info.get('status', ''),
                        'expires_label': info.get('expires_label', ''),
                    }
                    for name, info in (auth_summary.get('accounts') or {}).items()
                },
            },
            'notification': notifications.last_status(),
            'update': updater.read_update_status(),
        }, ensure_ascii=False, indent=2))
        return 0 if (not cfg_error and not state_error) else 1
    elif args.login:
        from web_engine import cmd_login
        try:
            asyncio.run(cmd_login(args.login))
        except KeyboardInterrupt:
            return 130
    elif args.selftest:
        from checkin import selftest
        return selftest()
    elif args.notify_test:
        from core.config import load_config
        from core.log import setup_logging
        from core.state import load_state
        from core import notifications
        setup_logging()
        result = notifications.send_preview(load_config(), load_state())
        return 0 if result['ok'] else 1
    elif args.check_update or args.update:
        from core.config import read_config
        from core.log import setup_logging
        from core import updater
        setup_logging()
        try:
            cfg = read_config()
        except (Exception, SystemExit):
            cfg = {}
        if args.check_update:
            result = updater.check_for_updates(cfg, force_refresh=True)
            print(json.dumps({
                'ok': bool(result.get('ok')),
                'current_version': result.get('current_version', ''),
                'latest_version': result.get('latest_version', ''),
                'update_available': bool(result.get('update_available')),
                'mode': result.get('mode', ''),
                'target': result.get('target', ''),
                'last_error': result.get('last_error', ''),
            }, ensure_ascii=False, indent=2))
            return 0 if result.get('ok') else 1
        locks_dir = BASE_DIR / 'data' / 'locks'
        fixed_locks, run_locks, acc_locks = _collect_cli_locks(locks_dir, '--update', update_mode=True)
        lock_checks = fixed_locks + run_locks + acc_locks
        held_upd_locks = []
        try:
            for lock_name, msg in lock_checks:
                probe_lock = FileLock(locks_dir / lock_name)
                if probe_lock.try_acquire():
                    held_upd_locks.append(probe_lock)
                else:
                    print(json.dumps({'ok': False, 'updated': False, 'error': msg}, ensure_ascii=False, indent=2))
                    return 1
            result = updater.apply_update(cfg)
        finally:
            for lk in reversed(held_upd_locks):
                lk.release()
        print(json.dumps({
            'ok': bool(result.get('ok')),
            'updated': bool(result.get('updated')),
            'current_version': result.get('current_version', ''),
            'applied_version': result.get('applied_version', ''),
            'restart_required': bool(result.get('restart_required')),
            'deferred_swap': bool(result.get('deferred_swap')),
            'warning': result.get('warning', ''),
        }, ensure_ascii=False, indent=2))
        if result.get('deferred_swap') and result.get('swap_plan_path'):
            try:
                updater.spawn_deferred_swap_helper(result['swap_plan_path'], relaunch=False)
            except Exception as err:
                updater._record_update_failure(
                    f'拉起延迟替换脚本失败：{err}',
                    clear_deferred=True,
                )
                print(json.dumps({'ok': False, 'updated': False, 'error': f'拉起延迟替换脚本失败：{err}'}, ensure_ascii=False, indent=2))
                return 1
        return 0
    elif args.export_data or args.import_data or args.inspect_bundle or args.adapt_cloud or args.pack_cloud_ready:
        from core.config import CONFIG_PATH
        from core.log import setup_logging
        from core import migration
        setup_logging()
        if args.inspect_bundle:
            res = migration.inspect_cloud_bundle(args.inspect_bundle)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        # 迁移读写操作前检测活动锁，防止与运行中的控制台/签到/发言进程并发改写数据目录
        mig_op = (
            '--import-data' if args.import_data
            else '--adapt-cloud' if args.adapt_cloud
            else '--pack-cloud-ready' if args.pack_cloud_ready
            else '--export-data'
        )
        mig_locks_dir = BASE_DIR / 'data' / 'locks'
        fixed_locks, run_locks, acc_locks = _collect_cli_locks(mig_locks_dir, mig_op, update_mode=False)
        held_mig_locks = []
        try:
            for lock_name, msg in (fixed_locks + run_locks):
                probe_lock = FileLock(mig_locks_dir / lock_name)
                if probe_lock.try_acquire():
                    held_mig_locks.append(probe_lock)
                else:
                    print(json.dumps({'ok': False, 'error': msg}, ensure_ascii=False, indent=2))
                    return 1
            # 账号锁先探活判忙后立即释放，避免后续 migration 内部再次获取同一账号锁时同进程自死锁
            for lock_name, msg in acc_locks:
                probe_lock = FileLock(mig_locks_dir / lock_name)
                if probe_lock.try_acquire():
                    probe_lock.release()
                else:
                    print(json.dumps({'ok': False, 'error': msg}, ensure_ascii=False, indent=2))
                    return 1
            if args.adapt_cloud:
                adapts = migration.adapt_config_for_host(CONFIG_PATH, force_headless=args.headless)
                print(json.dumps({
                    'ok': True,
                    'config_path': str(CONFIG_PATH),
                    'adaptations_count': len(adapts),
                    'adaptations': adapts,
                }, ensure_ascii=False, indent=2))
                return 0
            if args.pack_cloud_ready:
                res = migration.build_cloud_ready_package(
                    args.pack_cloud_ready,
                    app_dir=args.app_dir,
                    include_messager=not args.no_messager,
                    include_history=not args.no_history,
                    include_browser=args.with_browser,
                )
                print(json.dumps(res, ensure_ascii=False, indent=2))
                return 0
            if args.export_data:
                res = migration.export_cloud_bundle(
                    args.export_data,
                    include_messager=not args.no_messager,
                    include_history=not args.no_history,
                )
                print(json.dumps({
                    'ok': bool(res.get('ok', True)),
                    'path': str(res.get('path') or args.export_data),
                    'size_bytes': int(res.get('size_bytes') or 0),
                    'files_count': int(res.get('files_count') or 0),
                    'images_count': int(res.get('images_count') or 0),
                    'missing_images': res.get('missing_images') or [],
                    'accounts_total': int(res.get('accounts_total') or 0),
                    'accounts_with_auth': int(res.get('accounts_with_auth') or 0),
                    'has_messager': bool(res.get('has_messager')),
                    'has_history': bool(res.get('has_history')),
                    'has_secrets': bool(res.get('has_secrets')),
                }, ensure_ascii=False, indent=2))
                return 0
            res = migration.import_cloud_bundle(
                args.import_data,
                cloud_adapt=not args.no_cloud_adapt,
                force_headless=args.headless,
            )
            print(json.dumps({
                'ok': bool(res.get('ok', True)),
                'restored_files': int(res.get('restored_files') or 0),
                'sessions_staged': int(res.get('sessions_staged') or 0),
                'sessions_with_auth': int(res.get('sessions_with_auth') or 0),
                'account_names': res.get('account_names') or [],
                'missing_images': res.get('missing_images') or [],
                'adaptations_count': len(res.get('adaptations') or []),
                'adaptations': res.get('adaptations') or [],
            }, ensure_ascii=False, indent=2))
            return 0
        finally:
            for lk in reversed(held_mig_locks):
                lk.release()
    elif args.run or args.schedule or args.recheck or args.probe:
        from checkin import main as checkin_main, probe_main, recheck_main, scheduled_main
        coro = (
            scheduled_main() if args.schedule
            else recheck_main(args.account) if args.recheck
            else probe_main(args.account) if args.probe
            else checkin_main(args.account)
        )
        try:
            return asyncio.run(coro) or 0
        except KeyboardInterrupt:
            print('\n已中断')
            return 130
    else:
        from gui import run
        run()
    return 0


if __name__ == '__main__':
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    raise SystemExit(main())
