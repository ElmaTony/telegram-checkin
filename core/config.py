"""One configuration schema shared by the editor, CLI and browser engine."""
import ipaddress
import math
import re
import sys
import urllib.parse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import yaml
from . import BASE_DIR
from .storage import atomic_write
from .logic import VALID_METHODS, button_message_ref, click_steps, infer_method

CONFIG_PATH = BASE_DIR / "config.yaml"
_DEVICES = {"CON", "CONIN$", "CONOUT$", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
_TITLE_JUNK = re.compile(r'[\uE000-\uF8FF\u200b-\u200f\uFEFF]')


def clean_title(value):
    """Strip Telegram private-use icon glyphs and collapse extra whitespace in chat titles."""
    return ' '.join(_TITLE_JUNK.sub('', str(value or '')).split()).strip()


def safe_name(name):
    result = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", str(name).strip())
    if (not result or result in (".", "..") or result.endswith((".", " "))
            or result.startswith("_") or result.split(".")[0].upper() in _DEVICES):
        raise ValueError("账号名不能为空、点目录、系统保留名，或以下划线开头")
    return result


def _words(value):
    return isinstance(value, list) and all(isinstance(word, str) and word.strip() for word in value)


def _has_text(value):
    if isinstance(value, str):
        return bool(value.strip())
    return isinstance(value, list) and bool(value) and all(isinstance(w, str) and w.strip() for w in value)


def _range(value):
    values = value if isinstance(value, list) else [value]
    if len(values) not in (1, 2):
        return False
    if any(isinstance(n, bool) or not isinstance(n, (int, float)) or not math.isfinite(n) or not 0 <= n <= 3600 for n in values):
        return False
    return len(values) == 1 or values[0] <= values[1]


def validate_config(cfg):
    """Return a readable error, never raise for malformed API input. Empty setup is valid."""
    if not isinstance(cfg, dict):
        return "配置必须是对象"
    accounts = cfg.get("accounts", [])
    if not isinstance(accounts, list):
        return "accounts 必须是账号数组"
    schedule = cfg.get('schedule', {})
    notifications = cfg.get('notifications', {})
    if not isinstance(schedule, dict) or not isinstance(notifications, dict):
        return 'schedule 和 notifications 必须是对象'
    for key in ('enabled', 'headless', 'catch_up', 'auto_recheck', 'auto_retry_failed', 'auto_resume_messager'):
        if key in schedule and not isinstance(schedule[key], bool):
            return f'schedule.{key} 必须是布尔值'
    for delay_key in ('auto_recheck_delay_seconds', 'auto_retry_delay_seconds'):
        if delay_key in schedule:
            delay_val = schedule[delay_key]
            if isinstance(delay_val, bool) or not isinstance(delay_val, int) or not 10 <= delay_val <= 300:
                return f'schedule.{delay_key} 必须是 10–300 的整数'
    if not isinstance(schedule.get('time', '09:00'), str) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', schedule.get('time', '09:00')):
        return '定时签到时间必须为 HH:MM（00:00–23:59）'
    try:
        if not isinstance(schedule.get('timezone', 'Asia/Hong_Kong'), str):
            raise ValueError()
        ZoneInfo(schedule.get('timezone', 'Asia/Hong_Kong'))
    except (ValueError, ZoneInfoNotFoundError, OSError, KeyError):
        return '时区无效，请使用 Asia/Hong_Kong 等 IANA 时区；Windows 请安装 tzdata'
    selected = schedule.get('accounts', [])
    if not isinstance(selected, list) or any(not isinstance(name, str) for name in selected) or len(set(selected)) != len(selected):
        return '定时账号必须为不重复的账号名数组（空数组代表全部）'
    if any(name not in {a.get('name') for a in accounts if isinstance(a, dict) and isinstance(a.get('name'), str)} for name in selected):
        return '定时账号不存在，请重新选择'
    if schedule.get('enabled') and not any(
        a.get('enabled') is not False and isinstance(a.get('groups'), list) and any((not isinstance(g, dict) or g.get('enabled') is not False) for g in a['groups'])
        for a in accounts if isinstance(a, dict) and (not selected or a.get('name') in selected)
    ):
        return '启用定时签到前请配置至少一个已启用的账号和签到会话'
    for key in ('enabled', 'only_on_issues', 'messager_alerts'):
        if key in notifications and not isinstance(notifications[key], bool):
            return f'notifications.{key} 必须是布尔值'
    if any(key in notifications for key in ('sendkey', 'send_key', 'key')):
        return 'SendKey 请在定时与通知页单独保存，或使用 SERVERCHAN_SENDKEY 环境变量'
    def _validate_proxy_text(raw_value, field_label):
        if not isinstance(raw_value, str):
            return f'{field_label} 必须是字符串'
        val = raw_value.strip()
        if not val or val.lower() in ('direct', 'none'):
            return None
        if any(c in val for c in ('\r', '\n', '\t', ' ')):
            return f'{field_label} 不能包含空白或换行符'
        low = val.lower()
        if low.startswith('socks4'):
            return f'{field_label} 暂不支持 socks4 协议，请使用 http(s):// 或 socks5://'
        cand = val if '://' in val else f'http://{val}'
        try:
            parsed = urllib.parse.urlsplit(cand)
            port = parsed.port
        except ValueError:
            return f'{field_label} 格式无效，请填写 http(s):// 或 socks5:// 代理地址'
        host = parsed.hostname or ''
        if not host or (parsed.scheme or '').lower() not in ('http', 'https', 'socks5', 'socks5h'):
            return f'{field_label} 格式无效，请填写 http(s):// 或 socks5:// 代理地址'
        if '[' in (parsed.netloc or '') and ']' in (parsed.netloc or ''):
            try:
                ipaddress.ip_address(host)
            except ValueError:
                return f'{field_label} 方括号内必须是有效的 IPv6 地址'
        if port is not None and not 1 <= port <= 65535:
            return f'{field_label} 端口必须在 1–65535 之间'
        from core.proxy import _build_proxy_dict
        if _build_proxy_dict(val) is None:
            return f'{field_label} 格式无效，请填写 http(s):// 或 socks5:// 代理地址'
        return None
    if 'auto_update' in cfg:
        upd = cfg['auto_update']
        if not isinstance(upd, dict):
            return 'auto_update 必须是对象'
        for key in ('enabled', 'apply_automatically'):
            if key in upd and not isinstance(upd[key], bool):
                return f'auto_update.{key} 必须是布尔值'
        if 'check_interval_hours' in upd:
            hrs = upd['check_interval_hours']
            if isinstance(hrs, bool) or not isinstance(hrs, int) or not 1 <= hrs <= 168:
                return 'auto_update.check_interval_hours 必须是 1–168 的整数'
        if 'proxy' in upd:
            proxy_err = _validate_proxy_text(upd['proxy'], 'auto_update.proxy')
            if proxy_err:
                return proxy_err
        if 'repo' in upd:
            repo_val = upd['repo']
            if not isinstance(repo_val, str) or (
                repo_val.strip()
                and (
                    '..' in repo_val
                    or not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo_val.strip())
                )
            ):
                return 'auto_update.repo 格式无效，应为 owner/repo'
    if 'messager_max_concurrency' in cfg:
        conc = cfg['messager_max_concurrency']
        if isinstance(conc, bool) or not isinstance(conc, int) or not 1 <= conc <= 10:
            return 'messager_max_concurrency 必须是 1–10 的整数'

    for key in ('web_proxy', 'web_proxy_host', 'gui_host', 'gui_token', 'gui_public_url', 'messager_auth_revocation_url'):
        if key in cfg and not isinstance(cfg[key], str):
            return f'{key} 必须是字符串'
    if 'gui_token' in cfg:
        raw_tok = cfg['gui_token'].strip()
        if raw_tok and any(ord(c) < 0x21 or ord(c) > 0x7E for c in raw_tok):
            return 'gui_token 仅允许可见 ASCII 字符（不能包含中文、空格或控制字符）'
    if 'gui_public_url' in cfg:
        pub_url = cfg['gui_public_url'].strip()
        if pub_url:
            if any(c in pub_url for c in ('\r', '\n', '\t', ' ')) or '#' in pub_url or '?' in pub_url:
                return 'gui_public_url 不能包含空白、换行、查询参数或片段字符'
            low_pub = pub_url.lower()
            if not low_pub.startswith(('http://', 'https://')):
                return 'gui_public_url 必须以 http:// 或 https:// 开头'
            try:
                parsed_pub = urllib.parse.urlsplit(pub_url)
                pub_port = parsed_pub.port
            except ValueError:
                return 'gui_public_url 格式无效'
            if not parsed_pub.netloc or not parsed_pub.hostname:
                return 'gui_public_url 缺少有效主机名或 IP'
            if pub_port is not None and not 1 <= pub_port <= 65535:
                return 'gui_public_url 端口必须在 1–65535 之间'
    if 'messager_auth_revocation_url' in cfg:
        rev_url = cfg['messager_auth_revocation_url'].strip()
        if rev_url:
            if any(c in rev_url for c in ('\r', '\n', '\t', ' ')):
                return 'messager_auth_revocation_url 不能包含空白或换行符'
            try:
                parsed_rev = urllib.parse.urlsplit(rev_url)
                rev_port = parsed_rev.port
            except ValueError:
                return 'messager_auth_revocation_url 格式无效'
            if rev_port is not None and not 1 <= rev_port <= 65535:
                return 'messager_auth_revocation_url 端口必须在 1–65535 之间'
            rev_scheme = (parsed_rev.scheme or '').lower()
            rev_host = (parsed_rev.hostname or '').lower()
            rev_allowed = bool(
                parsed_rev.netloc
                and rev_host
                and parsed_rev.username is None
                and parsed_rev.password is None
                and (rev_scheme == 'https' or (rev_scheme == 'http' and rev_host in ('127.0.0.1', 'localhost', '::1')))
            )
            if not rev_allowed:
                return 'messager_auth_revocation_url 必须是 https:// 或本机回环地址（不允许内嵌凭据）'
    if 'web_proxy' in cfg:
        proxy_err = _validate_proxy_text(cfg['web_proxy'], 'web_proxy')
        if proxy_err:
            return proxy_err
    raw_gui_host = str(cfg.get('gui_host') or '').strip()
    if raw_gui_host:
        if any(c in raw_gui_host for c in ('\r', '\n', '\t', ' ', '/', '\\', '@', '?', '#')):
            return 'gui_host 格式无效，请填写纯 IP 或主机名（不要包含端口或空格）'
        has_brackets = raw_gui_host.startswith('[') and raw_gui_host.endswith(']')
        stripped_host = raw_gui_host[1:-1] if has_brackets else raw_gui_host
        is_valid_ip = False
        ip_obj = None
        try:
            ip_obj = ipaddress.ip_address(stripped_host)
            is_valid_ip = True
        except ValueError:
            is_valid_ip = False
        if has_brackets and not isinstance(ip_obj, ipaddress.IPv6Address):
            return 'gui_host 格式无效，方括号仅可用于包裹合法 IPv6 地址（例如 [::1]）'
        if not is_valid_ip:
            if ':' in raw_gui_host or not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*', stripped_host):
                return 'gui_host 格式无效，请填写有效的 IPv4、IPv6 或主机名（例如 127.0.0.1 或 0.0.0.0）'
        import os
        if stripped_host.lower() not in ('127.0.0.1', 'localhost', '::1') and not str(cfg.get('gui_token') or '').strip() and not os.environ.get('CHECKIN_GUI_TOKEN', '').strip():
            return 'gui_host 绑定非本地地址时必须配置 gui_token（或设置 CHECKIN_GUI_TOKEN 环境变量）'
    for key in ("group_delay_seconds", "account_delay_seconds"):
        if key in cfg and not _range(cfg[key]):
            return f"{key} 必须是 0–3600 秒，范围下限不能大于上限"
    if "reply_wait_seconds" in cfg and (isinstance(cfg["reply_wait_seconds"], list) or not _range(cfg["reply_wait_seconds"])):
        return "reply_wait_seconds 必须是 0–3600 秒的数字"
    for key in ("success_keywords", "fail_keywords"):
        if key in cfg and not _words(cfg[key]):
            return f"{key} 必须是字符串数组"
    if cfg.get("reply_mode", "reply_only") not in ("after", "reply_only"):
        return "reply_mode 无效（after / reply_only）"
    for key in ("web_headless", "reply_second_pass", "low_resource_mode", "skip_proxy_preflight"):
        if key in cfg and not isinstance(cfg[key], bool):
            return f"{key} 必须是布尔值"
    if cfg.get('web_browser_channel') not in (None, '', 'chrome', 'msedge'):
        return 'web_browser_channel 只能为 chrome 或 msedge'
    if "gui_port" in cfg and (isinstance(cfg["gui_port"], bool) or not isinstance(cfg["gui_port"], int) or not 1 <= cfg["gui_port"] <= 65535):
        return "gui_port 必须是 1–65535 的整数"
    seen = set()
    for index, account in enumerate(accounts, 1):
        if not isinstance(account, dict) or not isinstance(account.get("name"), str):
            return f"账号 {index} 必须包含字符串 name"
        if any(c in account["name"] for c in ("\r", "\n")):
            return f"账号「{account['name']}」名称不能包含换行符"
        if account["name"] != account["name"].strip():
            return f"账号「{account['name']}」名称首尾不能包含空格"
        try:
            profile = safe_name(account["name"]).casefold()
        except ValueError as error:
            return str(error)
        if profile in seen:
            return f"账号「{account['name']}」与其他账号的会话文件名冲突，请换一个账号名"
        seen.add(profile)
        if 'enabled' in account and not isinstance(account['enabled'], bool):
            return f"账号「{account['name']}」的 enabled 必须是布尔值"
        if 'web_proxy' in account:
            proxy_err = _validate_proxy_text(account['web_proxy'], f"账号「{account['name']}」的 web_proxy")
            if proxy_err:
                return proxy_err
        groups = account.get("groups", [])
        if not isinstance(groups, list):
            return f"账号「{account['name']}」的 groups 必须是数组"
        chats = set()
        primary_systems = set()
        for g_idx, group in enumerate(groups, 1):
            if not isinstance(group, dict):
                return f"账号「{account['name']}」第 {g_idx} 个群配置必须是对象"
            chat = str(group.get("chat") or "").strip().lstrip("#")
            title_hint = clean_title(group.get("title", "")) if isinstance(group.get("title"), str) else ""
            group_ctx = f"账号「{account['name']}」群「{title_hint or chat or f'第 {g_idx} 个'}」"
            if not re.fullmatch(r"-?\d+|@[A-Za-z0-9_]{3,}", chat):
                return f"{group_ctx}：没填有效 chat（@用户名 或数字 ID）"
            if chat.casefold() in chats:
                return f"账号「{account['name']}」重复配置了会话 {chat}，请合并为多步动作"
            chats.add(chat.casefold())
            if 'enabled' in group and not isinstance(group['enabled'], bool):
                return f"{group_ctx}：enabled 必须是布尔值"
            if 'reply_wait_seconds' in group and (isinstance(group['reply_wait_seconds'], list) or not _range(group['reply_wait_seconds'])):
                return f"{group_ctx}：reply_wait_seconds 必须是 0–3600 秒的数字"
            if group.get("reply_mode", cfg.get("reply_mode", "reply_only")) not in ("after", "reply_only"):
                return f"{group_ctx}：reply_mode 无效（after / reply_only）"
            for key in ("title", "topic", "folder", "share_group"):
                if key in group:
                    if not isinstance(group[key], str):
                        return f"{group_ctx}：{key} 必须是字符串"
                    if any(c in group[key] for c in ("\r", "\n")):
                        return f"{group_ctx}：{key} 不能包含换行符"
            if 'is_forum' in group and not isinstance(group['is_forum'], bool):
                return f"{group_ctx}：is_forum 必须是布尔值"
            if group.get('is_forum') and not clean_title(group.get('topic', '')):
                return f"{group_ctx}：论坛群必须选择发送话题"
            if group.get('topic_id') is not None and (not isinstance(group['topic_id'], str) or not re.fullmatch(r'[1-9]\d*', group['topic_id']) or not clean_title(group.get('topic', ''))):
                return f"{group_ctx}：topic_id 必须是正整数字符串，并同时填写话题名称"
            if 'primary' in group and not isinstance(group['primary'], bool):
                return f"{group_ctx}：primary 必须是布尔值"
            norm_share = str(group.get('share_group') or '').strip()
            if group.get('primary') and norm_share:
                if norm_share in primary_systems:
                    return f"{group_ctx}：每个共用系统只能指定一个主签到群"
                primary_systems.add(norm_share)
            for key in ("success_keywords", "fail_keywords"):
                if key in group and not _words(group[key]):
                    return f"{group_ctx}：{key} 必须是字符串数组"
            actions = group.get("actions")
            if actions is not None and (not isinstance(actions, list) or not actions or any(not isinstance(a, dict) for a in actions)):
                return f"{group_ctx}：actions 必须是非空动作数组"
            for a_idx, action in enumerate(actions or [group], 1):
                action_ctx = f"{group_ctx} 动作 #{a_idx}" if actions else group_ctx
                method = action.get("method")
                if method is not None and method not in VALID_METHODS:
                    return f"{action_ctx}：method「{method}」无效（{'/'.join(VALID_METHODS)}）"
                for key in ("message", "image", "click_button"):
                    value = action.get(key)
                    if value is not None and (
                        (not isinstance(value, str) and (not value or not _words(value)))
                        or (isinstance(value, str) and key in ("image", "click_button") and not value.strip())
                    ):
                        return f"{action_ctx}：{key} 不能为空且必须是字符串或非空字符串数组"
                eff_method = method or infer_method(action)
                if eff_method in ("image_text", "image_only") and not _has_text(action.get("image")):
                    return f"{action_ctx}：图片签到必须配置图片路径"
                if eff_method == "image_text" and not _has_text(action.get("message")):
                    return f"{action_ctx}：图片＋文字签到必须配置说明文字"
                if eff_method == "command_button" and not click_steps(action):
                    return f"{action_ctx}：口令＋按钮签到必须配置按钮文字"
                if eff_method in ("command", "command_button") and not _has_text(action.get("message")):
                    return f"{action_ctx}：口令签到必须配置口令"
                if eff_method == "text" and "message" in action and not _has_text(action.get("message")):
                    return f"{action_ctx}：文字签到消息不能为空"
                if eff_method == "button_only":
                    label = action.get("click_button")
                    if not isinstance(label, str) or not label.strip() or any(c in label for c in ("\r", "\n")):
                        return f"{action_ctx}：仅按钮签到必须填写一个按钮的完整文字"
                    reference = action.get("button_message")
                    if reference is not None and reference != "":
                        try:
                            button_message_ref(reference)
                        except ValueError as error:
                            return f"{action_ctx}：{error}"
                    elif chat.startswith("-"):
                        return f"{action_ctx}：群聊的仅按钮签到需要指定消息链接或数字消息 ID"
    return None


def normalize_config(cfg):
    """Normalize group identifiers and whitespace-padded metadata in place."""
    if not isinstance(cfg, dict):
        return cfg
    if isinstance(cfg.get("web_proxy"), str):
        cfg["web_proxy"] = cfg["web_proxy"].strip()
    raw_accounts = cfg.get("accounts")
    for account in (raw_accounts if isinstance(raw_accounts, list) else ()):
        if not isinstance(account, dict):
            continue
        if isinstance(account.get("web_proxy"), str):
            account["web_proxy"] = account["web_proxy"].strip()
            if not account["web_proxy"]:
                account.pop("web_proxy", None)
        raw_groups = account.get("groups")
        for group in (raw_groups if isinstance(raw_groups, list) else ()):
            if not isinstance(group, dict):
                continue
            if group.get("chat") is not None:
                group["chat"] = str(group["chat"]).strip().lstrip("#")
            if isinstance(group.get("title"), str):
                group["title"] = clean_title(group["title"])
            if isinstance(group.get("topic"), str):
                cleaned_topic = clean_title(group["topic"])
                group["topic"] = cleaned_topic if cleaned_topic else group["topic"].strip()
            for key in ("folder", "share_group"):
                if isinstance(group.get(key), str):
                    group[key] = group[key].strip()
            if "share_group" in group and not group["share_group"]:
                group.pop("share_group", None)
            if not group.get("share_group"):
                group.pop("primary", None)
    return cfg


def read_config():
    """读取并校验配置，失败时抛出异常而不退出进程。"""
    with open(CONFIG_PATH, encoding="utf-8") as stream:
        cfg = yaml.safe_load(stream) or {}
    error = validate_config(cfg)
    if error:
        raise ValueError(error)
    return normalize_config(cfg)


def load_config():
    try:
        return read_config()
    except (OSError, yaml.YAMLError) as error:
        sys.exit(f"无法读取配置：{error}")
    except ValueError as error:
        sys.exit(str(error))


def save_config(cfg):
    error = validate_config(cfg)
    if error:
        raise ValueError(error)
    normalize_config(cfg)
    if CONFIG_PATH.exists():
        try:
            previous = CONFIG_PATH.read_text(encoding="utf-8")
            if isinstance(yaml.safe_load(previous), dict):
                atomic_write(CONFIG_PATH.with_suffix(".yaml.bak"), previous)
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            pass
    atomic_write(CONFIG_PATH, yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False))
