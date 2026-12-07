"""The same entry point is used by source installations and standalone packages."""
import argparse
import asyncio
import json
import os
import sys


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
    mode.add_argument('--version', action='store_true', help='显示版本')
    parser.add_argument('--browser', action='store_true', help='诊断时实际启动无界面浏览器')
    parser.add_argument('--network', action='store_true', help='诊断时检测 Telegram Web 网络与代理连通性')
    parser.add_argument('--account', help='只执行指定账号，与 --run、--recheck 或 --probe 配合使用')
    parser.add_argument('--no-messager', action='store_true', help='导出云端迁移包时不包含群聊发言预设与自定义语料')
    args = parser.parse_args()
    if args.browser and not args.doctor:
        parser.error('--browser 需要同时使用 --doctor')
    if args.network and not args.doctor:
        parser.error('--network 需要同时使用 --doctor')
    if args.account and not (args.run or args.recheck or args.probe):
        parser.error('--account 需要同时使用 --run、--recheck 或 --probe')
    if args.no_messager and not args.export_data:
        parser.error('--no-messager 需要同时使用 --export-data')
    if args.home:
        os.environ['CHECKIN_HOME'] = args.home
    from core.paths import BASE_DIR, RESOURCE_DIR, configure_browser_path
    configure_browser_path()
    if args.version:
        print((RESOURCE_DIR/'VERSION').read_text(encoding='utf-8').strip())
    elif args.install_browser or args.install_browser_deps:
        from playwright.__main__ import main as playwright_main
        sys.argv = ['playwright', 'install-deps' if args.install_browser_deps else 'install', 'chromium']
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
        st = load_state()
        today = f'{local_now(cfg):%Y-%m-%d}'
        accounts = cfg.get('accounts') or []
        profiles_dir = BASE_DIR / 'data' / 'web_profiles'
        logged_in_count = 0
        counts = {'success': 0, 'unconfirmed': 0, 'failed': 0, 'pending': 0}
        total_groups = 0
        for acc in accounts:
            if not isinstance(acc, dict) or not isinstance(acc.get('name'), str):
                continue
            try:
                sname = safe_name(acc['name'])
            except ValueError:
                sname = ''
            if sname and (profiles_dir / f'{sname}.loggedin').is_file():
                logged_in_count += 1
            for grp in acc.get('groups') or []:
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
        print(json.dumps({
            'ok': not cfg_error,
            'version': ver,
            'data_home': str(BASE_DIR),
            'config_exists': CONFIG_PATH.is_file(),
            'config_error': cfg_error,
            'today': today,
            'accounts_total': len(accounts),
            'accounts_logged_in': logged_in_count,
            'groups_total': total_groups,
            'today_counts': counts,
            'schedule': scheduler.describe(cfg),
            'messager': msg_svc.summary(cfg),
            'notification': notifications.last_status(),
            'update': updater.read_update_status(),
        }, ensure_ascii=False, indent=2))
        return 0 if not cfg_error else 1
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
            result = updater.check_for_updates(cfg)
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
        result = updater.apply_update(cfg)
        print(json.dumps({
            'ok': bool(result.get('ok')),
            'updated': bool(result.get('updated')),
            'current_version': result.get('current_version', ''),
            'applied_version': result.get('applied_version', ''),
            'restart_required': bool(result.get('restart_required')),
            'warning': result.get('warning', ''),
        }, ensure_ascii=False, indent=2))
        return 0
    elif args.export_data or args.import_data:
        from core.log import setup_logging
        from core import migration
        setup_logging()
        if args.export_data:
            res = migration.export_cloud_bundle(args.export_data, include_messager=not args.no_messager)
            print(json.dumps({
                'ok': bool(res.get('ok', True)),
                'path': str(res.get('path') or args.export_data),
                'size_bytes': int(res.get('size_bytes') or 0),
                'files_count': int(res.get('files_count') or 0),
                'accounts_total': int(res.get('accounts_total') or 0),
                'accounts_with_auth': int(res.get('accounts_with_auth') or 0),
                'has_messager': bool(res.get('has_messager')),
                'has_secrets': bool(res.get('has_secrets')),
            }, ensure_ascii=False, indent=2))
            return 0
        res = migration.import_cloud_bundle(args.import_data)
        print(json.dumps({
            'ok': bool(res.get('ok', True)),
            'restored_files': int(res.get('restored_files') or 0),
            'sessions_staged': int(res.get('sessions_staged') or 0),
            'sessions_with_auth': int(res.get('sessions_with_auth') or 0),
            'adaptations_count': len(res.get('adaptations') or []),
        }, ensure_ascii=False, indent=2))
        return 0
    elif args.run or args.schedule or args.recheck or args.probe:
        from checkin import main as checkin_main, probe_main, recheck_main, scheduled_main
        flag = '--schedule' if args.schedule else '--recheck' if args.recheck else '--probe' if args.probe else None
        sys.argv = ['checkin', *([flag] if flag else []), *(['--account', args.account] if args.account else [])]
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
