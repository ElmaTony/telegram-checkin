#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Telegram 网页版（web.telegram.org/k/）签到引擎。

不需要 api_id/api_hash：Playwright 驱动真实 Chromium，扫码登录一次，
会话保存在 data/web_profiles/<账号名>/，之后全自动签到。

用法：
    python web_engine.py login 账号名    # 打开浏览器扫码登录（账号名同 config.yaml）
    python web_engine.py test 账号名     # 打开浏览器手动检查会话是否有效
"""

import asyncio
import base64
import hashlib
import inspect
import json
import logging
import math
import os
import re
import subprocess
import sys
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from zoneinfo import ZoneInfo

from playwright.async_api import TimeoutError as PlaywrightTimeoutError, async_playwright
from core.config import clean_title, safe_name
from core.logic import _EXPLICIT_RESULT, button_message_ref
from core.locks import FileLock
from core.messager_auth import clear_account_uid_cache, extract_uid_from_local_storage, try_normalize_uid, write_account_uid_cache
from core.migration import has_telegram_auth_storage
from core.proxy import COMMON_PROXY_PORTS, ProxyConnectivityError, _build_proxy_dict, resolve_proxy, verify_telegram_connectivity
from core.storage import atomic_write
from core.paths import BASE_DIR, account_lock_path, configure_browser_path, resolve_image_path, visible_browser_available
from core.timeutil import timezone_name


class LoginRequiredError(RuntimeError):
    """Raised when Telegram Web confirms the session is genuinely logged out and needs QR login."""


_HAS_TELEGRAM_AUTH_JS = r"""(store) => {
    if (!store) return false;
    const get = k => typeof store.getItem === 'function' ? store.getItem(k) : store[k];
    if (String(get('user_auth') || '').trim()) return true;
    for (let i = 1; i <= 4; i++) {
        const raw = String(get('account' + i) || '').trim();
        if (!raw) continue;
        try {
            const obj = JSON.parse(raw);
            if (obj && typeof obj === 'object' && (
                obj.userId || obj.auth_key ||
                obj.dc1_auth_key || obj.dc2_auth_key || obj.dc3_auth_key || obj.dc4_auth_key || obj.dc5_auth_key
            )) return true;
        } catch {}
    }
    for (let dc = 1; dc <= 5; dc++) {
        if (String(get('dc' + dc + '_auth_key') || '').trim()) return true;
    }
    return Boolean(String(get('auth_key_fingerprint') || '').trim());
}"""

_ALLOWED_IMAGE_EXTS = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp', '.avif'}


def _is_int_peer(value):
    return bool(re.fullmatch(r'-?[0-9]+', str(value or '').strip()))


async def _call_is_logged_in(engine, allow_relogin=False):
    """Invoke engine.is_logged_in compatibly with fake/mock engines lacking optional parameters."""
    fn = getattr(engine, 'is_logged_in', None)
    if not callable(fn):
        return False
    try:
        params = inspect.signature(fn).parameters
        if 'allow_relogin' in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
            return await fn(allow_relogin=allow_relogin)
    except (TypeError, ValueError):
        pass
    return await fn()

log = logging.getLogger("checkin.web")

PROFILES_DIR = BASE_DIR / "data" / "web_profiles"
configure_browser_path()
BASE_URL = "https://web.telegram.org/k/"

# K 版前端的 class 名会随版本变化，每类元素给多个候选，按序尝试
# （2026-09-27 用已登录会话实测过：sidebar/chatlist-chat/peer-title/bubble/btn-send 均正确）
SEL_COMPOSER = [
    "div[contenteditable='true'].input-message-input",   # 真输入框（页面还有一个 fake 元素要避开）
    "div[contenteditable='true'][data-peer-id]",
]
SEL_SEND = [".btn-send", "button.send"]
SEL_BTN_ROW = [".reply-markup-button", ".btn-reply-markup", ".reply-markup .btn-item"]
SEL_CHAT_LIST = [".sidebar", ".chatlist-container", ".dialog-list"]
SEL_AUTH = [
    ".auth",
    ".login-page",
    "#auth",
    "#auth-pages [class*='qrContainer']",
    "#auth-pages .page-signQR",
    "#auth-pages .page-sign",
    "#auth-pages .page-password",
    "#auth-pages .input-field-phone",
    "#auth-pages input[type='password']",
]
SEL_SEARCH = ["input.input-search-input", ".sidebar-search-input",
              "input[placeholder*='搜索']", "input[placeholder*='Search']"]


class TopicSelectionError(RuntimeError):
    """An ambiguous destination must stop navigation instead of trying other routes."""


class AccountFrozenError(RuntimeError):
    """Account-wide restriction (such as a frozen account) must halt remaining sends."""


class ChatRestrictedError(RuntimeError):
    """Per-chat restriction prevents composing or sending messages."""


class WebEngine:
    def __init__(self, acc, cfg):
        self.acc = acc if isinstance(acc, dict) else {"name": str(acc)}
        self.name = acc["name"]
        self.cfg = cfg
        self.profile = PROFILES_DIR / safe_name(self.name)
        self.headless = bool(cfg.get("web_headless", False)) or not visible_browser_available()
        self.send_started_at = None
        self.send_started_monotonic = None
        self.before_send = None
        self._media_preview = None
        self._media_upload_started = False
        self._media_dispatch_attempted = False
        self.pw = None
        self.browser = None
        self.page = None
        # 本会话内「我发出去的消息」的 data-mid 登记表：bot 气泡上的
        # data-reply-to-mid 与其中之一相等 = 这条回复明确是回给我的，
        # 群里别人发同样签到词得到的结果不再混进判定池
        self.last_sent_mids = set()
        self._mids_chat = None
        self._expected_peer = None
        self._expected_topic = None
        self._expected_topic_id = None
        self._configured_topic_id = None
        self._topic_ids = {}
        self.last_topic_selection = None
        self.last_draft_warning = None
        self._cutting_draft = False
        self._automation_text = None
        self._dispatch_attempted = False
        self._capture_by_chat = {}
        self._sent_by_chat = {}
        self._resolved_peers = {}
        self._jumped_button_slice = False
        self.last_replied = []
        self.last_evidence = []
        self._active_mids = None
        self._profile_lock = None
        self._login_verified = False
        self._require_composer = True
        self._self_peer = None
        self._self_peer_checked_at = None
        self._last_send_confirmed_by_reply = False
        self._last_button_mid = None
        self._last_button_initial_text = None
        self._last_button_initial_buttons = None
        self._preflight_proxy = None
        self._preflight_proxy_set = False

    # ---------- 基础 ----------

    async def launch(self):
        self._profile_lock = FileLock(account_lock_path(PROFILES_DIR.parent.parent, safe_name(self.name)))
        self._profile_lock.acquire()
        try:
            self.profile.mkdir(parents=True, exist_ok=True)
            try:
                cache = json.loads((self.profile / 'checkin-topics.json').read_text(encoding='utf-8'))
                if isinstance(cache, dict) and all(isinstance(k, str) and isinstance(v, dict)
                    and all(isinstance(t, str) and isinstance(i, str) and i.isdigit() and int(i)>0 for t, i in v.items()) for k, v in cache.items()):
                    self._topic_ids = cache
            except (OSError, ValueError):
                pass  # A disposable navigation hint; never an authority for sending.
            if self._preflight_proxy_set:
                proxy = self._preflight_proxy
            else:
                acc_proxy = str(self.acc.get("web_proxy") or "").strip() if isinstance(self.acc, dict) else ""
                proxy_cfg = {**self.cfg, "web_proxy": acc_proxy} if acc_proxy else self.cfg
                proxy = await asyncio.to_thread(resolve_proxy, proxy_cfg)
            self.pw = await async_playwright().start()
            use_lite = False
            try:
                from core.migration import build_chromium_launch_args, is_low_resource_mode
                use_lite = is_low_resource_mode(self.cfg, headless=self.headless)
                args = build_chromium_launch_args(self.cfg, headless=self.headless, low_resource=use_lite)
            except Exception:
                args = ["--disable-blink-features=AutomationControlled"]
                if self.headless:
                    args.extend(["--disable-dev-shm-usage", "--no-first-run", "--no-default-browser-check", "--disable-gpu"])
            viewport = {"width": 1120, "height": 720} if (self.headless and use_lite) else {"width": 1280, "height": 800}
            if proxy is None:
                acc_raw_p = str(self.acc.get("web_proxy") or "").strip().lower() if isinstance(self.acc, dict) else ""
                cfg_raw_p = str(self.cfg.get("web_proxy") or "").strip().lower() if isinstance(self.cfg, dict) else ""
                if (acc_raw_p or cfg_raw_p) in ("direct", "none") and "--no-proxy-server" not in args:
                    args = [*args, "--no-proxy-server"]
            options = {"headless": self.headless, "proxy": proxy,
                       "viewport": viewport,
                       "args": args}
            if use_lite:
                try:
                    import inspect as _insp
                    if "reduced_motion" in _insp.signature(self.pw.chromium.launch_persistent_context).parameters:
                        options["reduced_motion"] = "reduce"
                except Exception:
                    pass
            channel = self.cfg.get("web_browser_channel")
            try:
                from core.migration import resolve_chromium_launch_options
                options.update(
                    resolve_chromium_launch_options(
                        self.pw,
                        headless=self.headless,
                        channel=channel,
                        base_dir=PROFILES_DIR.parent.parent,
                    )
                )
            except Exception:
                if channel:
                    options["channel"] = channel
            try:
                self.browser = await self.pw.chromium.launch_persistent_context(str(self.profile), **options)
            except Exception as launch_err:
                if "channel" in options:
                    log.warning('[%s] 无法使用浏览器渠道 %s（%s），自动回退至内置 Playwright Chromium', self.name, channel, launch_err)
                    fallback_options = {k: v for k, v in options.items() if k != "channel"}
                    try:
                        from core.migration import resolve_chromium_launch_options
                        fallback_options.update(
                            resolve_chromium_launch_options(
                                self.pw,
                                headless=self.headless,
                                channel=None,
                                base_dir=PROFILES_DIR.parent.parent,
                            )
                        )
                    except Exception:
                        pass
                    self.browser = await self.pw.chromium.launch_persistent_context(str(self.profile), **fallback_options)
                else:
                    raise
            pages = list(getattr(self.browser, "pages", ()) or ())
            if pages:
                self.page = pages[0]
                for extra_page in pages[1:]:
                    try:
                        await extra_page.close()
                    except Exception:
                        pass
            else:
                self.page = await self.browser.new_page()
            await self._restore_migrated_session()
            log.info('[%s] 浏览器已启动：%s', self.name, '后台运行' if self.headless else '显示签到过程')
            if not self.headless:
                await self.page.bring_to_front()
            return self
        except BaseException:
            await self.close()
            raise

    def _session_file(self):
        return self.profile.parent / f"{self.profile.name}.session.json"

    def _session_backup_file(self):
        return self.profile.parent / f"{self.profile.name}.session.applied.bak"

    def _cleanup_staged_session_files(self):
        for p in (self._session_file(), self._session_backup_file()):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass

    async def _restore_migrated_session(self):
        """Inject migrated localStorage session offline and retain a verified backup until login is confirmed."""
        session_file = self.profile.parent / f"{self.profile.name}.session.json"
        backup_file = self._session_backup_file()
        source_file = None
        if session_file.is_file() and not session_file.is_symlink():
            source_file = session_file
        elif (
            not session_file.exists()
            and not self.marker().is_file()
            and backup_file.is_file()
            and not backup_file.is_symlink()
        ):
            source_file = backup_file
        if source_file is None:
            return
        if not (hasattr(self.browser, "route") and hasattr(self.page, "evaluate") and hasattr(self.page, "goto")):
            return
        try:
            payload = json.loads(source_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as err:
            log.warning('[%s] 无法读取待恢复的迁移会话文件：%s', self.name, err)
            return
        if not isinstance(payload, dict):
            source_file.unlink(missing_ok=True)
            return
        if source_file == backup_file and int(payload.get("restore_attempts") or 0) >= 2:
            backup_file.unlink(missing_ok=True)
            return
        storage = payload.get("local_storage")
        if not isinstance(storage, dict) or not storage:
            session_file.unlink(missing_ok=True)
            backup_file.unlink(missing_ok=True)
            return

        async def _offline_route(route):
            if route.request.url.startswith("https://web.telegram.org/"):
                await route.fulfill(
                    status=200,
                    content_type="text/html; charset=utf-8",
                    body="<!doctype html><meta charset='utf-8'><title>offline-restore</title>",
                )
            else:
                await route.abort()

        route_installed = False
        try:
            await self.browser.route("**/*", _offline_route)
            route_installed = True
            await self.page.goto(BASE_URL, wait_until="domcontentloaded", timeout=15000)
            injected = await self.page.evaluate(
                f"""(entries) => {{
                    const hasTelegramAuth = {_HAS_TELEGRAM_AUTH_JS};
                    const hasFreshAuth = hasTelegramAuth(entries);
                    if (!hasFreshAuth && hasTelegramAuth(window.localStorage)) {{
                        return false;
                    }}
                    if (hasFreshAuth) {{
                        window.localStorage.clear();
                    }}
                    for (const [k, v] of Object.entries(entries || {{}})) {{
                        if (typeof k === 'string' && typeof v === 'string') {{
                            window.localStorage.setItem(k, v);
                        }}
                    }}
                    return true;
                }}""",
                storage,
            )
            await asyncio.sleep(0.3)
            try:
                await self.page.goto("about:blank", wait_until="domcontentloaded", timeout=5000)
            except Exception:
                pass
            if injected and has_telegram_auth_storage(storage):
                try:
                    self.marker().write_text("ok", encoding="utf-8")
                except OSError:
                    pass
            next_bak = {**payload, "restore_attempts": int(payload.get("restore_attempts") or 0) + 1}
            atomic_write(backup_file, json.dumps(next_bak, ensure_ascii=False))
            if os.name != "nt":
                try:
                    backup_file.chmod(0o600)
                except OSError:
                    pass
            if source_file == session_file:
                session_file.unlink(missing_ok=True)
            log.info(
                '[%s] 已从迁移数据包离线恢复 Telegram 登录会话（%d 项存储键%s）',
                self.name,
                len(storage),
                ' · 重试恢复' if source_file == backup_file else '',
            )
        except Exception as err:
            log.warning('[%s] 离线恢复迁移会话未完成（保留原文件以便重试）：%s', self.name, err)
        finally:
            if route_installed and hasattr(self.browser, "unroute"):
                try:
                    await self.browser.unroute("**/*", _offline_route)
                except Exception:
                    pass

    def _force_kill_browser_processes(self, browser=None, pw=None):
        """Force-terminate hung Chromium process tree belonging strictly to this profile."""
        killed = False
        proc = getattr(browser, "process", None) if browser is not None else None
        if proc is not None:
            for fn_name in ("terminate", "kill"):
                try:
                    getattr(proc, fn_name)()
                    killed = True
                except Exception:
                    pass
        if not killed and os.name == "nt" and getattr(self, "profile", None) is not None:
            try:
                prof_str = str(self.profile.resolve())
                if prof_str:
                    # 仅按当前账号精确 --user-data-dir 匹配 Chromium 进程树，绝不波及其他账号
                    ps_cmd = (
                        "$p = $env:TG_KILL_PROF; "
                        "Get-CimInstance Win32_Process | Where-Object { "
                        "$_.Name -match 'chrome|chromium|headless_shell' -and $_.CommandLine -and $_.CommandLine.Contains($p) "
                        "} | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
                    )
                    env = {**os.environ, "TG_KILL_PROF": prof_str}
                    subprocess.run(
                        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                        env=env,
                        timeout=6,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
                    )
                    killed = True
            except Exception:
                pass
        if not killed and pw is not None:
            try:
                impl = getattr(pw, "_impl_obj", None)
                t_proc = getattr(getattr(getattr(impl, "_connection", None), "_transport", None), "_proc", None)
                if t_proc is not None and getattr(t_proc, "returncode", None) is None:
                    t_proc.kill()
            except Exception:
                pass

    async def close(self):
        async def _teardown():
            timed_out = False
            browser = None
            pw = None
            try:
                await self._disarm_in_capture()
            except Exception:
                pass
            try:
                if self.browser:
                    browser, self.browser = self.browser, None
                    try:
                        await asyncio.wait_for(browser.close(), timeout=15)
                    except Exception:
                        timed_out = True
                        self._force_kill_browser_processes(browser=browser, pw=self.pw)
            finally:
                try:
                    if self.pw:
                        pw, self.pw = self.pw, None
                        try:
                            await asyncio.wait_for(pw.stop(), timeout=10)
                        except Exception:
                            if not timed_out:
                                self._force_kill_browser_processes(browser=browser, pw=pw)
                finally:
                    self.page = None
                    if self._profile_lock:
                        self._profile_lock.release()
                        self._profile_lock = None
        task = asyncio.create_task(_teardown())
        cancelled = False
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled = True
        if cancelled:
            raise asyncio.CancelledError()

    def marker(self):
        return self.profile.parent / (self.profile.name + ".loggedin")

    async def _first(self, selectors, timeout=15000):
        """All candidates share one deadline; cached hidden nodes never mask visible ones."""
        deadline = time.monotonic() + timeout / 1000
        while time.monotonic() < deadline:
            for selector in selectors:
                matches = self.page.locator(selector)
                for index in range(min(await matches.count(), 20)):
                    match = matches.nth(index)
                    if await match.is_visible():
                        return match
            await asyncio.sleep(min(.1, max(0, deadline-time.monotonic())))
        raise RuntimeError(f"页面元素没找到（{selectors[0]} 等）")

    async def _locate_active_composer(self, timeout=15000):
        """优先锚定当前已核对 peer 对应 .chat.active 内的可见输入框，避免切群动画或叠加视图串群。"""
        peer = str(self._expected_peer) if self._expected_peer is not None else ""
        if peer and self.page is not None and hasattr(self.page, "locator"):
            anchored = [
                f'.chat.active:has(.peer-title[data-peer-id="{peer}"]) div[contenteditable="true"].input-message-input',
                f'.chat.active div[contenteditable="true"][data-peer-id="{peer}"]',
                f'div[contenteditable="true"][data-peer-id="{peer}"]',
            ]
            try:
                has_active_shell = False
                if hasattr(self.page, "evaluate"):
                    has_active_shell = bool(await self.page.evaluate(
                        "() => [...document.querySelectorAll('.chat.active')].some(c => typeof c.checkVisibility !== 'function' || c.checkVisibility())"
                    ))
                if has_active_shell:
                    return await self._first(anchored, timeout=timeout)
                # 无 .chat.active 外壳时（如简化 DOM/单测）优先尝试按 data-peer-id 匹配，否则回落 SEL_COMPOSER
                for sel in anchored:
                    matches = self.page.locator(sel)
                    for idx in range(min(await matches.count(), 10)):
                        cand = matches.nth(idx)
                        if await cand.is_visible():
                            return cand
            except Exception:
                pass
        return await self._first(SEL_COMPOSER, timeout=timeout)

    # ---------- 登录 ----------

    _AUTH_STATE_JS = f"""() => {{
        const hasTelegramAuth = {_HAS_TELEGRAM_AUTH_JS};
        let hasUserAuth = false;
        try {{
            hasUserAuth = hasTelegramAuth(window.localStorage);
        }} catch {{}}
        const vw = window.innerWidth || document.documentElement?.clientWidth || 1280;
        const vh = window.innerHeight || document.documentElement?.clientHeight || 800;
        const styleHidden = (el) => {{
            let cur = el;
            while (cur && cur.nodeType === 1) {{
                const cs = window.getComputedStyle ? window.getComputedStyle(cur) : null;
                if (cs) {{
                    if (cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse') return true;
                    const op = parseFloat(cs.opacity);
                    if (!Number.isNaN(op) && op <= 0.05) return true;
                }}
                if (cur === document.body) break;
                cur = cur.parentElement;
            }}
            return false;
        }};
        const visBox = (el, minW = 2, minH = 2) => {{
            if (!el) return false;
            if (typeof el.checkVisibility === 'function') {{
                try {{
                    if (!el.checkVisibility({{checkOpacity: true, checkVisibilityCSS: true}})) return false;
                }} catch {{
                    if (!el.checkVisibility()) return false;
                }}
            }}
            if (styleHidden(el)) return false;
            const r = el.getBoundingClientRect ? el.getBoundingClientRect() : {{width: 0, height: 0, left: 0, right: 0, top: 0, bottom: 0}};
            if (r.width < minW || r.height < minH) return false;
            return r.bottom > 0 && r.top < vh && r.right > 0 && r.left < vw;
        }};
        const authSelectors = [
            '.auth',
            '.login-page',
            '#auth',
            '#auth-pages [class*="qrContainer"]',
            '#auth-pages .page-signQR',
            '#auth-pages .page-sign',
            '#auth-pages .page-password',
            '#auth-pages .input-field-phone',
            '#auth-pages input[type="password"]',
        ];
        const realAuthFormVisible = authSelectors.some(sel =>
            [...document.querySelectorAll(sel)].some(el => visBox(el, 2, 2))
        );
        const realChatSelectors = [
            '.chatlist-chat[data-peer-id]',
            '.bubbles .bubble[data-mid]',
            '#column-left .input-search-input',
            '#column-left ul.chatlist',
        ];
        const hasRealChatContent = realChatSelectors.some(sel =>
            [...document.querySelectorAll(sel)].some(el => !el.closest('#auth-pages, .auth, .login-page, #auth') && visBox(el, 1, 1))
        );
        const shellSelectors = [
            '.sidebar',
            '.chatlist-container',
            '.dialog-list',
        ];
        const hasChatShell = shellSelectors.some(sel =>
            [...document.querySelectorAll(sel)].some(el => !el.closest('#auth-pages, .auth, .login-page, #auth') && visBox(el, 1, 1))
        );
        const hasRealAuthForm = !hasRealChatContent && realAuthFormVisible;
        const hasChatUi = hasRealChatContent || (!hasRealAuthForm && hasChatShell);
        return {{
            has_user_auth: hasUserAuth,
            has_chat_ui: hasChatUi,
            has_real_auth_form: hasRealAuthForm,
            has_real_chat_content: hasRealChatContent,
        }};
    }}"""

    async def _page_auth_state(self):
        if not self.page or not hasattr(self.page, 'evaluate'):
            return None
        try:
            res = await self.page.evaluate(self._AUTH_STATE_JS)
        except Exception:
            return None
        if isinstance(res, dict) and 'has_real_auth_form' in res and 'has_chat_ui' in res:
            return {
                'has_user_auth': bool(res.get('has_user_auth')),
                'has_chat_ui': bool(res.get('has_chat_ui')),
                'has_real_auth_form': bool(res.get('has_real_auth_form')),
                'has_real_chat_content': bool(res.get('has_real_chat_content', res.get('has_chat_ui'))),
            }
        return None

    async def _looks_logged_in_now(self):
        """登录判定：无真实登录表单且主聊天界面可见。"""
        state = await self._page_auth_state()
        if state is not None:
            return bool(state['has_chat_ui'] and not state['has_real_auth_form'])
        for selector in SEL_AUTH:
            if await self._visible([selector]):
                return False
        for sel in SEL_CHAT_LIST:
            try:
                if await self.page.locator(sel).first.is_visible():
                    return True
            except Exception:
                continue
        return False

    async def ensure_web_k(self):
        """若网页漂移到非 K 版路径（/a/、/z/），自动写回 kz_version=K 并切回 Web K。"""
        page = getattr(self, 'page', None)
        if page is None:
            return False
        cur_url = str(getattr(page, 'url', '') or '')
        low_url = cur_url.lower()
        if 'web.telegram.org/' in low_url and not low_url.startswith(BASE_URL):
            if '/a/' in low_url or low_url.rstrip('/').endswith('/a') or '/z/' in low_url or low_url.rstrip('/').endswith('/z'):
                log.info('[%s] 检测到网页版跳转至非 K 版路径（%s），自动切回 Web K', self.name, cur_url)
                if hasattr(page, 'evaluate'):
                    try:
                        await page.evaluate("() => { try { localStorage.setItem('kz_version', 'K'); } catch {} }")
                    except Exception:
                        pass
                try:
                    await page.goto(BASE_URL, wait_until="domcontentloaded", timeout=15000)
                except Exception as err:
                    log.warning('[%s] 自动切回 Web K 失败：%s', self.name, err)
                    return False
                return True
        return False

    async def is_logged_in(self, allow_relogin=False):
        for attempt in range(3):
            try:
                await self.page.goto(BASE_URL, wait_until="domcontentloaded", timeout=15000)
                break
            except Exception as error:
                err_txt = str(error)
                if any(code in err_txt for code in (
                    'ERR_PROXY_CONNECTION_FAILED', 'ERR_TUNNEL_CONNECTION_FAILED', 'ERR_SOCKS_CONNECTION_FAILED',
                )):
                    raise RuntimeError(
                        f"代理连接失败，无法打开 web.telegram.org：{error}\n"
                        "请检查本地 VPN/代理节点连接及隧道支持；浏览器尚未进入会话，本次未发送。"
                    ) from error
                transient = any(code in err_txt for code in (
                    'ERR_CONNECTION_CLOSED', 'ERR_CONNECTION_RESET', 'ERR_TIMED_OUT',
                    'ERR_NETWORK_CHANGED', 'ERR_SSL_PROTOCOL_ERROR', 'ERR_EMPTY_RESPONSE',
                    'ERR_HTTP2_PROTOCOL_ERROR', 'ERR_CONNECTION_ABORTED', 'Timeout',
                ))
                if not transient or attempt == 2:
                    raise RuntimeError(f"打不开 web.telegram.org：{error}\n"
                                       "请检查网络及已配置的代理；浏览器尚未进入会话，本次未发送。") from error
                log.warning('[%s] Telegram 连接暂时中断，重试打开网页（%d/2）', self.name, attempt + 1)
                await asyncio.sleep(.5 * (attempt + 1))

        web_version_corrections = 1 if await self.ensure_web_k() else 0
        deadline = time.monotonic() + 35
        auth_hits = 0
        auth_seen_since = None
        saw_login_form = False
        reloaded_for_auth = False
        last_has_user_auth = False
        while time.monotonic() < deadline:
            if web_version_corrections < 3:
                if await self.ensure_web_k():
                    web_version_corrections += 1
                    auth_hits = 0
                    auth_seen_since = None
                    continue
            if await self._looks_logged_in_now():
                confirmed_chat_content = True
                if hasattr(self.page, 'wait_for_function'):
                    try:
                        await self.page.wait_for_function(
                            "() => !!document.querySelector('.chatlist-chat[data-peer-id], .bubbles .bubble[data-mid]')",
                            timeout=3000,
                        )
                    except Exception:
                        confirmed_chat_content = False
                        auth_after = await self._page_auth_state()
                        if auth_after is not None and (
                            auth_after['has_real_auth_form']
                            or (not auth_after.get('has_real_chat_content') and not auth_after.get('has_user_auth'))
                        ):
                            await asyncio.sleep(0.3)
                            continue
                        if auth_after is not None and auth_after.get('has_user_auth') and not auth_after.get('has_real_chat_content'):
                            try:
                                await self.page.wait_for_function(
                                    "() => !!document.querySelector('.chatlist-chat[data-peer-id], .bubbles .bubble[data-mid]')",
                                    timeout=5000,
                                )
                                confirmed_chat_content = True
                            except Exception:
                                confirmed_chat_content = False
                        elif auth_after is not None and auth_after.get('has_real_chat_content'):
                            confirmed_chat_content = True
                if self.profile.exists():
                    try:
                        self.marker().write_text("ok", encoding="utf-8")
                    except OSError:
                        pass
                if confirmed_chat_content:
                    try:
                        self._session_backup_file().unlink(missing_ok=True)
                    except OSError:
                        pass
                if self.profile.exists() and self._self_peer is None and hasattr(self.page, 'evaluate'):
                    try:
                        raw_ls = await self.page.evaluate(self._EXTRACT_SELF_UID_JS)
                        ls_uid, ls_src = extract_uid_from_local_storage(raw_ls)
                        if ls_uid:
                            self._self_peer = ls_uid
                            write_account_uid_cache(self.name, ls_uid, source=ls_src, profiles_dir=self.profile.parent)
                    except Exception:
                        pass
                return True
            auth_state = await self._page_auth_state()
            if auth_state is not None:
                auth_visible = bool(auth_state['has_real_auth_form'])
                has_user_auth = bool(auth_state['has_user_auth'])
            else:
                auth_visible = bool(hasattr(self.page, 'locator') and await self._visible(SEL_AUTH))
                has_user_auth = False
            last_has_user_auth = has_user_auth
            if auth_visible:
                now_m = time.monotonic()
                if auth_seen_since is None:
                    auth_seen_since = now_m
                auth_hits += 1
                if has_user_auth:
                    # 存在本地凭证时可能处于版本升级或会话恢复过渡期：先自动重载复核一次，再也绝不盲删标记
                    if (now_m - auth_seen_since) >= 10.0 and auth_hits >= 4:
                        if not reloaded_for_auth:
                            reloaded_for_auth = True
                            log.warning('[%s] 检测到本地登录凭证仍存在但页面停留在登录页，正在刷新页面复核', self.name)
                            try:
                                if hasattr(self.page, 'reload'):
                                    await self.page.reload(wait_until="domcontentloaded", timeout=15000)
                                else:
                                    await self.page.goto(BASE_URL, wait_until="domcontentloaded", timeout=15000)
                            except Exception as reload_err:
                                log.debug('[%s] 刷新复核网页异常（继续观察状态）：%s', self.name, reload_err)
                            auth_hits = 0
                            auth_seen_since = None
                            deadline = max(deadline, time.monotonic() + 15.0)
                            continue
                        if allow_relogin:
                            saw_login_form = True
                            break
                        raise RuntimeError(
                            "本地 Telegram 登录凭证仍存在，但网页版未能完成会话同步（可能是代理未转发 WebSocket、页面版本刚切换或网络缓慢）；"
                            "已保留既有登录态，本次未发送，请检查代理节点或稍后重试"
                        )
                elif auth_hits >= 4:
                    saw_login_form = True
                    break
            else:
                auth_hits = 0
                auth_seen_since = None
            await asyncio.sleep(.25)
        if not saw_login_form:
            if last_has_user_auth and allow_relogin:
                saw_login_form = True
            elif last_has_user_auth:
                raise RuntimeError(
                    "本地 Telegram 登录凭证仍存在，但网页版会话同步超时；"
                    "已保留既有登录态，本次未发送，请检查代理节点或稍后重试"
                )
            else:
                raise RuntimeError(
                    "Telegram 网页版加载超时，未能确认登录态；请检查网络或代理（已保留既有登录标记，本次未发送）"
                )
        self.marker().unlink(missing_ok=True)
        clear_account_uid_cache(self.name, profiles_dir=self.profile.parent)
        bak_file = self._session_backup_file()
        if bak_file.is_file():
            try:
                bak_data = json.loads(bak_file.read_text(encoding="utf-8"))
                if not isinstance(bak_data, dict) or int(bak_data.get("restore_attempts") or 0) >= 2:
                    bak_file.unlink(missing_ok=True)
            except (OSError, ValueError):
                bak_file.unlink(missing_ok=True)
        return False

    async def preflight_network(self):
        """Verify proxy and Telegram Web connectivity before launching Chromium."""
        if isinstance(self.cfg, dict) and (self.cfg.get("_skip_proxy_preflight") or self.cfg.get("skip_proxy_preflight")):
            return None
        if self._preflight_proxy_set:
            return self._preflight_proxy
        pf = await asyncio.to_thread(verify_telegram_connectivity, self.cfg, account=self.acc)
        if not pf.get("ok"):
            raise ProxyConnectivityError(pf.get("error") or "网络代理预检未通过", detail=pf)
        self._preflight_proxy = pf.get("proxy")
        self._preflight_proxy_set = True
        if pf.get("tls_warning"):
            log.warning("[%s] %s", self.name, pf.get("tls_warning"))
        if pf.get("fallback_from_direct"):
            log.warning("[%s] %s；建议在设置中清空 web_proxy 恢复自动代理探测", self.name, pf.get("via"))
        else:
            log.info("[%s] 网络代理预检通过：%s（%s ms）", self.name, pf.get("via"), pf.get("latency_ms"))
        return self._preflight_proxy

    async def login_interactive(self):
        """打开可见浏览器等用户扫码，登录成功自动检测并保存标记（无需按回车）。"""
        if not visible_browser_available():
            raise RuntimeError('当前服务器没有可视桌面，请通过桌面或 X11 转发完成首次扫码登录')
        if type(self) is WebEngine:
            await self.preflight_network()
        self.headless = False
        await self.launch()
        try:
            if await _call_is_logged_in(self, allow_relogin=True):
                print("✅ 该账号已是登录状态，无需扫码")
                self.marker().write_text("ok", encoding="utf-8")
                self._cleanup_staged_session_files()
                try:
                    await self.resolve_self_user_id(persist=True, retries=2)
                except Exception:
                    pass
                return True
            print("请在打开的浏览器窗口中扫码登录（Settings → Devices → Link Desktop Device）")
            print("登录成功后这里会自动检测到，无需任何按键（最长等 5 分钟）……")
            deadline = time.monotonic() + 300
            while time.monotonic() < deadline:
                await asyncio.sleep(4)
                try:
                    if await self._looks_logged_in_now():
                        try:
                            await self.page.wait_for_function(
                                f"() => {{ const hasTelegramAuth = {_HAS_TELEGRAM_AUTH_JS}; return Boolean(document.querySelector('.chatlist-chat[data-peer-id]') && hasTelegramAuth(window.localStorage)); }}",
                                timeout=5000,
                            )
                        except Exception:
                            pass
                        await asyncio.sleep(1.2)
                        self.marker().write_text("ok", encoding="utf-8")
                        self._cleanup_staged_session_files()
                        try:
                            await self.resolve_self_user_id(persist=True, retries=2)
                        except Exception:
                            pass
                        print("✅ 登录成功，会话已保存，浏览器窗口将自动关闭")
                        return True
                except Exception:
                    pass  # 页面跳转瞬间可能读不到，下一轮再查
            print("⚠ 等待超时。如果你其实已经扫码成功，重新运行本命令即可自动确认")
            return False
        finally:
            await self.close()

    async def ensure_login(self):
        if self._login_verified and await self._looks_logged_in_now():
            return True
        if not await self.is_logged_in():
            self.marker().unlink(missing_ok=True)
            clear_account_uid_cache(self.name, profiles_dir=self.profile.parent)
            raise LoginRequiredError("网页版未登录（运行 python web_engine.py login 账号名 扫码）")
        self._login_verified = True
        if self._self_peer is None:
            try:
                await self.resolve_self_user_id(persist=True, retries=1)
            except Exception:
                pass
        return True

    # ---------- 签到动作 ----------

    _CHAT_VIEW_JS = r"""(options = {}) => {
            options ||= {};
            const clean = v => String(v || '').replace(/[\uE000-\uF8FF\u200b-\u200f\uFEFF]/g, '').replace(/\s+/g, ' ').trim();
            const activeChats = [...document.querySelectorAll('.chat.active')].filter(c => c.checkVisibility());
            const root = [...activeChats].reverse().find(c => c.querySelector('.chat-info .peer-title')?.checkVisibility()) || activeChats[activeChats.length - 1] || document;
            const visible = el => el && el.checkVisibility() && !el.closest('.pinned-message, .pinned-container, .reply, .bubbles, .chatlist-container, ul.chatlist, .sidebar-right, .topics-slider');
            const infoTitles = [...root.querySelectorAll('.chat-info .peer-title, .topbar .chat-info .peer-title')].filter(visible);
            const titles = infoTitles.length ? infoTitles : [...root.querySelectorAll('.topbar .peer-title')].filter(visible);
            const title = titles.find(el => el.hasAttribute('data-thread-id')) || titles.find(el => el.getAttribute('data-peer-id')) || titles[0];
            const inputs = [...root.querySelectorAll('[contenteditable="true"][data-peer-id]')].filter(visible);
            const composer = inputs[0];
            const pid = title?.getAttribute('data-peer-id') || composer?.getAttribute('data-peer-id');
            const inputPid = composer && composer.getAttribute('data-peer-id');
            const thread = title?.getAttribute('data-thread-id');
            const inputThread = composer?.getAttribute('data-thread-id');
            const normThread = v => (v && v !== '0') ? v : null;
            const info = !title ? {} : {pid: inputPid && inputPid !== pid ? null : pid,
                title: clean(title.textContent), username: title.getAttribute('data-username') || '',
                composer_peer: inputPid, topic_id: normThread(thread), composer_topic_id: normThread(inputThread)};
            if (normThread(inputThread) && normThread(thread) !== normThread(inputThread)) info.pid = null;
            if (!options.peer) return info;
            const wantTitle = clean(options.title);
            const rows = [];
            for (const pane of document.querySelectorAll('.topics-slider .topics-container')) {
                if (!pane.checkVisibility()) continue;
                const header = pane.querySelector('.sidebar-header__title .peer-title[data-peer-id], .sidebar-header .peer-title[data-peer-id]');
                if (header?.getAttribute('data-peer-id') !== options.peer) continue;
                for (const row of pane.querySelectorAll('a[data-peer-id][data-thread-id]')) {
                    if (!row.checkVisibility() || row.getAttribute('data-peer-id') !== options.peer) continue;
                    if (row.getAttribute('data-thread-id') === '0') continue;
                    const name = clean(row.querySelector('.row-title .peer-title')?.textContent);
                    if (name === wantTitle) rows.push(row);
                }
            }
            const matches = [...new Set(rows.map(row => row.getAttribute('data-thread-id')))];
            return {info, matches};
    }"""

    async def opened_chat_info(self):
        """Visible peer, composer and topic ID; cached headers never establish identity."""
        return await self.page.evaluate(self._CHAT_VIEW_JS)

    async def _opened_peer(self):
        return (await self.opened_chat_info()).get("pid")

    async def _has_open_topic_pane(self, peer):
        try:
            return await self.page.evaluate(r"""peer => [...document.querySelectorAll('.topics-slider .topics-container')].some(pane => {
                if (!pane.checkVisibility()) return false;
                const r = pane.getBoundingClientRect();
                if (!r.width || !r.height) return false;
                const header = pane.querySelector('.sidebar-header__title .peer-title[data-peer-id], .sidebar-header .peer-title[data-peer-id]');
                return header?.getAttribute('data-peer-id') === String(peer);
            })""", str(peer))
        except Exception:
            return False

    async def _wait_opened(self, ref, timeout=6):
        ref = str(ref).strip().lstrip("#")
        expected = ref if _is_int_peer(ref) else (self._expected_peer or self._resolved_peers.get(ref.lower()))
        if not expected:
            return False
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if str(await self._opened_peer()) == str(expected):
                return True
            await asyncio.sleep(min(.15, max(0, deadline - time.monotonic())))
        return False

    async def assert_destination(self, require_composer=None):
        need_comp = self._require_composer if require_composer is None else bool(require_composer)
        info = await self.opened_chat_info()
        actual = info.get('pid')
        self._last_actual_peer = actual
        def _fail_dest(msg):
            err = RuntimeError(msg)
            err.sent = False
            err.uncertain = False
            raise err
        if not self._expected_peer or str(actual) != str(self._expected_peer):
            _fail_dest(f"目标会话核对失败：配置 {self._expected_peer or self._mids_chat}，当前 {actual or '无'}；未发送")
        if self._expected_topic:
            actual_topic = clean_title(info.get('title', ''))
            expected_topic = clean_title(self._expected_topic) or str(self._expected_topic).strip()
            if actual_topic != expected_topic:
                _fail_dest(f"话题核对失败：配置「{self._expected_topic}」，当前「{info.get('title', '')}」；未发送")
            composer_peer = info.get('composer_peer')
            if not self._expected_topic_id or info.get('topic_id') != self._expected_topic_id or ((need_comp or composer_peer is not None) and composer_peer != str(self._expected_peer)):
                _fail_dest(f"话题 ID 核对失败：配置 {self._expected_topic_id or '未解析'}，当前 {info.get('topic_id') or '无'}；未发送")
        elif info.get('topic_id'):
            _fail_dest(f"话题核对失败：当前规则未指定话题，但页面仍停留在话题 {info.get('topic_id')}；未发送")
        return actual

    _SCROLL_FIND_JS = r"""(ref) => {
        const refN = ref.toLowerCase();
        const uls = [...document.querySelectorAll('ul.chatlist')];
        let target = null, bestH = 0;
        for (const ul of uls) {
            const tab = ul.closest('.tabs-tab');
            const active = !tab || tab.className.includes('active');
            const r = ul.getBoundingClientRect();
            if (ul.checkVisibility() && !ul.closest('.topics-slider') && r.height > 0 && active && r.height > bestH) { target = ul; bestH = r.height; }
        }
        if (!target) return {found: false, moved: false};
        for (const it of target.querySelectorAll('.chatlist-chat')) {
            const pid = (it.getAttribute('data-peer-id') || '').toLowerCase();
            const href = (it.getAttribute('href') || '').replace(/^#/, '').toLowerCase();
            if (refN === pid || refN === href) {
                it.scrollIntoView({block: 'center'});
                return {found: true, moved: false};
            }
        }
        let sc = target;
        while (sc && !(sc.classList && sc.classList.contains('scrollable-y')))
            sc = sc.parentElement;
        if (sc) {
            const before = sc.scrollTop;
            sc.scrollTop = Math.min(sc.scrollTop + sc.clientHeight * 0.8, sc.scrollHeight);
            return {found: false, moved: sc.scrollTop !== before};
        }
        return {found: false, moved: false};
    }"""

    _SCROLL_TOP_JS = r"""() => {
        const uls = [...document.querySelectorAll('ul.chatlist')];
        for (const ul of uls) {
            const r = ul.getBoundingClientRect();
            if (r.height > 0) {
                let sc = ul;
                while (sc && !(sc.classList && sc.classList.contains('scrollable-y')))
                    sc = sc.parentElement;
                if (sc) sc.scrollTop = 0;
            }
        }
    }"""

    async def _scroll_find(self, ref, deadline):
        """在当前可见面板内滚动查找目标会话（含一次回顶重扫）。

        找到后滚到可见处并返回元素句柄；点击由调用方执行（避免双击）。
        """
        wrapped = False
        rounds = 0
        while time.monotonic() < deadline:
            rounds += 1
            res = await self.page.evaluate(self._SCROLL_FIND_JS, str(ref).strip().lstrip("#"))
            log.debug("scroll_find %s round %d: found=%s moved=%s",
                      ref, rounds, res.get("found"), res.get("moved"))
            if res.get("found"):
                r = str(ref).strip().lstrip("#")
                candidates = self.page.locator(
                    f'.chatlist-chat[data-peer-id="{r}"], '
                    f'.chatlist-chat[href="#{r}"]')
                for index in range(await candidates.count()):
                    item = candidates.nth(index)
                    if await item.is_visible() and not await item.evaluate("el=>!!el.closest('.topics-slider')"):
                        return item
                return None
            if not res.get("moved"):
                if not wrapped:
                    wrapped = True
                    log.debug("scroll_find %s: 到底，回顶重扫", ref)
                    try:
                        await self.page.evaluate(self._SCROLL_TOP_JS)
                        await asyncio.sleep(0.5)
                        continue
                    except Exception:
                        return None
                log.debug("scroll_find %s: 二次到底仍未找到", ref)
                return None
            await asyncio.sleep(0.35)
        log.debug("scroll_find %s: 超时（%d 轮）", ref, rounds)
        return None

    async def _list_folders_raw(self):
        try:
            return await self.page.evaluate("""() => {
                const bars = [...document.querySelectorAll('.folders-tabs-scrollable, .folders-sidebar')];
                const bar = bars.find(el => el.checkVisibility && el.checkVisibility()) || bars[0];
                if (!bar) return [];
                const names = [], seen = [];
                for (const el of bar.querySelectorAll('*')) {
                    let direct = '';
                    for (const n of el.childNodes)
                        if (n.nodeType === 3) direct += n.textContent;
                    direct = direct.trim();
                    if (!direct || direct.length > 16) continue;
                    const name = direct.replace(/\\s*\\d+$/, '').trim();
                    if (!name || seen.includes(name)) continue;
                    seen.push(name);
                    names.push(name);
                }
                return names;
            }""")
        except Exception:
            return []





    async def _open_via_folder(self, chat_ref, folder_name, topic=None):
        """One exact folder, one group row, one topic row; wait only for actual readiness."""
        ref = str(chat_ref).strip().lstrip('#')
        try:
            folder = await self.page.evaluate_handle(r"""name => {
                const items = [...document.querySelectorAll('.menu-horizontal-div-item, .folders-sidebar [data-filter-id], .folders-sidebar .btn-menu-item')].filter(e=>e.checkVisibility());
                const label = el => {
                    const clone = el.cloneNode(true);
                    clone.querySelectorAll('.badge, .badge-unread, .unread-count').forEach(e=>e.remove());
                    return clone.textContent.trim();
                };
                const target = items.find(e=>label(e)===name) || items.find(e=>e.textContent.trim().replace(/\s*\d+$/, '')===name);
                return target || null;
            }""", str(folder_name))
            tab = folder.as_element()
            if tab is None:
                await folder.dispose()
                return False
            try:
                if 'active' not in (await tab.get_attribute('class') or '').split():
                    await tab.click(timeout=2000)
            finally:
                await folder.dispose()
            # Exclude topic rows and hidden virtual-list copies of the same peer.
            pick = r"""options => {
                const rows = [...document.querySelectorAll('.chatlist-chat[data-peer-id]')];
                const row = rows.find(e=>e.getAttribute('data-peer-id')===options.peer && e.checkVisibility() && !e.closest('.topics-slider') &&
                    (!e.closest('.tabs-tab') || e.closest('.tabs-tab').classList.contains('active')));
                if (!row) return false;
                return true;
            }"""
            handle = await self.page.wait_for_function(pick, arg={'peer':ref}, timeout=3500, polling='raf')
            await handle.dispose()
            if topic:
                topic_clean = clean_title(topic) or str(topic).strip()
                state = await self.page.evaluate(self._CHAT_VIEW_JS, {'peer':ref,'title':topic_clean})
                if state['matches']:
                    return await self._enter_topic(str(topic), timeout=5)
            row_handle = await self.page.evaluate_handle(r"""peer => {
                const rows = [...document.querySelectorAll('.chatlist-chat[data-peer-id]')];
                return rows.find(e => e.getAttribute('data-peer-id') === peer && e.checkVisibility() && !e.closest('.topics-slider') &&
                    (!e.closest('.tabs-tab') || e.closest('.tabs-tab').classList.contains('active'))) || null;
            }""", ref)
            try:
                row_el = row_handle.as_element()
                if row_el is not None:
                    await row_el.click(timeout=2500)
                else:
                    row = self.page.locator(f'.chatlist-chat[data-peer-id="{ref}"]:not(.topics-slider *):visible').first
                    await row.click(timeout=2500)
            finally:
                await row_handle.dispose()
            if topic:
                return await self._enter_topic(str(topic), timeout=5)
            return await self._wait_opened(ref, timeout=3)
        except (TopicSelectionError, AccountFrozenError, ChatRestrictedError):
            raise
        except Exception as error:
            log.debug('文件夹直达未完成：%s', error)
            return False

    async def _close_topic_panel(self):
        """Close only the frontmost forum drawer, ignoring cached offscreen panels."""
        target_js = r"""() => [...document.querySelectorAll('.topics-slider .sidebar-close-button')].find(b=>{
            const r=b.getBoundingClientRect(),x=r.left+r.width/2,y=r.top+r.height/2;
            if(!b.checkVisibility()||!r.width||!r.height||x<0||y<0||x>=innerWidth||y>=innerHeight)return false;
            const top=document.elementFromPoint(x,y);return top===b||b.contains(top);
        }) || null"""
        for _ in range(3):
            handle=await self.page.evaluate_handle(target_js)
            button=handle.as_element()
            if button is None:
                await handle.dispose()
                return
            try:
                await button.click(timeout=1200)
            except Exception:
                pass  # The drawer may have removed itself during the click.
            finally:
                await handle.dispose()
            await asyncio.sleep(.15)
        handle=await self.page.evaluate_handle(target_js)
        try:
            if handle.as_element() is not None:
                raise RuntimeError('话题面板仍在切换，未能可靠关闭；未发送')
        finally:
            await handle.dispose()

    async def _close_search_panel(self, clear_input=False):
        """Close the sidebar search overlay so subsequent chat-list lookups see normal rows."""
        try:
            check_js = r"""() => {
                const superEl = document.querySelector('.search-super');
                const searchOpen = !!(superEl && superEl.checkVisibility());
                const listVisible = [...document.querySelectorAll('ul.chatlist')].some(
                    ul => ul.checkVisibility() && !ul.closest('.topics-slider') && !ul.closest('.search-super')
                );
                return searchOpen && !listVisible;
            }"""
            if not await self.page.evaluate(check_js) and not clear_input:
                return
            for _ in range(3):
                handle = await self.page.evaluate_handle(r"""() => {
                    return [...document.querySelectorAll('.sidebar-header .sidebar-close-button, .sidebar-header__btn.sidebar-close-button, .btn-icon.sidebar-close-button')]
                        .find(b => b.checkVisibility() && !b.closest('.topics-slider') && !b.closest('.chat')) || null;
                }""")
                try:
                    btn = handle.as_element()
                    if btn is None:
                        break
                    await btn.click(timeout=1000)
                except Exception:
                    pass
                finally:
                    await handle.dispose()
                await asyncio.sleep(0.1)
                if not await self.page.evaluate(check_js):
                    return
            if clear_input:
                try:
                    box = await self._first(SEL_SEARCH, timeout=400)
                    await box.fill('', timeout=800)
                    await box.press('Escape', timeout=800)
                except Exception:
                    pass
        except Exception:
            pass

    async def _open_by_search(self, name, want_num=None, *, allow_topic_pane=False):
        """Search by title, but select only a visible result with the exact peer ID."""
        if want_num is None:
            return False
        await self._close_topic_panel()
        ref = str(want_num)
        bare = clean_title(name).replace('【', '').replace('】', '').strip()
        primary = bare
        for sep in ('|', '｜', ' - ', '：', ':', '（', '('):
            if sep in primary:
                head = primary.split(sep, 1)[0].strip()
                if len(head) >= 2:
                    primary = head
                    break
        queries = [q for q in dict.fromkeys([primary, bare, bare[-6:]]) if q]
        find_js = r"""ref => {
            const hash = '#' + ref;
            for (const el of document.querySelectorAll('.search-super .row, .search-super a, .chatlist-chat')) {
                if (!el.checkVisibility()) continue;
                if (el.hasAttribute('data-mid') || el.closest('.search-super-content-messages, .topics-slider')) continue;
                if (el.getAttribute('data-peer-id') === ref || el.getAttribute('href') === hash) return el;
            }
            return null;
        }"""
        matched = False
        try:
            for query in queries:
                try:
                    box = await self._first(SEL_SEARCH, timeout=1500)
                    await box.click(timeout=1500)
                    await box.fill('', timeout=1500)
                    short_q = str(query)[:24]
                    await box.type(short_q, delay=25, timeout=max(2500, len(short_q) * 100 + 1000))
                    await box.press('Enter', timeout=1500)
                    deadline = time.monotonic() + 3.5
                    while time.monotonic() < deadline:
                        handle = await self.page.evaluate_handle(find_js, ref)
                        try:
                            row = handle.as_element()
                            if row is not None:
                                await row.click(timeout=1500)
                                wait_end = time.monotonic() + 2.0
                                while time.monotonic() < wait_end:
                                    if str(await self._opened_peer()) == ref or (allow_topic_pane and await self._has_open_topic_pane(ref)):
                                        matched = True
                                        return True
                                    await asyncio.sleep(0.12)
                        finally:
                            await handle.dispose()
                        await asyncio.sleep(.15)
                except Exception as error:
                    log.debug('搜索定位 %s 失败：%s', ref, error)
            return False
        finally:
            await self._close_search_panel(clear_input=not matched)

    def _remember_topic(self, peer, topic, thread):
        previous = self._topic_ids.setdefault(peer, {}).get(topic)
        self._topic_ids[peer][topic] = thread
        self._expected_topic_id = thread
        if previous != thread and self.browser is not None:
            try:
                atomic_write(self.profile / 'checkin-topics.json', json.dumps(self._topic_ids, ensure_ascii=False))
            except OSError as error:
                log.debug('话题导航缓存未保存：%s', error)

    async def _enter_topic(self, topic, timeout=5):
        """Resolve within the exact forum, click once by thread ID, verify live chrome."""
        peer = str(self._expected_peer)
        raw_topic = str(topic).strip()
        topic_norm = clean_title(raw_topic) or raw_topic
        deadline, started = time.monotonic() + timeout, time.monotonic()
        configured = self._configured_topic_id
        peer_cache = self._topic_ids.get(peer, {})
        cached = configured or peer_cache.get(raw_topic) or peer_cache.get(topic_norm)
        options = {'peer':peer,'title':topic_norm,'id':cached,'require_composer':bool(self._require_composer)}
        state_js = """options => {
            const state = (""" + self._CHAT_VIEW_JS + """)(options);
            const info = state.info;
            const compOk = !info.composer_peer || info.composer_peer===options.peer;
            const opened = info.pid===options.peer && compOk && info.title===options.title &&
                info.topic_id && (!options.id || info.topic_id===options.id);
            const pane = [...document.querySelectorAll('.topics-slider .topics-container')].find(p => p.checkVisibility() &&
                p.querySelector('.sidebar-header__title .peer-title[data-peer-id], .sidebar-header .peer-title[data-peer-id]')?.getAttribute('data-peer-id') === options.peer);
            return opened || state.matches.length || pane ? {...state, has_pane: !!pane} : false;
        }"""
        opened_js = """options => {
            const info = (""" + self._CHAT_VIEW_JS + """)();
            const compOk = !info.composer_peer || info.composer_peer===options.peer;
            return info.pid===options.peer && compOk && info.title===options.title &&
                info.topic_id===options.id ? info : false;
        }"""
        scroll_topic_js = r"""({peer, title, configured, reset=false}) => {
            const clean = v => String(v || '').replace(/[\uE000-\uF8FF\u200b-\u200f\uFEFF]/g, '').replace(/\s+/g, ' ').trim();
            const wantTitle = clean(title);
            const pane = [...document.querySelectorAll('.topics-slider .topics-container')].find(p => p.checkVisibility() &&
                p.querySelector('.sidebar-header__title .peer-title[data-peer-id], .sidebar-header .peer-title[data-peer-id]')?.getAttribute('data-peer-id') === peer);
            if (!pane) return null;
            const sc = pane.querySelector('.scrollable-y');
            if (sc && reset) sc.scrollTop = 0;
            const matches = [];
            let totalRows = 0;
            for (const row of pane.querySelectorAll('a[data-peer-id][data-thread-id]')) {
                if (!row.checkVisibility() || row.getAttribute('data-peer-id') !== peer) continue;
                const tid = row.getAttribute('data-thread-id');
                if (!tid || tid === '0') continue;
                totalRows += 1;
                const name = clean(row.querySelector('.row-title .peer-title')?.textContent);
                if (name === wantTitle) matches.push(tid);
            }
            let moved = false;
            if (sc && totalRows > 0 && !(configured && matches.includes(configured))) {
                const before = sc.scrollTop;
                sc.scrollTop += Math.max(120, Math.floor(sc.clientHeight * 0.8));
                moved = sc.scrollTop > before;
            }
            return {matches: [...new Set(matches)], totalRows, moved};
        }"""
        try:
            handle = await self.page.wait_for_function(state_js, arg=options, timeout=max(1,int(timeout*1000)), polling='raf')
            state = await handle.json_value()
            await handle.dispose()
            info = state['info']
            comp_peer = info.get('composer_peer')
            comp_ok = (comp_peer is None or comp_peer == peer)
            if (info.get('pid') == peer and comp_ok and info.get('title') == topic_norm
                    and info.get('topic_id') and (not cached or info['topic_id'] == cached)):
                self._remember_topic(peer, raw_topic, info['topic_id'])
                via = 'already_open'
            else:
                all_matches = list(dict.fromkeys(state.get('matches', [])))
                saw_rows = bool(all_matches)
                # 未指定 topic_id 时也滚动扫描话题列表，防止同名话题藏在首屏之外绕过冲突拦截
                if state.get('has_pane') and (not configured or not all_matches or configured not in all_matches):
                    empty_deadline = min(deadline, time.monotonic() + 2.5)
                    steps = 0
                    stalled_end = 0
                    while time.monotonic() < deadline and steps < 40:
                        scan = await self.page.evaluate(scroll_topic_js, {'peer': peer, 'title': topic_norm, 'configured': configured, 'reset': steps == 0})
                        if not scan:
                            break
                        if scan.get('totalRows', 0) == 0:
                            if time.monotonic() < empty_deadline:
                                await asyncio.sleep(0.1)
                                continue
                            break
                        saw_rows = True
                        for tid in scan['matches']:
                            if tid not in all_matches:
                                all_matches.append(tid)
                        if configured and configured in all_matches:
                            break
                        if not scan['moved']:
                            if configured and stalled_end < 3 and time.monotonic() + 0.12 < deadline:
                                stalled_end += 1
                                steps += 1
                                await asyncio.sleep(0.12)
                                continue
                            break
                        stalled_end = 0
                        steps += 1
                        await asyncio.sleep(0.08)
                if configured:
                    cfg_expanded = _expand_peer_mids(peer, [configured])
                    all_matches = [thread for thread in all_matches if thread in cfg_expanded]
                    if not all_matches and str(info.get('topic_id') or '') not in cfg_expanded:
                        if saw_rows:
                            raise TopicSelectionError('所选话题 ID 已不可用或名称已改变，请在规则中重新选择话题；未发送')
                        return False
                if len(all_matches) > 1:
                    raise TopicSelectionError(f'目标群内存在多个同名话题「{raw_topic}」，已停止选择以避免误发')
                if not all_matches:
                    return False
                thread = all_matches[0]
                # Re-resolve the same identity if Telegram re-renders its virtual list.
                row = self.page.locator(f'.topics-slider .topics-container a[data-peer-id="{peer}"][data-thread-id="{thread}"]:visible').first
                if not await row.count():
                    await self.page.evaluate(scroll_topic_js, {'peer': peer, 'title': topic_norm, 'configured': thread, 'reset': True})
                    steps = 0
                    while time.monotonic() < deadline and steps < 40 and not await row.count():
                        scan = await self.page.evaluate(scroll_topic_js, {'peer': peer, 'title': topic_norm, 'configured': thread, 'reset': False})
                        if not scan or not scan['moved']:
                            break
                        steps += 1
                        await asyncio.sleep(0.08)
                await row.click(timeout=max(1,int((deadline-time.monotonic())*1000)))
                remaining = max(1,int((deadline-time.monotonic())*1000))
                handle = await self.page.wait_for_function(opened_js, arg={**options,'id':thread}, timeout=remaining, polling='raf')
                await handle.dispose()
                self._remember_topic(peer, raw_topic, thread)
                via = 'exact_thread'
            self.last_topic_selection = {'peer':peer,'topic':raw_topic,'topic_id':self._expected_topic_id,
                                         'via':via,'seconds':round(time.monotonic()-started,3)}
            log.info('话题已核对「%s」ID=%s，%.3f 秒', raw_topic, self._expected_topic_id, time.monotonic()-started)
            return True
        except TopicSelectionError:
            raise
        except Exception as error:
            log.debug('话题「%s」在预算内未就绪：%s', raw_topic, error)
            return False

    async def _current_topic(self):
        return (await self.opened_chat_info()).get('title', '')

    async def _open_visible_chat(self, peer):
        """Use an exact row in the active chat list before trying slower fallbacks."""
        handle = await self.page.evaluate_handle(r'''peer => [...document.querySelectorAll('.chatlist-chat[data-peer-id]')].find(el=>{
            if(el.getAttribute('data-peer-id')!==peer||!el.checkVisibility()||el.closest('.topics-slider'))return false;
            const pane=el.closest('.tabs-tab');return !pane||pane.classList.contains('active');
        }) || null''',str(peer))
        try:
            row = handle.as_element()
            if row is None:
                return False
            await row.click(timeout=1200)
            return True
        except Exception:
            return False
        finally:
            await handle.dispose()

    async def open_chat(self, chat_ref, title=None, topic=None, folder=None, topic_id=None, require_composer=True):
        await self._disarm_popup_capture()
        await self._disarm_in_capture()
        self._dispatch_attempted = False
        self._expected_peer = None
        self._last_actual_peer = None
        self._active_mids = None
        self._last_button_mid = None
        self._last_button_initial_text = None
        self._last_button_initial_buttons = None
        self._jumped_button_slice = False
        await self._assert_media_clear()
        ref = str(chat_ref).strip().lstrip("#")
        self._mids_chat = ref
        self.last_sent_mids = self._sent_by_chat.setdefault(ref, set())
        self._expected_peer = ref if _is_int_peer(ref) else self._resolved_peers.get(ref.lower())
        self._last_actual_peer = None
        self._expected_topic = str(topic) if topic else None
        self._expected_topic_id = None
        self._configured_topic_id = str(topic_id) if topic_id else None
        self._require_composer = bool(require_composer)
        raw_ms = getattr(self, 'timeout_ms', None)
        open_budget = (
            max(60, int(round(float(raw_ms) / 1000.0)))
            if isinstance(raw_ms, (int, float)) and not isinstance(raw_ms, bool) and raw_ms > 0
            else 60
        )
        try:
            await asyncio.wait_for(self._navigate(ref, title, topic, folder, require_composer=require_composer), timeout=open_budget)
            await self.assert_destination()
        except asyncio.TimeoutError as error:
            raise RuntimeError(f"打开 {title or ref} 超过 {open_budget} 秒；未发送，请检查会话是否仍可访问") from error

    def is_page_alive(self):
        """Return True if the Playwright page handle exists and has not been closed/crashed."""
        page = getattr(self, 'page', None)
        if page is None:
            return False
        is_closed = getattr(page, 'is_closed', None)
        if callable(is_closed):
            try:
                return not bool(is_closed())
            except Exception:
                return False
        return True

    async def probe_page_responsive(self, timeout=3.0):
        """Detect a frozen Chromium renderer process before entering the next chat (0-send stage only)."""
        if not self.is_page_alive():
            return False
        page = getattr(self, 'page', None)
        if page is None or not hasattr(page, 'evaluate'):
            return True
        try:
            res = await asyncio.wait_for(page.evaluate("() => 1 + 1"), timeout=timeout)
            return res == 2
        except Exception:
            return False

    _SEND_RESTRICTION_JS = r"""({peer=null, sinceTs=null, baselineMaxMid=0, checkPopups=false} = {}) => {
        const clean = v => String(v || '').replace(/[\u200b-\u200f\uFEFF\uFE0E\uFE0F\uE000-\uF8FF]/g, '').replace(/\s+/g, ' ').trim();
        const isVisible = el => {
            if (!el) return false;
            if (typeof el.checkVisibility === 'function' && !el.checkVisibility()) return false;
            const r = el.getBoundingClientRect ? el.getBoundingClientRect() : {width: 0, height: 0};
            return r.width > 0 || r.height > 0 || el.offsetParent !== null;
        };
        const activeChats = [...document.querySelectorAll('.chat.active')].filter(isVisible);
        const root = (peer && [...activeChats].reverse().find(c =>
            c.querySelector(`.peer-title[data-peer-id="${peer}"], [data-peer-id="${peer}"]`)
        )) || activeChats[activeChats.length - 1] || document;
        const hasEditable = [...root.querySelectorAll(
            "div[contenteditable='true'].input-message-input, div[contenteditable='true'][data-peer-id]"
        )].some(isVisible);
        let composerBanner = '';
        if (!hasEditable) {
            const centering = [...root.querySelectorAll('.chat-input-container.is-centering, .chat-input-container')].find(isVisible);
            if (centering) {
                const blockedInput = centering.querySelector('.input-message-input');
                if (!blockedInput || blockedInput.getAttribute('contenteditable') === 'false' || !isVisible(blockedInput)) {
                    const ctrl = centering.querySelector('.chat-input-control');
                    if (ctrl && isVisible(ctrl)) {
                        composerBanner = clean(ctrl.innerText || '');
                    }
                }
            }
        }
        let slowModeText = '';
        if (hasEditable) {
            for (const el of root.querySelectorAll('.chat-input .slow-mode, .chat-input .slow-mode-counter, .chat-input [class*="slow-mode"]')) {
                if (!isVisible(el)) continue;
                const txt = clean(el.innerText || el.textContent || '');
                if (txt && !/^0+:00$/.test(txt) && (/\d{1,2}:\d{2}/.test(txt) || /^\d+\s*[smh秒分]/i.test(txt))) {
                    slowModeText = txt;
                    break;
                }
            }
        }
        let hasSendError = false;
        const cap = window.__checkinPopupCapture;
        if (sinceTs !== null && sinceTs !== undefined) {
            const floorTs = Math.floor(Number(sinceTs)) - 5;
            const baseMid = Number(baselineMaxMid || 0);
            const isGroup = String(peer || '').startsWith('-');
            const shortMidFloat = raw => {
                const n = Number(raw);
                if (!Number.isFinite(n) || n <= 0) return 0;
                return (isGroup && n >= 4294967296) ? (n - 4294967296) : n;
            };
            hasSendError = [...root.querySelectorAll('.bubbles .bubble.is-out.is-error')].some(b => {
                if (!isVisible(b)) return false;
                if (cap?.preErrors?.has?.(b)) return false;
                if (peer && b.dataset.peerId && b.dataset.peerId !== String(peer)) return false;
                const ts = Number(b.dataset.timestamp || 0);
                const midF = shortMidFloat(b.dataset.mid);
                return !b.dataset.timestamp || ts >= floorTs || (baseMid > 0 && midF > baseMid);
            });
        }
        const popups = [];
        if (checkPopups) {
            if (Array.isArray(cap?.toasts)) {
                for (const t of cap.toasts) {
                    const txt = clean(t);
                    if (txt && !popups.includes(txt)) popups.push(txt);
                }
            }
            const preToasts = cap?.preToasts;
            const preDialogs = cap?.preDialogs;
            for (const el of document.querySelectorAll('.toast, .popup-confirmation, .popup-peer')) {
                if (!isVisible(el)) continue;
                if (preToasts?.has?.(el) || preDialogs?.has?.(el)) continue;
                const txt = clean(el.innerText || el.textContent || '');
                if (txt && !popups.includes(txt)) popups.push(txt);
            }
        }
        return {hasEditable, composerBanner, slowModeText, hasSendError, popups};
    }"""

    _FROZEN_RE = re.compile(r'冻结|frozen|suspended|USER_DEACTIVATED', re.IGNORECASE)
    _MODERATION_DELETE_NOTICE_RE = re.compile(
        r'(?:群组已处于静默模式|您的消息已被删除|消息已被删除|your message (?:was|has been) deleted)',
        re.IGNORECASE,
    )
    _OFFICIAL_FLOOD_RE = re.compile(
        r'PEER_FLOOD|Too Many Requests|FLOOD[_\s]*WAIT|双向联系人|mutual contacts|发送过于频繁|垃圾信息',
        re.IGNORECASE,
    )
    _SLOW_MODE_POPUP_RE = re.compile(r'slow\s*mode|慢速模式', re.IGNORECASE)
    _RESTRICTION_POPUP_RE = re.compile(
        r'FLOOD[_\s]*WAIT|PEER_FLOOD|Too Many Requests|slow\s*mode|慢速模式|禁言|限制发言|发言权限|'
        r'无法发送|sending messages is restricted|banned|冻结|frozen|suspended|USER_DEACTIVATED|'
        r'双向联系人|mutual contacts|发送过于频繁|垃圾信息',
        re.IGNORECASE,
    )

    @staticmethod
    def _parse_wait_seconds(text):
        raw = str(text or '').strip()
        if not raw:
            return None
        if m := re.search(r'FLOOD[_\s]*WAIT[_\s:]*(\d+)', raw, re.IGNORECASE):
            val = int(m.group(1))
            return val if val > 0 else None
        if m := re.search(r'wait\s+(?:of\s+)?(\d+)\s*(?:seconds?|sec|s)(?![a-z])', raw, re.IGNORECASE):
            val = int(m.group(1))
            return val if val > 0 else None
        if m := re.search(r'retry\s+after\s+(\d+)', raw, re.IGNORECASE):
            val = int(m.group(1))
            return val if val > 0 else None
        # 先剥离 "at 14:20" / "until 14:20" / "在 14:20" 等墙上绝对时刻或带日期的时间戳，避免误识别为倒计时秒数。
        cleaned = re.sub(
            r'(?:20\d{2}[-/年]\d{1,2}[-/月]\d{1,2}(?:日)?[\sT]+|(?:(?<![a-z])(?:at|until|till|before|after|since|by)\s+|在\s*))\d{1,2}:\d{2}(?::\d{2})?(?:\s*[ap]\.?m\.?)?',
            ' ',
            raw,
            flags=re.IGNORECASE,
        )
        # 解析复合相对时长（要求至少含一个有效时间单位，防止匹配空串或无单位数值）。
        dur_pat = re.compile(
            r'(?=\d+\s*(?:hours?|hrs?|hr|h|小时|时|minutes?|mins?|min|m|分钟|分|seconds?|secs?|sec|s|秒)(?![a-z]))'
            r'(?:(\d+)\s*(?:hours?|hrs?|hr|h|小时|时)(?![a-z]))?\s*'
            r'(?:(\d+)\s*(?:minutes?|mins?|min|m|分钟|分)(?![a-z]))?\s*'
            r'(?:(\d+)\s*(?:seconds?|secs?|sec|s|秒)(?![a-z]))?',
            re.IGNORECASE,
        )
        for m in dur_pat.finditer(cleaned):
            if any(m.groups()):
                total = (
                    int(m.group(1) or 0) * 3600
                    + int(m.group(2) or 0) * 60
                    + int(m.group(3) or 0)
                )
                if total > 0:
                    return total
        if m := re.search(r'(?<!\d)(\d{1,2}):(\d{2}):(\d{2})(?!\d)', cleaned):
            hh, mm, ss = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if mm < 60 and ss < 60:
                total = hh * 3600 + mm * 60 + ss
                return total if total > 0 else None
        if m := re.search(r'(?<!\d)(\d{1,2}):(\d{2})(?!\d)', cleaned):
            mm, ss = int(m.group(1)), int(m.group(2))
            if ss < 60 and not re.search(r'\b(?:am|pm)\b|点|时', cleaned, re.IGNORECASE):
                total = mm * 60 + ss
                return total if total > 0 else None
        return None

    async def detect_send_restriction(self, *, since_ts=None, check_popups=False):
        """Detect frozen account banner, restricted composer, active slow mode, outgoing error bubble, or flood popup."""
        if not self.page or not hasattr(self.page, 'evaluate'):
            return None
        boundary = self._capture_by_chat.get(self._mids_chat, {})
        baseline_max_mid = int(boundary.get('max_mid') or 0) if since_ts is not None else 0
        try:
            data = await self.page.evaluate(self._SEND_RESTRICTION_JS, {
                'peer': str(self._expected_peer) if self._expected_peer is not None else None,
                'sinceTs': since_ts,
                'baselineMaxMid': baseline_max_mid,
                'checkPopups': bool(check_popups),
            })
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        banner = str(data.get('composerBanner') or '').strip()
        if banner:
            if self._FROZEN_RE.search(banner):
                return {'kind': 'frozen', 'official_risk': True, 'subkind': 'frozen', 'wait_seconds': None, 'reason': f'账号已被冻结（{banner}）'}
            return {'kind': 'restricted', 'official_risk': False, 'subkind': 'group_restricted', 'wait_seconds': None, 'reason': f'当前会话不可发言（{banner}）'}
        slow_timer = str(data.get('slowModeText') or '').strip()
        if since_ts is None and slow_timer:
            return {
                'kind': 'slow_mode',
                'official_risk': False,
                'subkind': 'slow_mode',
                'wait_seconds': self._parse_wait_seconds(slow_timer),
                'reason': f'群聊当前处于慢速模式冷却中（{slow_timer}）',
            }
        for popup in data.get('popups') or []:
            text = str(popup or '').strip()
            if text and self._RESTRICTION_POPUP_RE.search(text):
                if self._FROZEN_RE.search(text):
                    return {'kind': 'frozen', 'official_risk': True, 'subkind': 'frozen', 'wait_seconds': None, 'reason': f'账号已被冻结（{text}）'}
                wait_sec = self._parse_wait_seconds(text)
                if self._SLOW_MODE_POPUP_RE.search(text) and not re.search(r'FLOOD[_\s]*WAIT|PEER_FLOOD', text, re.IGNORECASE):
                    return {'kind': 'slow_mode', 'official_risk': False, 'subkind': 'slow_mode', 'wait_seconds': wait_sec, 'reason': f'群聊处于慢速模式限制（{text}）'}
                if self._OFFICIAL_FLOOD_RE.search(text):
                    return {'kind': 'flood_or_restricted', 'official_risk': True, 'subkind': 'official_flood', 'wait_seconds': wait_sec, 'reason': f'触发 Telegram 官方频控/限制（{text}）'}
                return {'kind': 'flood_or_restricted', 'official_risk': False, 'subkind': 'group_restricted', 'wait_seconds': wait_sec, 'reason': f'触发群聊发言限制提示（{text}）'}
        if data.get('hasSendError'):
            if slow_timer:
                return {
                    'kind': 'send_error',
                    'official_risk': False,
                    'subkind': 'slow_mode',
                    'wait_seconds': self._parse_wait_seconds(slow_timer),
                    'reason': f'群聊处于慢速模式冷却中（{slow_timer}），本条未能发出',
                }
            return {'kind': 'send_error', 'official_risk': False, 'subkind': 'send_error', 'wait_seconds': None, 'reason': '消息气泡出现发送失败标记（is-error），可能触发慢速模式或发言限制'}
        return None

    async def _navigate(self, ref, title, topic, folder, require_composer=True):
        async def ready(timeout=3):
            if topic:
                if not await self._enter_topic(str(topic), timeout=timeout):
                    return False
            elif not await self._wait_opened(ref, timeout=timeout):
                return False
            if require_composer:
                try:
                    await self.assert_destination(require_composer=False)
                except RuntimeError:
                    return False
                try:
                    await self._first(SEL_COMPOSER, timeout=1500)
                except RuntimeError:
                    restriction = await self.detect_send_restriction()
                    if restriction:
                        if restriction.get('kind') == 'frozen':
                            raise AccountFrozenError(f"目标会话 {title or ref} 无法发送：{restriction['reason']}；本次未发送")
                        if restriction.get('kind') == 'restricted':
                            raise ChatRestrictedError(f"目标会话 {title or ref} 不可发言：{restriction['reason']}；本次未发送")
                    return False
            try:
                await self.assert_destination()
                return True
            except (AccountFrozenError, ChatRestrictedError):
                raise
            except RuntimeError:
                return False

        if ref.startswith("@") and not self._expected_peer:
            # Resolve a username from an actual matching search result, never its hash.
            await self._close_topic_panel()
            matched = False
            rejected_pids = set()
            try:
                box = await self._first(SEL_SEARCH, timeout=1500)
                await box.fill("")
                await box.type(ref, delay=30)
                deadline = time.monotonic() + 4.5
                while True:
                    candidates = self.page.locator('.search-super .row, .chatlist-chat')
                    for index in range(await candidates.count()):
                        candidate = candidates.nth(index)
                        if not await candidate.is_visible():
                            continue
                        if await candidate.get_attribute('data-mid') is not None:
                            continue
                        in_msg_results = await candidate.evaluate("el => !!el.closest('.search-super-content-messages, .topics-slider')")
                        if in_msg_results:
                            continue
                        pid = await candidate.get_attribute('data-peer-id')
                        if not (pid and _is_int_peer(pid)) or pid in rejected_pids:
                            continue
                        username = await candidate.get_attribute('data-username') or ''
                        exact_user = username.lstrip('@').lower() == ref[1:].lower()
                        text = await candidate.inner_text()
                        token_match = bool(re.search(r'(?<![A-Za-z0-9_])' + re.escape(ref.lower()) + r'(?![A-Za-z0-9_])', text.lower()))
                        if exact_user or token_match:
                            self._expected_peer = pid
                            await candidate.click()
                            if await ready():
                                if not exact_user:
                                    opened_info = await self.opened_chat_info()
                                    opened_user = str(opened_info.get('username') or '').lstrip('@').lower()
                                    if opened_user and opened_user != ref[1:].lower():
                                        self._expected_peer = None
                                        rejected_pids.add(pid)
                                        continue
                                self._resolved_peers[ref.lower()] = pid
                                matched = True
                                return
                            self._expected_peer = None
                            rejected_pids.add(pid)
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        break
                    await asyncio.sleep(min(0.25, rem))
                raise RuntimeError("无法可靠解析 @用户名，请从会话列表选用数字 ID；未发送")
            finally:
                await self._close_search_panel(clear_input=not matched)
        target_ref = str(self._expected_peer or ref)
        if topic:
            topic_clean = clean_title(topic) or str(topic).strip()
            info = await self.opened_chat_info()
            if info.get('pid') == self._expected_peer and clean_title(info.get('title', '')) == topic_clean and info.get('topic_id'):
                if await ready(.2):
                    return
            state = await self.page.evaluate(self._CHAT_VIEW_JS, {'peer':self._expected_peer,'title':topic_clean})
            if state['matches'] and await ready(5):
                return
            peer_cache = self._topic_ids.get(target_ref, {})
            direct_tid = self._configured_topic_id or peer_cache.get(str(topic).strip()) or peer_cache.get(topic_clean)
            if direct_tid:
                await self._set_hash(f"{target_ref}?thread={direct_tid}", force=True)
                if await ready(7.5):
                    return
        elif str(await self._opened_peer()) == str(self._expected_peer):
            if await ready(.2):
                return
        await self._close_topic_panel()
        if await self._open_visible_chat(self._expected_peer) and await ready(4 if topic else 2):
            return
        if topic and folder and await self._open_via_folder(target_ref, folder, topic) and await ready(3):
            return
        await self._set_hash(target_ref, force=True)
        if await ready(2.0 if topic else 1.2):
            return
        if folder and not topic and await self._open_via_folder(target_ref, folder, topic) and await ready(2):
            return
        if title and self._expected_peer and await self._open_by_search(str(title), int(self._expected_peer), **({'allow_topic_pane': True} if topic else {})) and await ready(4 if topic else 3):
            return
        item = await self._scroll_find(target_ref, time.monotonic() + 3)
        if item is not None:
            try:
                await self._close_topic_panel()
                await item.click(timeout=2500)
                if await ready(4 if topic else 3):
                    return
            except (TopicSelectionError, AccountFrozenError, ChatRestrictedError):
                raise
            except Exception as error:
                log.debug('列表定位失败，改用重载恢复：%s', error)
        if hasattr(self.page, 'evaluate'):
            try:
                still_syncing = await self.page.evaluate(r"""() => {
                    const hasList = !!document.querySelector('.chatlist-chat[data-peer-id]');
                    if (!hasList) return true;
                    const hdr = document.querySelector('.sidebar-header, .chat-info');
                    const txt = (hdr ? hdr.innerText : '') || '';
                    return /\b(?:Connecting|Updating|Waiting for network)\b|连接中|更新中/i.test(txt);
                }""")
            except Exception:
                still_syncing = False
            if still_syncing:
                if await ready(4.0):
                    return
                try:
                    await self._set_hash(target_ref, force=True)
                except Exception:
                    pass
                if await ready(4.0):
                    return
        try:
            await self.page.reload(wait_until="domcontentloaded", timeout=12000)
        except Exception as reload_err:
            log.warning('[%s] 页面重载超时，改用导航到首页恢复：%s', self.name, reload_err)
            await self.page.goto(BASE_URL, wait_until="domcontentloaded", timeout=15000)
        # 重载后若漂移至 Web A/Z，立即强制切回 Web K
        try:
            await self.ensure_web_k()
        except Exception:
            pass
        # 等待 Web K SPA 外壳就绪后再推送路由，防止初始化阶段覆盖 location.hash
        if hasattr(self.page, 'wait_for_function'):
            try:
                await self.page.wait_for_function(
                    "() => !!document.querySelector('.sidebar, .chatlist-container, #auth-pages, .chat.active')",
                    timeout=8000,
                )
            except Exception:
                pass
        # 若账号已被踢出显示真实登录表单且本地无凭证，立即快速熔断避免继续盲找
        if hasattr(self.page, 'evaluate'):
            try:
                auth_st = await self._page_auth_state()
                if (
                    isinstance(auth_st, dict)
                    and auth_st.get('has_real_auth_form')
                    and not auth_st.get('has_user_auth')
                    and not auth_st.get('has_chat_ui')
                ):
                    try:
                        self.marker().unlink(missing_ok=True)
                    except OSError:
                        pass
                    self._login_verified = False
                    raise LoginRequiredError('账号登录已失效（页面退回登录页），请重新扫码登录；本次未发送')
            except LoginRequiredError:
                raise
            except Exception:
                pass
        if topic:
            peer_cache = self._topic_ids.get(target_ref, {})
            direct_tid = self._configured_topic_id or peer_cache.get(str(topic).strip()) or peer_cache.get(clean_title(topic))
            if direct_tid:
                await self._set_hash(f"{target_ref}?thread={direct_tid}", force=True)
            elif target_ref and not target_ref.startswith('@'):
                await self._set_hash(target_ref, force=True)
        elif target_ref and not target_ref.startswith('@'):
            await self._set_hash(target_ref, force=True)
        if await ready(8):
            return
        if title and self._expected_peer and await self._open_by_search(str(title), int(self._expected_peer), **({'allow_topic_pane': True} if topic else {})) and await ready(4 if topic else 3):
            return
        # A route can finish rendering just after a fallback exhausts its budget.
        # Recheck both the composer and destination before reporting a failure.
        if await ready(.5):
            return
        actual = await self._opened_peer()
        self._last_actual_peer = actual
        if str(actual) == str(self._expected_peer) and not topic:
            raise RuntimeError(f"目标会话 {title or ref} 已打开，但发送输入框尚未就绪或不可用；本次未发送。请先只读体检确认输入框可用后再重试")
        raise RuntimeError(f"未能打开 {title or ref}：目标 {self._expected_peer}，当前 {actual or '无'}；未发送。请从会话列表重新选择目标")

    async def probe_chat(self, chat_ref, title=None, topic=None, folder=None, method=None, topic_id=None):
        started = time.monotonic()
        result = {"chat": str(chat_ref), "name": title or str(chat_ref), "ok": False,
                  "via": "verified", "composer": False, "send_btn": False, "error": None}
        try:
            require_composer = method != "button_only"
            await self.open_chat(chat_ref, title, topic, folder, topic_id, require_composer=require_composer)
            result["composer"] = await self._visible(SEL_COMPOSER)
            result["send_btn"] = await self._visible(SEL_SEND)
            if method in ("image_text", "image_only"):
                result["attachment"] = await self._visible(['attach-menu-button', '.attach-file', "[aria-label='Chat.Input.Attach']"])
                if not result["attachment"]:
                    raise RuntimeError("目标已核对，但附件入口不可用")
            result["ok"] = True if method == "button_only" else result["composer"]
        except Exception as error:
            result["error"] = str(error)
        result["elapsed"] = round(time.monotonic() - started, 2)
        return result


    _EXTRACT_COMPOSER_TEXT_JS = r"""(el, trimResult) => {
        if (!el) return '';
        const hasEmojiImg = !!(el.querySelector && el.querySelector('img[alt]'));
        let raw = '';
        if (!hasEmojiImg) {
            raw = (typeof el.innerText === 'string' ? el.innerText : (el.textContent || ''));
        } else {
            const clone = el.cloneNode(true);
            clone.querySelectorAll('img[alt]').forEach(img => {
                img.replaceWith(document.createTextNode(img.getAttribute('alt') || ''));
            });
            clone.querySelectorAll('br').forEach(br => br.replaceWith(document.createTextNode('\n')));
            const blocks = clone.querySelectorAll('div, p');
            blocks.forEach((blk, idx) => {
                if (idx > 0 || blk.previousSibling) {
                    blk.insertAdjacentText('beforebegin', '\n');
                }
            });
            raw = clone.textContent || '';
        }
        const cleaned = String(raw || '').replace(/\r\n?/g, '\n').replace(/[\u200b-\u200f\uFEFF]/g, '');
        return trimResult === false ? cleaned : cleaned.trim();
    }"""

    async def _set_hash(self, target_hash, *, force=False):
        if not self.page or not hasattr(self.page, 'evaluate') or not target_hash:
            return
        if force:
            await self.page.evaluate(r"""h => {
                const wanted = String(h || '').startsWith('#') ? String(h) : ('#' + String(h));
                if (location.hash === wanted) {
                    try { history.replaceState(null, '', '#'); } catch {}
                }
                location.hash = wanted;
            }""", str(target_hash))
        else:
            await self.page.evaluate("h => { location.hash = String(h || '').startsWith('#') ? String(h) : ('#' + String(h)); }", str(target_hash))

    async def _composer_text(self):
        try:
            peer = str(self._expected_peer) if self._expected_peer is not None else ''
            return await self.page.evaluate(r"""(peer) => {
                const chats = [...document.querySelectorAll('.chat.active')].filter(c => c.checkVisibility());
                const root = (peer && chats.find(c =>
                    c.querySelector('.peer-title')?.dataset?.peerId === peer ||
                    c.querySelector('.input-message-input[data-peer-id]')?.getAttribute('data-peer-id') === peer
                )) || chats[chats.length - 1] || document;
                const el = [...root.querySelectorAll(
                    "div[contenteditable='true'].input-message-input, div[contenteditable='true'][data-peer-id]")].find(e=>e.checkVisibility());
                if (!el) return '';
                const hasEmojiImg = !!(el.querySelector && el.querySelector('img[alt]'));
                let raw = '';
                if (!hasEmojiImg) {
                    raw = (typeof el.innerText === 'string' ? el.innerText : (el.textContent || ''));
                } else {
                    const clone = el.cloneNode(true);
                    clone.querySelectorAll('img[alt]').forEach(img => {
                        img.replaceWith(document.createTextNode(img.getAttribute('alt') || ''));
                    });
                    clone.querySelectorAll('br').forEach(br => br.replaceWith(document.createTextNode('\n')));
                    clone.querySelectorAll('div, p').forEach((blk, idx) => {
                        if (idx > 0 || blk.previousSibling) blk.insertAdjacentText('beforebegin', '\n');
                    });
                    raw = clone.textContent || '';
                }
                return raw.replace(/\r\n?/g, '\n').replace(/[\u200b-\u200f\uFEFF]/g, '').trim();
            }""", peer)
        except Exception:
            return ""

    async def _dismiss_transient_overlays(self):
        """Clear leftover Telegram context-menu overlays or single-delete popups before interacting."""
        if not self.page or not hasattr(self.page, 'evaluate'):
            return False
        try:
            state = await self.page.evaluate(r"""() => {
                const vis = el => {
                    if (!el) return false;
                    if (typeof el.checkVisibility === 'function' && !el.checkVisibility()) return false;
                    const r = el.getBoundingClientRect ? el.getBoundingClientRect() : {width: 0, height: 0};
                    return r.width > 0 || r.height > 0 || el.offsetParent !== null;
                };
                return {
                    hasMenu: [...document.querySelectorAll('.btn-menu.contextmenu, .btn-menu.active, .btn-menu-overlay')].some(vis),
                    hasDelPopup: [...document.querySelectorAll('.popup.popup-delete-chat')].some(vis),
                };
            }""")
        except Exception:
            return False
        if not isinstance(state, dict) or (not state.get('hasMenu') and not state.get('hasDelPopup')):
            return False
        try:
            if hasattr(self.page, 'keyboard'):
                await self.page.keyboard.press('Escape')
                await asyncio.sleep(0.12)
        except Exception:
            pass
        try:
            await self.page.evaluate(r"""() => {
                const vis = el => {
                    if (!el) return false;
                    if (typeof el.checkVisibility === 'function' && !el.checkVisibility()) return false;
                    const r = el.getBoundingClientRect ? el.getBoundingClientRect() : {width: 0, height: 0};
                    return r.width > 0 || r.height > 0 || el.offsetParent !== null;
                };
                for (const popup of document.querySelectorAll('.popup.popup-delete-chat')) {
                    if (!vis(popup)) continue;
                    const safeCancel = [...popup.querySelectorAll('button, .popup-close')].find(btn => {
                        if (!vis(btn) || btn.disabled) return false;
                        if (btn.classList.contains('danger') || btn.classList.contains('is-danger')) return false;
                        const txt = String(btn.innerText || btn.textContent || '').trim();
                        return btn.classList.contains('popup-close') || /cancel|取消|关闭|close/i.test(txt);
                    });
                    if (safeCancel) safeCancel.click();
                }
                const otherBlockingPopup = [...document.querySelectorAll('.popup.active, .popup-confirmation')].some(
                    p => vis(p) && !p.classList.contains('popup-delete-chat')
                );
                if (!otherBlockingPopup) {
                    for (const ov of document.querySelectorAll('.btn-menu-overlay')) {
                        if (vis(ov)) {
                            try { ov.click(); } catch {}
                        }
                    }
                }
            }""")
            await asyncio.sleep(0.08)
            await self.page.evaluate(r"""() => {
                const vis = el => {
                    if (!el) return false;
                    if (typeof el.checkVisibility === 'function' && !el.checkVisibility()) return false;
                    const r = el.getBoundingClientRect ? el.getBoundingClientRect() : {width: 0, height: 0};
                    return r.width > 0 || r.height > 0 || el.offsetParent !== null;
                };
                const otherBlockingPopup = [...document.querySelectorAll('.popup.active, .popup-confirmation')].some(
                    p => vis(p) && !p.classList.contains('popup-delete-chat')
                );
                if (otherBlockingPopup) return;
                document.querySelectorAll('.bubble.menu-open, .chatlist-chat.menu-open').forEach(el => el.classList.remove('menu-open'));
                document.querySelectorAll('.btn-menu.contextmenu, .btn-menu.active').forEach(el => {
                    if (vis(el)) el.remove();
                });
                document.querySelectorAll('.btn-menu-overlay').forEach(ov => {
                    if (vis(ov)) ov.remove();
                });
            }""")
        except Exception:
            pass
        return True

    async def _focus_composer(self, composer=None, timeout=4000):
        """Focus the message composer safely, clearing transient overlays and avoiding 30s hang."""
        if composer is None:
            composer = await self._locate_active_composer(timeout=timeout)
        await self._dismiss_transient_overlays()
        click_timeout = min(2500, max(500, int(timeout)))
        try:
            await composer.click(timeout=click_timeout)
            return composer
        except Exception as first_err:
            await self._dismiss_transient_overlays()
            try:
                await composer.click(timeout=1800)
                return composer
            except Exception:
                await self.assert_destination(require_composer=True)
                if hasattr(composer, 'focus') and hasattr(composer, 'evaluate'):
                    try:
                        await composer.focus()
                        focused = await composer.evaluate(r"""el => {
                            if (el && typeof el.focus === 'function') el.focus();
                            try {
                                const sel = window.getSelection();
                                const range = document.createRange();
                                range.selectNodeContents(el);
                                range.collapse(false);
                                sel.removeAllRanges();
                                sel.addRange(range);
                            } catch {}
                            const act = document.activeElement;
                            return !!(act && (act === el || el.contains(act)));
                        }""")
                        if focused:
                            return composer
                    except Exception:
                        pass
                raise first_err

    async def _composer_residue_info(self, composer):
        """Read composer plain text (converting Telegram <img alt> emoji back to characters) and non-emoji atom count."""
        text = await composer.inner_text()
        plain = text
        if hasattr(composer, 'evaluate'):
            try:
                rich_plain = await composer.evaluate(r"""el => {
                    if (!el.querySelector('img[alt]')) return null;
                    const clone = el.cloneNode(true);
                    clone.querySelectorAll('img[alt]').forEach(img => img.replaceWith(document.createTextNode(img.getAttribute('alt') || '')));
                    clone.querySelectorAll('br').forEach(br => br.replaceWith(document.createTextNode('\n')));
                    clone.querySelectorAll('div, p').forEach((blk, idx) => {
                        if (idx > 0 || blk.previousSibling) blk.insertAdjacentText('beforebegin', '\n');
                    });
                    return clone.textContent || '';
                }""")
                if isinstance(rich_plain, str):
                    plain = rich_plain
            except Exception:
                plain = text
        non_emoji_atoms = await composer.locator('custom-emoji-element,[data-type="mention"],img:not([alt]),img[alt=""]').count()
        total_atoms = await composer.locator('img,custom-emoji-element,[data-type="mention"]').count()
        return text, plain, non_emoji_atoms, total_atoms

    async def _clear_unsent_automation_text(self, composer=None):
        auto = str(self._automation_text or '').strip()
        if not auto:
            return
        try:
            await self.assert_destination()
            target = composer or await self._locate_active_composer(timeout=1000)
            _raw, plain, cur_non_emoji, _tot = await self._composer_residue_info(target)
            cur_norm, auto_norm = _normalize_msg_text(plain.strip()), _normalize_msg_text(auto)
            if cur_norm and not cur_non_emoji and (cur_norm == auto_norm or auto_norm.startswith(cur_norm)):
                await self._focus_composer(target)
                await target.press('ControlOrMeta+a')
                await target.press('Backspace')
        except Exception:
            pass

    @asynccontextmanager
    async def preserve_draft(self):
        """Suspend this peer/topic's draft, then restore it without sending it."""
        self.last_draft_warning = None
        self._cutting_draft = False
        self._automation_text = None
        self._dispatch_attempted = False
        await self.assert_destination(require_composer=True)
        if hasattr(self.page, 'evaluate'):
            blocked_state = await self.page.evaluate(r"""() => {
                const chats = [...document.querySelectorAll('.chat.active')].filter(c => c.checkVisibility());
                const root = chats[chats.length - 1] || document;
                const visBox = el => {
                    if (!el || typeof el.checkVisibility !== 'function' || !el.checkVisibility()) return null;
                    const r = el.getBoundingClientRect ? el.getBoundingClientRect() : {width: 0, height: 0};
                    return (r.width > 0 && r.height > 0) ? r : null;
                };
                if ([...root.querySelectorAll('.chat-input .btn-send.edit, .chat-input button.edit')].some(el => visBox(el) !== null)) {
                    return 'edit';
                }
                const cleanPua = s => String(s || '').replace(/[\uE000-\uF8FF\u200b-\u200f\uFEFF]/g, '').trim();
                for (const el of root.querySelectorAll('.chat-input .reply-wrapper')) {
                    if (el.classList && el.classList.contains('hide')) continue;
                    const box = visBox(el);
                    if (!box || box.height < 12 || box.width < 20) continue;
                    const detailNodes = [...el.querySelectorAll('.reply-title, .reply-subtitle, .reply-content')];
                    if (detailNodes.some(child => visBox(child) !== null && cleanPua(child.innerText || child.textContent))) {
                        return 'reply';
                    }
                    const clone = el.cloneNode(true);
                    clone.querySelectorAll('.reply-cancel, button.btn-icon, .c-ripple, [aria-hidden="true"]').forEach(n => n.remove());
                    if (cleanPua(clone.innerText || clone.textContent)) {
                        return 'reply';
                    }
                }
                return '';
            }""")
            if blocked_state == 'edit':
                raise RuntimeError('当前输入框正处于编辑历史消息状态，已停止发送并保留原编辑内容')
            if blocked_state == 'reply':
                raise RuntimeError('当前输入框存在未发送的回复引用，已停止发送并保留原回复状态')
        elif hasattr(self.page, 'locator') and await self.page.locator('.chat-input .btn-send.edit:visible, .chat-input button.edit:visible').count():
            raise RuntimeError('当前输入框正处于编辑历史消息状态，已停止发送并保留原编辑内容')
        composer = await self._locate_active_composer()
        text, html = await composer.inner_text(), await composer.inner_html()
        # 仅当输入框包含 img[alt] 表情图片时才克隆还原 alt，避免破坏纯文本多行换行语义
        if hasattr(composer, 'evaluate'):
            try:
                has_img_alt = await composer.locator('img[alt]').count() > 0
                if has_img_alt:
                    rich_text = await composer.evaluate("""el => {
                        const clone = el.cloneNode(true);
                        clone.querySelectorAll('img[alt]').forEach(img => {
                            img.replaceWith(document.createTextNode(img.getAttribute('alt') || ''));
                        });
                        clone.querySelectorAll('br').forEach(br => br.replaceWith(document.createTextNode('\n')));
                        clone.querySelectorAll('div, p').forEach((blk, idx) => {
                            if (idx > 0 || blk.previousSibling) blk.insertAdjacentText('beforebegin', '\n');
                        });
                        return clone.textContent || '';
                    }""")
                    if isinstance(rich_text, str) and rich_text.strip() and len(rich_text) >= len(text):
                        text = rich_text
            except Exception:
                pass
        has_atoms = await composer.locator('img,custom-emoji-element,[data-type="mention"]').count()
        has_non_emoji_atoms = await composer.locator('custom-emoji-element,[data-type="mention"],img:not([alt]),img[alt=""]').count()
        if not text.strip() and not has_atoms:
            try:
                yield
            finally:
                if self._automation_text and not getattr(self, '_dispatch_attempted', False):
                    clear_task = asyncio.create_task(self._clear_unsent_automation_text(composer))
                    cancelled = False
                    while not clear_task.done():
                        try:
                            await asyncio.shield(clear_task)
                        except asyncio.CancelledError:
                            cancelled = True
                    if cancelled:
                        raise asyncio.CancelledError()
            return
        record = {'peer':str(self._expected_peer),'topic':self._expected_topic,
                  'topic_id':self._expected_topic_id,'text':text,'html':html,'has_atoms':bool(has_atoms),'has_non_emoji_atoms':bool(has_non_emoji_atoms),'created':time.time(),'cut_completed':False}
        backup = self.profile / 'checkin-drafts' / (uuid.uuid4().hex + '.json')
        atomic_write(backup, json.dumps(record, ensure_ascii=False, indent=2))
        try:
            self._cutting_draft = True
            await self._focus_composer(composer)
            await composer.press('ControlOrMeta+a')
            await composer.press('Backspace')
            remain_atoms = await composer.locator('img,custom-emoji-element,[data-type="mention"]').count()
            if (await composer.inner_text()).strip() or remain_atoms:
                raise RuntimeError('未能暂存输入框草稿，已停止发送')
            record['cut_completed'] = True
            self._cutting_draft = False
            yield
        finally:
            self._cutting_draft = False
            task = asyncio.create_task(self._restore_draft(record, backup))
            cancelled = False
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    cancelled = True
            if cancelled:
                raise asyncio.CancelledError()

    async def _restore_draft(self, record, backup):
        try:
            await self.assert_destination()
            live_info = await self.opened_chat_info()
            live_peer = str(live_info.get('composer_peer') or live_info.get('pid') or '')
            live_topic = str(live_info.get('topic_id') or '')
            if str(self._expected_peer) != record['peer'] or str(self._expected_topic_id or '') != str(record.get('topic_id') or ''):
                raise RuntimeError('当前会话或话题已改变')
            if live_peer and live_peer != str(record['peer']):
                raise RuntimeError('实时输入框目标与原草稿会话不一致')
            if live_topic != str(record.get('topic_id') or ''):
                raise RuntimeError('实时输入框话题与原草稿话题不一致')
            composer=await self._locate_active_composer(timeout=2000)
            current, current_plain, current_non_emoji_atoms, current_atoms = await self._composer_residue_info(composer)
            orig_cmp = _normalize_draft_cmp(record['text'])
            cur_cmp = _normalize_draft_cmp(current)
            if current.strip() or current_atoms:
                if (await composer.inner_html() == record['html']) or (cur_cmp == orig_cmp and not record.get('has_atoms') and not current_atoms):
                    backup.unlink(missing_ok=True)
                    return
                if not record.get('cut_completed'):
                    # Cut failed halfway before sending started; clear fragment and restore complete backup.
                    await self._focus_composer(composer)
                    await composer.press('ControlOrMeta+a')
                    await composer.press('Backspace')
                else:
                    auto = str(self._automation_text or '').strip()
                    cur = current_plain.strip()
                    cur_norm, auto_norm = _normalize_msg_text(cur), _normalize_msg_text(auto)
                    is_auto_residue = bool(auto_norm and cur_norm and not current_non_emoji_atoms and (cur_norm == auto_norm or auto_norm.startswith(cur_norm) or cur_norm.startswith(auto_norm + '@')))
                    if not is_auto_residue:
                        raise RuntimeError('输入框出现了新的草稿，已保留现有内容')
                    await self._focus_composer(composer);await composer.press('ControlOrMeta+a');await composer.press('Backspace')
            await self._focus_composer(composer)
            # Let Telegram's editor parse the same HTML/plain-text clipboard payload.
            await composer.evaluate("""(el,record)=>{
                const data=new DataTransfer();data.setData('text/html',record.html);data.setData('text/plain',record.text);
                el.dispatchEvent(new ClipboardEvent('paste',{bubbles:true,cancelable:true,clipboardData:data}));
            }""",record)
            await asyncio.sleep(.3)
            fallback = False
            _, after_paste_plain, after_paste_non_emoji, after_paste_atoms = await self._composer_residue_info(composer)
            if not after_paste_plain.strip() and record['text'].strip():
                await self.page.keyboard.insert_text(record['text'])
                fallback = True
                _, restored_plain, restored_non_emoji, restored_atoms = await self._composer_residue_info(composer)
            else:
                restored_plain, restored_non_emoji, restored_atoms = after_paste_plain, after_paste_non_emoji, after_paste_atoms
            if _normalize_draft_cmp(restored_plain) != orig_cmp:
                raise RuntimeError('编辑器恢复后的内容与原草稿不一致')
            need_atoms = bool(record.get('has_non_emoji_atoms', record.get('has_atoms'))) if fallback else bool(record.get('has_atoms'))
            if need_atoms and not (restored_non_emoji if fallback else restored_atoms):
                raise RuntimeError('原草稿包含表情或富文本元素，未能确认完整恢复')
            if fallback and any(tag in record['html'].lower() for tag in ('<strong','<em>','<a ','<code','custom-emoji','data-type="mention"')):
                raise RuntimeError('草稿文字已恢复，富文本格式需要核对')
            try:
                await composer.evaluate("el => el.dispatchEvent(new Event('input', {bubbles: true}))")
            except Exception:
                pass
            if hasattr(self.page, 'evaluate'):
                try:
                    conn_st = await self.page.evaluate(self._CONN_STATE_JS)
                    is_online = bool(conn_st.get('ready', True)) if isinstance(conn_st, dict) else True
                except Exception:
                    is_online = True
                if not is_online:
                    raise RuntimeError('当前浏览器处于离线或断连状态，无法确认草稿已同步到 Telegram 云端，已保留本地备份')
            await asyncio.sleep(1.6)  # Allow Telegram Web enough time to sync restored draft to cloud.
            backup.unlink(missing_ok=True)
            log.info('[%s] 已恢复原会话草稿',self.name)
        except Exception as error:
            warn_msg = f'原草稿恢复需核对：{error}；备份保留于 {backup}'
            self.last_draft_warning = '；'.join(filter(None, (self.last_draft_warning, warn_msg)))
            log.error('[%s] %s',self.name,warn_msg)

    async def _last_out_mid(self):
        """当前会话里我最后一条有效发出消息的 data-mid（优先锚定 _expected_peer 的 .chat.active 且排除 .is-error）。"""
        try:
            peer = str(self._expected_peer) if self._expected_peer is not None else ''
            return await self.page.evaluate(
                "(peer) => { const chats = [...document.querySelectorAll('.chat.active')].filter(c => c.checkVisibility());"
                " const root = (peer && chats.find(c => c.querySelector('.peer-title')?.dataset?.peerId === peer)) || chats[chats.length - 1] || document;"
                " const bs = [...root.querySelectorAll('.bubbles .bubble.is-out:not(.is-error)')].filter(b=>b.checkVisibility());"
                " return bs.length ? bs[bs.length - 1].getAttribute('data-mid') : null; }",
                peer,
            )
        except Exception:
            return None

    _CONN_STATE_JS = r"""() => {
        if (typeof navigator !== 'undefined' && navigator.onLine === false) return {ready: false, reason: 'offline'};
        const nodes = document.querySelectorAll('.sidebar-header, .chat-info, .connection-status, .topbar');
        for (const n of nodes) {
            if (!n || (typeof n.checkVisibility === 'function' && !n.checkVisibility())) continue;
            const txt = (n.innerText || '').trim();
            if (!txt) continue;
            if (/\b(?:Waiting for network|Connecting|Reconnecting)\b|等待网络|正在连接|重新连接/i.test(txt)) {
                return {ready: false, reason: txt.slice(0, 60)};
            }
        }
        return {ready: true};
    }"""

    async def _wait_connection_ready(self, timeout=10.0, *, raise_on_offline=False):
        """发送前短暂确认 Telegram 网页未处于断网/重连状态，避免卡死在临时发送气泡。"""
        if not self.page or not hasattr(self.page, 'evaluate'):
            return
        deadline = time.monotonic() + max(0.0, float(timeout or 0.0))
        logged_wait = False
        while True:
            try:
                st = await self.page.evaluate(self._CONN_STATE_JS)
            except Exception:
                return
            if not isinstance(st, dict) or st.get('ready') is not False:
                if logged_wait:
                    log.info('[%s] Telegram 网络连接已恢复，继续执行发送', self.name)
                return
            if time.monotonic() >= deadline:
                reason = st.get('reason') or 'connecting'
                if raise_on_offline and reason == 'offline':
                    err = RuntimeError('浏览器当前处于离线状态（无网络连接），已中止发送，本次未发送')
                    err.sent = False
                    err.uncertain = False
                    raise err
                log.warning('[%s] 等待 Telegram 网络重连超时（%s），仍尝试继续当前操作', self.name, reason)
                return
            if not logged_wait:
                log.info('[%s] 检测到 Telegram 正在重连/同步（%s），短暂等待就绪后再发送', self.name, st.get('reason') or 'connecting')
                logged_wait = True
            await asyncio.sleep(0.35)

    async def _track_sent_mid(self, pre_mid, timeout=15.0):
        """发送完成后登记这条消息的 data-mid 到 last_sent_mids。

        之后凡是气泡上 data-reply-to-mid 命中的 is-in 消息，都是
        **明确回复给我这条消息**的——判定签到结果只采信它们，
        群里别人发同样签到词得到的结果、群友互相回复的闲聊都不再混入。
        bot 随后删除我的消息也不影响：mid 在发出的瞬间就登记好了。
        """
        boundary = self._capture_by_chat.get(self._mids_chat, {})
        deadline = time.monotonic() + max(3.0, float(timeout or 15.0))
        existing = set(self.last_sent_mids)
        observed_ids = set()
        confirmed_aliases = set()
        self._last_send_confirmed_by_reply = False
        peer = str(boundary.get('peer') or '')
        private_chat = peer.isdigit()
        seen = set(str(m) for m in boundary.get('seen', ()))
        baseline_max_mid = int(boundary.get('max_mid') or 0)
        # Topic views may rebuild after Enter. Observe until an ID arrives, without
        # resending; the old three-second deadline ended while the view was loading.
        while time.monotonic() < deadline:
            if peer:
                observed = await self.page.evaluate(self._IN_COLLECT_JS, {'peer': peer, 'reset': False})
                cutoff = int(boundary.get('cutoff', time.time())) - 5
                items = observed.get('items', [])
                candidates = [record for record in items
                              if record.get('out') and str(record['mid']) not in seen
                              and str(record['mid']) not in existing
                              and (
                                  record.get('ts', 0) >= cutoff
                                  or (baseline_max_mid > 0 and _short_mid_float(peer, record.get('mid')) > baseline_max_mid)
                              )]
                failed_mids = {str(record['mid']) for record in candidates if record.get('failed')}
                if failed_mids:
                    observed_ids -= failed_mids
                    self.last_sent_mids -= failed_mids
                    restriction = await self.detect_send_restriction(since_ts=cutoff, check_popups=True)
                    reason = (restriction or {}).get('reason') or '消息发送失败（气泡出现发送失败标记 is-error）'
                    kind = (restriction or {}).get('kind')
                    if kind == 'frozen':
                        err = AccountFrozenError(reason)
                    elif kind in ('restricted', 'slow_mode', 'flood_or_restricted'):
                        err = ChatRestrictedError(reason)
                    else:
                        err = RuntimeError(reason)
                    if restriction:
                        err.restriction = dict(restriction)
                    err.sent = False
                    err.uncertain = False
                    raise err
                if candidates:
                    observed_ids.update(str(record['mid']) for record in candidates)
                    self.last_sent_mids.update(observed_ids)
                for old, new in observed.get('aliases', []):
                    old_s, new_s = str(old), str(new)
                    if old_s in observed_ids:
                        observed_ids.add(new_s)
                        self.last_sent_mids.add(new_s)
                        if '.' not in new_s:
                            confirmed_aliases.add(new_s)
                if any(not record.get('pending') for record in candidates) or confirmed_aliases:
                    return
                if observed_ids:
                    if private_chat and any(
                        not record.get('out') and not record.get('pending')
                        and str(record.get('mid', '')) not in seen
                        and (
                            record.get('ts', 0) >= cutoff
                            or (baseline_max_mid > 0 and _short_mid_int(peer, record.get('mid')) > baseline_max_mid)
                        )
                        for record in items
                    ):
                        # Bots in private chats frequently auto-delete our command in the same
                        # update batch as their reply before Web K upgrades the temporary mid.
                        self._last_send_confirmed_by_reply = True
                        return
                    if not private_chat:
                        out_map = {str(r.get('mid')): r for r in items if r.get('out')}
                        all_removed = all(bool((out_map.get(oid) or {}).get('removed')) for oid in observed_ids)
                        mod_notice = any(
                            not r.get('out') and str(r.get('mid', '')) not in seen
                            and (
                                r.get('ts', 0) >= cutoff
                                or (baseline_max_mid > 0 and _short_mid_int(peer, r.get('mid')) > baseline_max_mid)
                            )
                            and self._MODERATION_DELETE_NOTICE_RE.search(str(r.get('t') or ''))
                            for r in items
                        )
                        if all_removed or mod_notice:
                            own = self._self_peer
                            seen_expanded = _expand_peer_mids(peer, seen)
                            other_in_mids = _expand_peer_mids(peer, [x.get('mid') for x in items if not x.get('out') and x.get('mid')])
                            fast_reply = []
                            for r in items:
                                is_after = (
                                    r.get('ts', 0) >= cutoff
                                    or (baseline_max_mid > 0 and _short_mid_float(peer, r.get('mid')) > baseline_max_mid)
                                )
                                if r.get('out') or r.get('pending') or str(r.get('mid', '')) in seen or not is_after:
                                    continue
                                if self._MODERATION_DELETE_NOTICE_RE.search(str(r.get('t') or '')):
                                    continue
                                mentions = [str(m) for m in (r.get('mentions') or []) if m]
                                if mentions and (not own or any(m != str(own) for m in mentions)):
                                    continue
                                rm_val = str(r.get('rm') or '').strip()
                                if rm_val and (rm_val in seen_expanded or rm_val in other_in_mids):
                                    continue
                                if (own and mentions == [str(own)]) or bool(r.get('replyDeleted')) or bool(_EXPLICIT_RESULT.search(str(r.get('t') or ''))):
                                    fast_reply.append(r)
                            if fast_reply:
                                self._last_send_confirmed_by_reply = True
                                return
            mid = await self._last_out_mid()
            if not peer and mid and str(mid) != str(pre_mid):
                self.last_sent_mids.add(str(mid))
                return
            await asyncio.sleep(0.12)
        if not observed_ids:
            try:
                cutoff_chk = int(boundary.get('cutoff', time.time())) - 5
                restriction = await self.detect_send_restriction(since_ts=cutoff_chk, check_popups=True)
            except Exception:
                restriction = None
            if restriction:
                kind = restriction.get('kind')
                reason = restriction.get('reason') or '发送受限，消息未能发出'
                if kind == 'frozen':
                    r_err = AccountFrozenError(reason)
                elif kind in ('restricted', 'slow_mode', 'flood_or_restricted'):
                    r_err = ChatRestrictedError(reason)
                else:
                    r_err = RuntimeError(reason)
                r_err.restriction = dict(restriction)
                # 仅当气泡明确出现 .is-error 标记才确认未发出；其余弹窗/横幅可能发后触发，保守置待核对防重发
                if kind == 'send_error':
                    r_err.sent = False
                    r_err.uncertain = False
                else:
                    r_err.sent = None
                    r_err.uncertain = True
                raise r_err
        error = RuntimeError("仅捕获临时消息 ID，尚未确认服务器接收；请核对 Telegram，不要直接重发" if observed_ids else "未能登记新消息 ID，发送状态不明；请核对 Telegram，不要直接重发")
        error.sent = True
        error.uncertain = True
        raise error

    def _start_send_clock(self, capture_since=None):
        self.send_started_at = time.time()
        self.send_started_monotonic = time.monotonic()
        boundary = self._capture_by_chat.get(self._mids_chat)
        if boundary is not None:
            boundary.update(cutoff=self.send_started_at if capture_since is None else capture_since, sent_at=self.send_started_at)

    _SEL_SEND_BTN = (
        ".chat-input button.btn-send.send:not(.record):not(.edit):not(.schedule):not(.scheduled), "
        "button.btn-send.send:not(.record):not(.edit):not(.schedule):not(.scheduled), "
        ".chat-input .btn-send:not(.record):not(.edit):not(.schedule):not(.scheduled), "
        "button.send:not(.record):not(.edit):not(.schedule):not(.scheduled)"
    )

    async def _has_new_outgoing_since(self, pre_mid, capture_since):
        mid = await self._last_out_mid()
        if mid and str(mid) != str(pre_mid):
            return True
        boundary = self._capture_by_chat.get(self._mids_chat, {})
        peer = str(boundary.get('peer') or '')
        if not peer:
            return False
        seen = {str(m) for m in boundary.get('seen', ())}
        existing = set(self.last_sent_mids)
        cutoff = int(capture_since) - 5
        baseline_max_mid = int(boundary.get('max_mid') or 0)
        try:
            observed = await self.page.evaluate(self._IN_COLLECT_JS, {'peer': peer, 'reset': False})
        except Exception:
            return False
        return any(
            record.get('out')
            and str(record['mid']) not in seen
            and str(record['mid']) not in existing
            and (
                record.get('ts', 0) >= cutoff
                or (baseline_max_mid > 0 and _short_mid_float(peer, record.get('mid')) > baseline_max_mid)
            )
            for record in observed.get('items', [])
        )

    async def _click_send_button(self, on_dispatch=None, *, before_dispatch=None):
        if not self.page or not hasattr(self.page, 'query_selector_all'):
            return 'not_found'
        try:
            controls = await self.page.query_selector_all(self._SEL_SEND_BTN)
        except Exception:
            return 'not_found'
        target = None
        best_score = 0
        dispatched = False
        peer = str(self._expected_peer) if self._expected_peer is not None else ''
        try:
            for control in controls:
                try:
                    score = await control.evaluate("""(el, peer) => {
                        if (!el.checkVisibility()) return 0;
                        if (el.disabled || el.getAttribute('aria-disabled') === 'true') return 0;
                        const cls = el.classList;
                        if (cls.contains('record') || cls.contains('edit') || cls.contains('schedule') || cls.contains('scheduled')) return 0;
                        const chat = el.closest('.chat');
                        if (!chat) return 1;
                        if (!chat.classList.contains('active') || !chat.checkVisibility()) return 0;
                        if (peer) {
                            const titlePeer = chat.querySelector('.peer-title[data-peer-id]')?.getAttribute('data-peer-id') || '';
                            if (titlePeer === peer) return 3;
                            if (titlePeer && titlePeer !== peer) return 0;
                            const inputPeer = chat.querySelector('[data-peer-id]')?.getAttribute('data-peer-id') || '';
                            if (inputPeer === peer) return 3;
                            if (inputPeer && inputPeer !== peer) return 0;
                        }
                        return 2;
                    }""", peer)
                except Exception:
                    score = 0
                if isinstance(score, int) and score > best_score:
                    if target is not None:
                        await target.dispose()
                    target = control
                    best_score = score
                else:
                    await control.dispose()
            if target is None:
                return 'not_found'
            if before_dispatch is not None:
                await before_dispatch()
            if on_dispatch is not None:
                on_dispatch()
            dispatched = True
            await target.click(timeout=1500)
            return 'clicked'
        except Exception:
            return 'uncertain' if dispatched else 'not_found'
        finally:
            if target is not None:
                try:
                    await target.dispose()
                except Exception:
                    pass

    async def _raise_if_unsent_restricted(self, pre_mid, capture_since, composer=None):
        if await self._has_new_outgoing_since(pre_mid, capture_since):
            return
        restriction = await self.detect_send_restriction(since_ts=capture_since, check_popups=True)
        if not restriction:
            return
        kind = restriction.get('kind')
        reason = restriction.get('reason') or '发送被限制，消息未能发出'
        if kind == 'frozen':
            err = AccountFrozenError(reason)
        elif kind in ('restricted', 'slow_mode', 'flood_or_restricted'):
            err = ChatRestrictedError(reason)
        else:
            err = RuntimeError(reason)
        err.restriction = dict(restriction)
        # 防重发红线：一旦已经触发发送动作，仅明确出现 .is-error 气泡（send_error）才能确认 0 发送；
        # 其余发后慢速/限流/冻结横幅可能发生在消息发出之后，必须保守置待核对严禁回滚当日标记或触发重发
        if self._dispatch_attempted and kind != 'send_error':
            err.sent = None
            err.uncertain = True
        else:
            await self._clear_unsent_automation_text(composer)
            err.sent = False
            err.uncertain = False
        raise err

    async def _assert_pre_send_unrestricted(self):
        restriction = await self.detect_send_restriction(since_ts=None, check_popups=False)
        if not restriction:
            return
        kind = restriction.get('kind')
        reason = restriction.get('reason') or '当前会话限制发言，本次未发送'
        if kind == 'frozen':
            err = AccountFrozenError(reason)
        elif kind in ('restricted', 'slow_mode'):
            err = ChatRestrictedError(reason)
        else:
            err = RuntimeError(reason)
        err.sent = False
        err.uncertain = False
        err.restriction = dict(restriction)
        raise err

    async def _read_composer_dom_text(self, composer):
        """Read typed text directly from the composer DOM node (restoring <img alt> emoji)."""
        if composer is None or not hasattr(composer, 'evaluate'):
            return None
        try:
            raw = await composer.evaluate(self._EXTRACT_COMPOSER_TEXT_JS, True)
            return str(raw or '')
        except Exception:
            return None

    async def _read_composer_raw_text(self, composer):
        """Read untrimmed composer DOM text; returns None for mocks without evaluate, False on real DOM errors."""
        if composer is None or not hasattr(composer, 'evaluate'):
            return None
        try:
            raw = await composer.evaluate(self._EXTRACT_COMPOSER_TEXT_JS, False)
            return str(raw or '')
        except Exception:
            return False

    async def send_text(self, text):
        self._dispatch_attempted = False
        await self._assert_media_clear()
        await self.assert_destination(require_composer=True)
        if not text or not str(text).strip():
            raise ValueError("签到文字不能为空")
        if await self._composer_text():
            raise RuntimeError("目标输入框已有草稿，已保留草稿并停止发送")
        await self._assert_pre_send_unrestricted()
        self._automation_text = str(text)
        composer = await self._focus_composer()
        if self._expected_peer is not None and self.page is not None and hasattr(self.page, 'evaluate'):
            try:
                focused_peer = await self.page.evaluate(
                    "() => { const a = document.activeElement; return a?.getAttribute?.('data-peer-id') || a?.closest?.('[data-peer-id]')?.getAttribute?.('data-peer-id') || ''; }"
                )
                if focused_peer and str(focused_peer) != str(self._expected_peer):
                    raise RuntimeError(f"当前聚焦输入框属于会话 {focused_peer}，与目标会话 {self._expected_peer} 不符；已中止发送")
            except RuntimeError:
                raise
            except Exception:
                pass
        pre_mid = await self._last_out_mid()
        norm_text = str(text).replace("\r\n", "\n").replace("\r", "\n")
        for index, line in enumerate(norm_text.split("\n")):
            if index:
                await self.page.keyboard.press("Shift+Enter")
            await self.page.keyboard.type(line, delay=random_delay(30, 80))
        # 严格 0 发送阶段核对输入完整性，避免失焦或遮罩导致残缺口令被发出
        expected_norm = _normalize_msg_text(norm_text)
        typed_dom = await self._read_composer_dom_text(composer)
        if typed_dom is not None and _normalize_msg_text(typed_dom) != expected_norm:
            log.warning('[%s] 输入框内容与预期不一致，清理浮层并重填一次', self.name)
            await self._dismiss_transient_overlays()
            composer = await self._focus_composer(composer)
            if hasattr(composer, 'press'):
                await composer.press('ControlOrMeta+a')
                await composer.press('Backspace')
            for index, line in enumerate(norm_text.split("\n")):
                if index:
                    await self.page.keyboard.press("Shift+Enter")
                await self.page.keyboard.type(line, delay=random_delay(20, 45))
            typed_dom = await self._read_composer_dom_text(composer)
            if typed_dom is not None and _normalize_msg_text(typed_dom) != expected_norm:
                await self._clear_unsent_automation_text(composer)
                err_incomplete = RuntimeError("输入框写入内容不完整（可能焦点丢失或被浮层遮挡），已中止发送，本次未发送")
                err_incomplete.sent = False
                err_incomplete.uncertain = False
                raise err_incomplete
        await self.assert_destination(require_composer=True)
        await self._wait_connection_ready(raise_on_offline=True)
        await self._arm_popup_capture()

        before_send_called = False

        async def _ensure_before_send():
            nonlocal before_send_called
            if not before_send_called and self.before_send:
                before_send_called = True
                await self.before_send()

        def _mark_dispatched():
            self._dispatch_attempted = True

        async def _invoke_click_send_button():
            click_fn = self._click_send_button
            if getattr(click_fn, '__func__', None) is WebEngine._click_send_button:
                return await click_fn(on_dispatch=_mark_dispatched, before_dispatch=_ensure_before_send)
            return await click_fn(on_dispatch=_mark_dispatched)

        try:
            capture_since = time.time()
            # 确认命中有效发送按钮后再落盘检查点并标记派发，避免未找到按钮误锁未发状态
            has_send_btn_probe = bool(self.page and hasattr(self.page, 'query_selector_all'))
            btn_state = await _invoke_click_send_button()
            if btn_state == 'not_found' and has_send_btn_probe:
                for _ in range(16):
                    await asyncio.sleep(0.06)
                    btn_state = await _invoke_click_send_button()
                    if btn_state != 'not_found':
                        break
            clicked_btn = btn_state == 'clicked'
            uncertain_btn = btn_state == 'uncertain'
            if btn_state in ('clicked', 'uncertain'):
                self._start_send_clock(capture_since)
                for _ in range(25):
                    await asyncio.sleep(.1)
                    if not await self._composer_text() or await self._has_new_outgoing_since(pre_mid, capture_since):
                        await self._track_sent_mid(pre_mid)
                        return

            has_new_out = await self._has_new_outgoing_since(pre_mid, capture_since)
            if btn_state in ('clicked', 'uncertain') and has_new_out:
                await self._track_sent_mid(pre_mid)
                return
            if uncertain_btn:
                await self._raise_if_unsent_restricted(pre_mid, capture_since, composer)
                error = RuntimeError("点击发送按钮时发生异常，发送状态待核对；请先核对 Telegram，不要重发")
                error.sent = error.uncertain = True
                raise error

            # 如果已经成功点击了发送按钮，严禁再走键盘 Enter 二次提交，以防高负载慢网下重复发送
            if clicked_btn:
                await self._raise_if_unsent_restricted(pre_mid, capture_since, composer)
                for _ in range(20):
                    await asyncio.sleep(.1)
                    if not await self._composer_text() or await self._has_new_outgoing_since(pre_mid, capture_since):
                        await self._track_sent_mid(pre_mid)
                        return
                await self._raise_if_unsent_restricted(pre_mid, capture_since, composer)
                error = RuntimeError("已点击发送按钮但输入框尚未清空，发送状态待核对；请先核对消息，勿直接重复发送")
                error.sent = error.uncertain = True
                raise error

            # btn_state == 'not_found'：从未点过发送按钮时才允许键盘 Enter
            try:
                cur_text = (await self._composer_text()).strip()
            except Exception:
                cur_text = ''
            if not cur_text and await self._has_new_outgoing_since(pre_mid, capture_since):
                await self._track_sent_mid(pre_mid)
                return
            await self._raise_if_unsent_restricted(pre_mid, capture_since, composer)
            if not cur_text:
                dom_text = await self._read_composer_dom_text(composer)
                if dom_text is None and hasattr(composer, 'inner_text'):
                    try:
                        dom_text = (await composer.inner_text()).strip()
                    except Exception:
                        dom_text = ''
                dom_text = str(dom_text or '').strip()
                if not dom_text:
                    try:
                        await self._focus_composer(composer)
                        for index, line in enumerate(norm_text.split("\n")):
                            if index:
                                await self.page.keyboard.press("Shift+Enter")
                            await self.page.keyboard.type(line, delay=random_delay(15, 35))
                        cur_text = (await self._composer_text()).strip()
                        if not cur_text:
                            dom_text = str((await self._read_composer_dom_text(composer)) or '').strip()
                            if not dom_text and hasattr(composer, 'inner_text'):
                                dom_text = (await composer.inner_text()).strip()
                    except Exception:
                        cur_text = ''
                    if not cur_text and not dom_text:
                        err_empty = RuntimeError("输入框未能写入待发送文字，本次未发送，请检查焦点状态")
                        err_empty.sent = False
                        err_empty.uncertain = False
                        raise err_empty

            enter_pressed = False
            raw_before_enter = await self._read_composer_raw_text(composer)
            try:
                if cur_text and _normalize_msg_text(cur_text) != _normalize_msg_text(norm_text) and hasattr(composer, 'press'):
                    await self._focus_composer(composer)
                    await composer.press('ControlOrMeta+a')
                    await composer.press('Backspace')
                    for index, line in enumerate(norm_text.split("\n")):
                        if index:
                            await self.page.keyboard.press("Shift+Enter")
                        await self.page.keyboard.type(line, delay=random_delay(15, 35))
                    raw_before_enter = await self._read_composer_raw_text(composer)
                elif hasattr(composer, 'focus'):
                    await self._dismiss_transient_overlays()
                    await composer.focus()
                # 若输入 `/` 口令触发了命令自动补全浮层，先按 Escape 收起避免 Enter 误选其他命令
                if hasattr(self.page, 'evaluate'):
                    try:
                        has_ac = await self.page.evaluate(r"""() => [...document.querySelectorAll('.autocomplete-peer-helper, .autocomplete-helper')].some(el => el.checkVisibility && el.checkVisibility())""")
                        if has_ac and hasattr(self.page, 'keyboard'):
                            await self.page.keyboard.press('Escape')
                            await asyncio.sleep(0.08)
                    except Exception:
                        pass
                if await self._has_new_outgoing_since(pre_mid, capture_since):
                    await self._track_sent_mid(pre_mid)
                    return
                await _ensure_before_send()
                _mark_dispatched()
                enter_pressed = True
                await self.page.keyboard.press("Enter")
            except Exception as original:
                if enter_pressed:
                    error = RuntimeError('发送按键结果待核对，请先核对消息，不要直接重发')
                    error.sent = error.uncertain = True
                    raise error from original
                raise
            self._start_send_clock(capture_since)
            for _ in range(20):
                await asyncio.sleep(.1)
                if not await self._composer_text() or await self._has_new_outgoing_since(pre_mid, capture_since):
                    await self._track_sent_mid(pre_mid)
                    return
            if not await self._has_new_outgoing_since(pre_mid, capture_since):
                cur_after_enter = (await self._composer_text()).strip()
                raw_after_enter = await self._read_composer_raw_text(composer)
                # 仅当确认 Enter 实际新增了换行（说明账号启用 Ctrl+Enter 发送，Enter 确实未触发发送）
                # 或纯无 DOM mock（raw_before_enter is None）才回退点击发送按钮；DOM 读取异常（False）严禁二次提交
                enter_inserted_newline = (
                    raw_before_enter is None
                    or (
                        isinstance(raw_before_enter, str)
                        and isinstance(raw_after_enter, str)
                        and raw_after_enter.count('\n') > raw_before_enter.count('\n')
                    )
                )
                if enter_inserted_newline and _normalize_msg_text(cur_after_enter) == _normalize_msg_text(norm_text):
                    retry_btn = await self._click_send_button(on_dispatch=_mark_dispatched)
                    if retry_btn in ('clicked', 'uncertain'):
                        self._start_send_clock(capture_since)
                        if retry_btn == 'uncertain':
                            for _ in range(20):
                                await asyncio.sleep(.1)
                                if not await self._composer_text() or await self._has_new_outgoing_since(pre_mid, capture_since):
                                    await self._track_sent_mid(pre_mid)
                                    return
                            await self._raise_if_unsent_restricted(pre_mid, capture_since, composer)
                            error = RuntimeError("发送按钮状态不明，请先核对消息，不要重发")
                            error.sent = error.uncertain = True
                            raise error

            for _ in range(20):
                await asyncio.sleep(.1)
                if not await self._composer_text() or await self._has_new_outgoing_since(pre_mid, capture_since):
                    await self._track_sent_mid(pre_mid)
                    return
            await self._raise_if_unsent_restricted(pre_mid, capture_since, composer)
            error = RuntimeError("发送状态不明，输入框尚未清空；请先核对消息，勿直接重复发送")
            error.sent = error.uncertain = True
            raise error
        except (AccountFrozenError, ChatRestrictedError, LoginRequiredError):
            raise
        except Exception as send_err:
            if self._dispatch_attempted and getattr(send_err, 'sent', None) is not False and not getattr(send_err, 'uncertain', False):
                wrapped = RuntimeError(f'已触发发送后出现异常，发送状态待核对；请先核对 Telegram，勿重复发送（{send_err}）')
                wrapped.sent = True if getattr(send_err, 'sent', None) is True else None
                wrapped.uncertain = True
                raise wrapped from send_err
            raise

    MEDIA_PREVIEW_SELECTOR = '.popup.popup-new-media:visible, .popup.popup-send-photo:visible'

    async def _assert_media_clear(self):
        if await self.page.locator(self.MEDIA_PREVIEW_SELECTOR).count():
            raise RuntimeError('存在未关闭的图片预览，请先在 Telegram 处理；未执行新的发送或会话切换')

    async def _media_control(self, preview, selectors, label, timeout=2000):
        deadline = time.monotonic() + timeout / 1000
        while time.monotonic() < deadline:
            for selector in selectors:
                controls = await preview.query_selector_all(selector)
                found = None
                for control in controls:
                    if found is None and await control.is_visible() and await control.is_enabled():
                        found = control
                    else:
                        await control.dispose()
                if found is not None:
                    return found
            await asyncio.sleep(min(.1, max(0, deadline - time.monotonic())))
        raise RuntimeError(f'图片预览的{label}不可用，未执行发送')

    async def _dismiss_media_preview(self):
        """Dismiss only the preview opened by this image attempt, before draft restore."""
        preview = self._media_preview
        close = None
        try:
            if self.page is None or (hasattr(self.page, 'is_closed') and self.page.is_closed()):
                return
            if preview is None and self._media_upload_started:
                popup = self.page.locator(self.MEDIA_PREVIEW_SELECTOR)
                if await popup.count() == 1:
                    preview = await popup.element_handle()
            if preview is None or not await preview.is_visible():
                return
            close = await preview.query_selector('button.popup-close, .popup-close')
            if close is None:
                raise RuntimeError('图片预览缺少关闭控件')
            await close.click(timeout=1500)
            await preview.wait_for_element_state('hidden',timeout=2000)
        except Exception:
            if self.page is not None and not (hasattr(self.page, 'is_closed') and self.page.is_closed()):
                warning = '本轮图片预览未能关闭，请在 Telegram 核对；已停止后续会话切换'
                self.last_draft_warning = '；'.join(filter(None,(self.last_draft_warning,warning)))
        finally:
            if close is not None:
                try:
                    await close.dispose()
                except Exception:
                    pass
            if preview is not None:
                try:
                    await preview.dispose()
                except Exception:
                    pass
            self._media_preview = None
            self._media_upload_started = False

    async def _open_attach(self):
        """点开附件菜单（K 版发图要先展开它）。"""
        try:
            el = await self._first(['attach-menu-button','.attach-file',"[aria-label='Chat.Input.Attach']"],timeout=2000)
            await el.click(timeout=1500)
            return True
        except Exception:
            return False

    async def send_image(self, image_path, caption):
        self._dispatch_attempted = False
        await self._assert_media_clear()
        self._media_preview = None
        self._media_upload_started = self._media_dispatch_attempted = False
        try:
            return await self._send_image(image_path,caption)
        except (AccountFrozenError, ChatRestrictedError, LoginRequiredError):
            raise
        except Exception as error:
            if self._media_dispatch_attempted and getattr(error, 'sent', None) is not False and not getattr(error, 'uncertain', False):
                wrapped = RuntimeError(f'已触发图片发送后出现异常，发送状态待核对；请先核对 Telegram，勿重复发送（{error}）')
                wrapped.sent = True if getattr(error, 'sent', None) is True else None
                wrapped.uncertain = True
                raise wrapped from error
            raise
        finally:
            task = asyncio.create_task(self._dismiss_media_preview())
            cancelled = False
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    cancelled = True
            if cancelled:
                raise asyncio.CancelledError()

    async def _send_image(self, image_path, caption):
        """发图片（可带文字）。

        K 版**不能**直接 set_input_files —— 实测初始 input[type=file] 存在但传文件
        不产生任何预览。必须走：点附件按钮 → 点「图片或视频」→ 捕获文件选择框 →
        在预览层的「添加说明」里填字 → 点预览层的发送按钮。
        """
        await self.assert_destination(require_composer=True)
        await self._assert_pre_send_unrestricted()
        self._automation_text = str(caption) if caption else None
        path = resolve_image_path(image_path)
        if not path.is_file():
            raise FileNotFoundError(f"图片不存在：{path}")
        if path.suffix.lower() not in _ALLOWED_IMAGE_EXTS:
            raise ValueError(f"不支持的图片格式（仅支持常见图片文件）：{path.suffix or path.name}")
        pre_mid = await self._last_out_mid()

        # 1) 展开附件菜单 + 选中「图片或视频」，捕获文件选择框
        await self._dismiss_transient_overlays()
        try:
            async with self.page.expect_file_chooser(timeout=10000) as fc_info:
                if not await self._open_attach():
                    raise RuntimeError("找不到附件按钮")
                menu = await self._first([
                    ".btn-menu-item:has-text('图片或视频')",
                    ".btn-menu-item:has-text('相片或影片')",
                    ".btn-menu-item:has-text('圖片或影片')",
                    ".btn-menu-item:has-text('Photo or Video')",
                    ".btn-menu-item:has([data-i18n='Chat.Input.Attach.PhotoOrVideo'])",
                    ".btn-menu-item:has(.tgico-image)",
                ], timeout=2500)
                await menu.click(timeout=1500)
            chooser = await fc_info.value
            self._media_upload_started = True
            await chooser.set_files(str(path))
        except Exception as e:
            raise RuntimeError(f"选择图片失败：{type(e).__name__}: {e}")

        # 2) 等预览层出现（这是「图片真的进来了」的唯一可靠信号）
        popup = await self._first([self.MEDIA_PREVIEW_SELECTOR],timeout=7000)
        preview = self._media_preview = await popup.element_handle()
        if preview is None:
            raise RuntimeError('图片预览已关闭，未执行发送')

        # 3) 说明文字填到预览层的输入框里（主输入框此时不是发送目标）
        if caption:
            norm_caption = str(caption).replace("\r\n", "\n").replace("\r", "\n")
            el = await self._media_control(preview,['[contenteditable="true"]','textarea','input[placeholder]'],'说明输入框')
            try:
                await el.click(timeout=1500)
                for index, line in enumerate(norm_caption.split("\n")):
                    if index:
                        await self.page.keyboard.press("Shift+Enter")
                    await self.page.keyboard.type(line, delay=random_delay(30, 80))
                cap_dom = await self._read_composer_dom_text(el)
                if cap_dom is not None and _normalize_msg_text(cap_dom) != _normalize_msg_text(norm_caption):
                    log.warning('[%s] 图片说明写入内容不完整，重填一次', self.name)
                    await el.click(timeout=1500)
                    await self.page.keyboard.press("ControlOrMeta+a")
                    await self.page.keyboard.press("Backspace")
                    for index, line in enumerate(norm_caption.split("\n")):
                        if index:
                            await self.page.keyboard.press("Shift+Enter")
                        await self.page.keyboard.type(line, delay=random_delay(20, 45))
                    cap_dom = await self._read_composer_dom_text(el)
                    if cap_dom is not None and _normalize_msg_text(cap_dom) != _normalize_msg_text(norm_caption):
                        err_cap = RuntimeError("图片说明文字写入不完整，已中止发送，本次未发送")
                        err_cap.sent = False
                        err_cap.uncertain = False
                        raise err_cap
            finally:
                await el.dispose()

        await self.assert_destination(require_composer=True)
        await self._wait_connection_ready(raise_on_offline=True)
        await self._arm_popup_capture()
        # 4) 点预览层的发送按钮（Enter 在预览层不保证触发）
        btn = await self._media_control(preview,['.simple-message-input-confirm','.btn-send','.btn-primary'],'发送按钮')
        try:
            if self.before_send:
                await self.before_send()
            capture_since = time.time()
            self._media_dispatch_attempted = True
            self._dispatch_attempted = True
            await btn.click(timeout=2000)
        finally:
            await btn.dispose()
        self._start_send_clock(capture_since)

        # 5) 验证预览层消失 = 已发出
        try:
            await preview.wait_for_element_state('hidden',timeout=6000)
        except Exception as error:
            await self._raise_if_unsent_restricted(pre_mid, capture_since)
            err = RuntimeError('图片发送结果待核对，请先核对消息，不要直接重发')
            err.sent = err.uncertain = True
            raise err from error
        await self._track_sent_mid(pre_mid, timeout=25.0)

    _ARM_POPUP_CAPTURE_JS = r"""() => {
        const clean = v => String(v || '').replace(/[\u200b-\u200f\uFEFF\uFE0E\uFE0F\uE000-\uF8FF]/g, '').trim();
        const visible = el => el?.checkVisibility?.() && el.getBoundingClientRect().height > 0;
        if (window.__checkinPopupCapture?.observer) window.__checkinPopupCapture.observer.disconnect();
        const preToasts = new WeakSet([...document.querySelectorAll('.toast')].filter(visible));
        const preDialogs = new WeakSet([...document.querySelectorAll('.popup-confirmation')].filter(visible));
        const preErrors = new WeakSet(document.querySelectorAll('.bubbles .bubble.is-out.is-error'));
        const cap = {toasts: [], preToasts, preDialogs, preErrors, observer: null};
        const recordToast = el => {
            if (!el?.matches?.('.toast') || preToasts.has(el)) return;
            const text = clean(el.innerText || el.textContent);
            if (text && !cap.toasts.includes(text)) cap.toasts.push(text);
        };
        cap.observer = new MutationObserver(mutations => {
            for (const m of mutations) {
                for (const node of m.addedNodes) {
                    if (node.nodeType !== 1) continue;
                    recordToast(node);
                    if (node.querySelectorAll) node.querySelectorAll('.toast').forEach(recordToast);
                }
                const target = m.target.nodeType === 1 ? m.target : m.target.parentElement;
                if (target) recordToast(target.closest('.toast'));
            }
        });
        cap.observer.observe(document.body, {subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ['class', 'style']});
        window.__checkinPopupCapture = cap;
    }"""

    async def _arm_popup_capture(self):
        if not self.page or not hasattr(self.page, 'evaluate'):
            return
        try:
            await self.page.evaluate(self._ARM_POPUP_CAPTURE_JS)
            self._popup_capture_armed = True
        except Exception:
            pass

    async def _disarm_popup_capture(self):
        if not getattr(self, '_popup_capture_armed', False) or not self.page or not hasattr(self.page, 'evaluate'):
            self._popup_capture_armed = False
            return
        try:
            await asyncio.wait_for(
                self.page.evaluate(
                    "() => { if (window.__checkinPopupCapture?.observer) { "
                    "window.__checkinPopupCapture.observer.disconnect(); "
                    "window.__checkinPopupCapture.observer = null; } }"
                ),
                timeout=0.2,
            )
        except Exception:
            pass
        finally:
            self._popup_capture_armed = False

    _CLICK_BUTTON_JS = r"""({peer, allowed, privateChat, own, cutoff, baselineMaxMid=0, seen, textPart, selectors}) => {
        const normalize = v => String(v || '').replace(/[\u200b-\u200f\uFEFF\uFE0E\uFE0F\uE000-\uF8FF]/g, '').replace(/\s+/g, ' ').trim();
        const shortMid = (p, m) => {
            const s = String(m || '').trim();
            if (!/^\d+$/.test(s)) return 0;
            const n = Number(s);
            return (String(p || '').startsWith('-') && n >= 4294967296) ? (n - 4294967296) : n;
        };
        const needle = normalize(textPart);
        const allowedSet = new Set(allowed.map(String));
        const seenSet = new Set(seen.map(String));
        const activeChats = [...document.querySelectorAll('.chat.active')].filter(c => c.checkVisibility());
        const root = activeChats.find(c => c.querySelector('.peer-title')?.dataset?.peerId === peer) || activeChats[0] || document;
        const bubbles = [...root.querySelectorAll('.bubbles .bubble.is-in')];
        const labelOf = btn => {
            const clone = (btn.querySelector('.reply-markup-button-text') || btn).cloneNode(true);
            clone.querySelectorAll('img[alt]').forEach(img => img.replaceWith(img.alt));
            clone.querySelectorAll('[data-sticker-emoji]').forEach(n => n.replaceWith(n.dataset.stickerEmoji || ''));
            return normalize(clone.textContent);
        };
        for (let i = bubbles.length - 1; i >= 0; i--) {
            const b = bubbles[i];
            if (peer && b.dataset.peerId && b.dataset.peerId !== peer) continue;
            const mid = b.getAttribute('data-mid');
            const stamp = Number(b.getAttribute('data-timestamp') || 0);
            const replyTo = b.getAttribute('data-reply-to-mid')
                || b.dataset?.replyToMid
                || b.querySelector('.reply[data-mid]')?.getAttribute('data-mid')
                || (b.message?.reply_to?.reply_to_msg_id != null ? String(b.message.reply_to.reply_to_msg_id) : null)
                || (b.message?.replyToMsgId != null ? String(b.message.replyToMsgId) : null)
                || (b.message?.reply_to_mid != null ? String(b.message.reply_to_mid) : null)
                || null;
            const mentions = own ? [...new Set([...b.querySelectorAll('[data-follow], a.mention[data-peer-id], a[href^="tg://user?id="]')].map(e => e.getAttribute('data-follow') || e.getAttribute('data-peer-id') || (e.getAttribute('href') || '').replace(/^tg:\/\/user\?id=/, '')).filter(id => /^\d+$/.test(id)))] : [];
            const mentionSelf = Boolean(own && !privateChat && mentions.length === 1 && mentions[0] === String(own));
            const newerByMid = Boolean(baselineMaxMid > 0 && shortMid(peer, mid) > baselineMaxMid);
            const related = (replyTo && allowedSet.has(String(replyTo))) || ((privateChat || mentionSelf) && (stamp >= Math.floor(cutoff) - 5 || newerByMid));
            if (!related || (mid && seenSet.has(String(mid)))) continue;
            const btns = [...b.querySelectorAll(selectors)].filter(el =>
                el.checkVisibility() && !el.parentElement?.closest(selectors)
                && !el.matches('[disabled], [aria-disabled="true"], .is-disabled')
            );
            const picked = btns.find(btn => labelOf(btn) === needle) || btns.find(btn => labelOf(btn).includes(needle));
            if (picked) {
                const isLink = picked.classList.contains('is-link') || !!picked.getAttribute('href') || !!picked.querySelector('.reply-markup-button-icon, a[href], [href]');
                return {el: picked, mid: mid ? String(mid) : null, ts: stamp, isLink};
            }
        }
        return null;
    }"""

    async def click_button(self, text_part, timeout=25):
        await self.assert_destination()
        self._last_button_mid = None
        self._last_button_initial_text = None
        self._last_button_initial_buttons = None
        boundary = self._capture_by_chat.get(self._mids_chat, {})
        cutoff = boundary.get("cutoff", time.time())
        deadline = time.monotonic() + timeout
        selectors = ", ".join(SEL_BTN_ROW)
        peer_str = str(self._expected_peer or "")
        while time.monotonic() < deadline:
            await self.assert_destination()
            observed = await self.page.evaluate(self._IN_COLLECT_JS, {"peer": peer_str, "reset": False})
            for old, new in observed.get("aliases", []):
                if str(old) in self.last_sent_mids:
                    self.last_sent_mids.add(str(new))
                if self._active_mids is not None and str(old) in self._active_mids:
                    self._active_mids.add(str(new))
            private = bool(peer_str and peer_str.isdigit())
            allowed = self._active_mids if self._active_mids is not None else self.last_sent_mids
            if not any('.' not in str(m) for m in allowed) and boundary.get('sent_at'):
                recovered = await self.recover_sent_mids(boundary, self._automation_text)
                if recovered.get('sent_mids'):
                    self.last_sent_mids.update(recovered['sent_mids'])
                    if self._active_mids is not None:
                        self._active_mids.update(recovered['sent_mids'])
                    allowed = self._active_mids if self._active_mids is not None else self.last_sent_mids
            handle = await self.page.evaluate_handle(self._CLICK_BUTTON_JS, {
                "peer": peer_str,
                "allowed": sorted(_expand_peer_mids(peer_str, allowed)),
                "privateChat": private,
                "own": self._self_peer,
                "cutoff": cutoff,
                "baselineMaxMid": int(boundary.get("max_mid") or 0),
                "seen": sorted(str(x) for x in boundary.get("seen", ())),
                "textPart": text_part,
                "selectors": selectors,
            })
            try:
                is_null = await handle.evaluate("v => !v")
                if not is_null:
                    meta = await handle.evaluate("v => ({mid: v.mid, ts: v.ts, isLink: v.isLink})")
                    if meta.get("isLink"):
                        raise RuntimeError("匹配到网址按钮，已停止自动点击")
                    el_handle = await handle.get_property("el")
                    try:
                        button = el_handle.as_element()
                        if button:
                            if meta.get("mid"):
                                self._last_button_mid = str(meta["mid"])
                                try:
                                    fresh_obs = await self.page.evaluate(self._IN_COLLECT_JS, {"peer": peer_str, "reset": False})
                                except Exception:
                                    fresh_obs = observed
                                btn_mid_set = _expand_peer_mids(peer_str, [self._last_button_mid])
                                rec = next((r for r in (fresh_obs or observed).get("items", []) if str(r.get("mid")) in btn_mid_set), None)
                                if rec is not None:
                                    self._last_button_initial_text = rec.get("t")
                                    self._last_button_initial_buttons = list(rec.get("btns") or [])
                            try:
                                await button.evaluate("el => el.scrollIntoView({block: 'nearest'})")
                            except Exception:
                                pass
                            if meta.get("ts") and 0 <= time.time() - float(meta["ts"]) < 0.4:
                                await asyncio.sleep(min(0.18, max(0, deadline - time.monotonic())))
                            await self._dismiss_transient_overlays()
                            await self.assert_destination()
                            await self._wait_connection_ready(raise_on_offline=True)
                            await self._arm_popup_capture()
                            clicked_now = False
                            try:
                                await button.click(timeout=max(100, int((deadline - time.monotonic()) * 1000)))
                                clicked_now = True
                            except Exception as click_err:
                                if 'not attached to the DOM' not in str(click_err):
                                    click_err.uncertain = True
                                    raise
                            if clicked_now:
                                self.send_started_monotonic = time.monotonic()
                                if meta.get("mid") and self._active_mids is not None:
                                    self._active_mids.add(meta["mid"])
                                return True
                    finally:
                        await el_handle.dispose()
            finally:
                await handle.dispose()
            await asyncio.sleep(min(.25, max(0, deadline - time.monotonic())))
        return False

    _EXISTING_BUTTON_JS = r"""({peer, mid, label, earliest, selectors}) => {
        const normalize = value => String(value || '').replace(/[\u200b-\u200f\uFEFF\uFE0E\uFE0F\uE000-\uF8FF]/g,'').replace(/\s+/g,' ').trim();
        const btnText = el => {
            const text = (el.querySelector('.reply-markup-button-text') || el).cloneNode(true);
            text.querySelectorAll('img[alt]').forEach(img => img.replaceWith(img.alt));
            text.querySelectorAll('[data-sticker-emoji]').forEach(n => n.replaceWith(n.dataset.stickerEmoji || ''));
            return normalize(text.textContent);
        };
        const isSafeButton = el => el.matches('button:not([href], [disabled], [aria-disabled="true"], .is-disabled)') &&
            !el.querySelector('.reply-markup-button-icon, a, [href]');
        const needle = normalize(label);
        if (!needle) return null;
        const matchMid = (bMid, target) => {
            if (!target) return true;
            const s = String(bMid || ''), t = String(target);
            if (s === t) return true;
            if (String(peer || '').startsWith('-') && /^\d+$/.test(t)) {
                const n = Number(t);
                if (n < 4294967296) return s === String(4294967296 + n);
                return s === String(n - 4294967296);
            }
            return false;
        };
        const activeChats = [...document.querySelectorAll('.chat.active')].filter(c => c.checkVisibility());
        const root = activeChats.find(c => c.querySelector('.peer-title')?.dataset?.peerId === peer) || activeChats[0] || document;
        const rows = [...root.querySelectorAll('.bubbles .bubble.is-in[data-mid]')].filter(b =>
            b.dataset.peerId === peer && b.checkVisibility() &&
            (mid ? matchMid(b.dataset.mid, mid) : (!earliest || Number(b.dataset.timestamp) >= earliest - 5)));
        const collect = predicate => rows.flatMap(b => [...b.querySelectorAll(selectors)].filter(el =>
            el.checkVisibility() && !el.parentElement?.closest(selectors) && isSafeButton(el) && predicate(btnText(el))
        ).map(el => ({el, mid: Number(b.dataset.mid), ts: Number(b.dataset.timestamp || 0)})))
            .sort((a, b) => b.ts - a.ts || b.mid - a.mid);
        let found = collect(t => t === needle);
        if (!found.length && needle.length >= 2) found = collect(t => t.includes(needle));
        if (!found.length || found[1]?.mid === found[0].mid) return null;
        return found[0].el;
    }"""

    _EXISTING_BUTTON_DIAG_JS = r"""({peer, mid, label, earliest, selectors}) => {
        const normalize = value => String(value || '').replace(/[\u200b-\u200f\uFEFF\uFE0E\uFE0F\uE000-\uF8FF]/g,'').replace(/\s+/g,' ').trim();
        const btnText = el => {
            const text = (el.querySelector('.reply-markup-button-text') || el).cloneNode(true);
            text.querySelectorAll('img[alt]').forEach(img => img.replaceWith(img.alt));
            text.querySelectorAll('[data-sticker-emoji]').forEach(n => n.replaceWith(n.dataset.stickerEmoji || ''));
            return normalize(text.textContent);
        };
        const isSafeButton = el => el.matches('button:not([href], [disabled], [aria-disabled="true"], .is-disabled)') &&
            !el.querySelector('.reply-markup-button-icon, a, [href]');
        const needle = normalize(label);
        const matchMid = (bMid, target) => {
            if (!target) return true;
            const s = String(bMid || ''), t = String(target);
            if (s === t) return true;
            if (String(peer || '').startsWith('-') && /^\d+$/.test(t)) {
                const n = Number(t);
                if (n < 4294967296) return s === String(4294967296 + n);
                return s === String(n - 4294967296);
            }
            return false;
        };
        const exactPred = t => t === needle;
        const partialPred = t => needle.length >= 2 && t.includes(needle);
        const activeChats = [...document.querySelectorAll('.chat.active')].filter(c => c.checkVisibility());
        const root = activeChats.find(c => c.querySelector('.peer-title')?.dataset?.peerId === peer) || activeChats[0] || document;
        const rows = [...root.querySelectorAll('.bubbles .bubble.is-in[data-mid]')].filter(b => b.dataset.peerId === peer && b.checkVisibility());
        const collect = (bubbles, predicate) => bubbles.flatMap(b => [...b.querySelectorAll(selectors)].filter(el =>
            el.checkVisibility() && !el.parentElement?.closest(selectors) && predicate(btnText(el))
        ).map(el => ({safe: isSafeButton(el), mid: b.dataset.mid, ts: Number(b.dataset.timestamp || 0)})));
        const inScope = rows.filter(b => mid ? matchMid(b.dataset.mid, mid) : (!earliest || Number(b.dataset.timestamp) >= earliest - 5));
        const exactInScope = collect(inScope, exactPred);
        const effectiveMatches = exactInScope.length ? exactInScope : collect(inScope, partialPred);
        const safeInScope = effectiveMatches.filter(m => m.safe);
        const unsafeInScope = effectiveMatches.filter(m => !m.safe);
        const safeMidCounts = {};
        for (const m of safeInScope) safeMidCounts[m.mid] = (safeMidCounts[m.mid] || 0) + 1;
        const olderRows = (mid || !earliest) ? [] : rows.filter(b => Number(b.dataset.timestamp) < earliest - 5);
        const olderExact = collect(olderRows, exactPred);
        const olderMatches = olderExact.length ? olderExact : collect(olderRows, partialPred);
        const olderSafe = olderMatches.filter(m => m.safe);
        olderSafe.sort((a, b) => b.ts - a.ts);
        return {
            midFound: mid ? inScope.length > 0 : null,
            duplicateSafe: Object.values(safeMidCounts).some(c => c >= 2),
            unsafeCount: unsafeInScope.length,
            latestOlderTs: olderSafe.length ? olderSafe[0].ts : null,
            hasBotMessagesWithoutMatch: !mid && rows.length > 0 && !effectiveMatches.length && !olderSafe.length,
        };
    }"""

    async def click_existing_button(self, label, reference, earliest=0):
        """Click one incoming message's inline button within the verified conversation."""
        self._dispatch_attempted = False
        await self.assert_destination()
        self._automation_text = None
        self._last_button_mid = None
        self._last_button_initial_text = None
        self._last_button_initial_buttons = None
        peer, mid = str(self._expected_peer), None
        if reference:
            mid, linked_peer, linked_topic = button_message_ref(reference)
            if linked_peer:
                info = await self.opened_chat_info()
                opened_user = ('@' + info.get('username', '').lstrip('@').lower()) if info.get('username') else ''
                resolved_match = self._resolved_peers.get(linked_peer) == peer
                if linked_peer not in (peer, str(self._mids_chat).lower(), opened_user) and not resolved_match:
                    raise ValueError("按钮消息链接与已核对的会话不符，请使用当前会话内的链接或数字消息 ID")
            expected_tid = str(self._expected_topic_id or '')
            topic_ok = (not linked_topic or linked_topic == expected_tid)
            if not topic_ok and peer.startswith('-') and str(linked_topic).isdigit() and expected_tid.isdigit():
                ln, en = int(linked_topic), int(expected_tid)
                topic_ok = (ln < 4294967296 and 4294967296 + ln == en) or (en < 4294967296 and 4294967296 + en == ln)
            if not topic_ok:
                raise ValueError("按钮消息链接与所选话题不符")
            route_mid = _short_mid_int(peer, mid) or mid
            route = f'{peer}?message={route_mid}'
            if self._expected_topic_id:
                route += f'&thread={self._expected_topic_id}'
            await self._set_hash(route, force=True)
            self._jumped_button_slice = True
        elif not peer.isdigit():
            raise ValueError("群聊的仅按钮签到需要指定消息链接或数字消息 ID")
        else:
            self._jumped_button_slice = False
        args = {'peer':peer, 'mid':mid, 'label':label, 'earliest':earliest or 0, 'selectors':', '.join(SEL_BTN_ROW)}
        try:
            handle = await self.page.wait_for_function(self._EXISTING_BUTTON_JS, arg=args, timeout=5000)
        except PlaywrightTimeoutError as error:
            reason = f"没有找到唯一可点的签到按钮「{label}」，请核对消息位置和按钮完整文字"
            try:
                diag = await self.page.evaluate(self._EXISTING_BUTTON_DIAG_JS, args)
                if mid and diag.get('midFound') is False:
                    reason = f"未找到指定的按钮消息（ID {mid}），请核对按钮消息链接或数字消息 ID"
                elif diag.get('duplicateSafe'):
                    reason = f"同一条消息中存在多个同名按钮「{label}」，为防误点已停止"
                elif diag.get('unsafeCount'):
                    reason = f"找到按钮「{label}」，但它是网址或不可点击按钮，已跳过"
                elif diag.get('latestOlderTs'):
                    when = datetime.fromtimestamp(diag['latestOlderTs'], ZoneInfo(timezone_name(self.cfg))).strftime('%Y-%m-%d %H:%M')
                    reason = f"今天尚未收到包含按钮「{label}」的新消息（最近匹配消息时间 {when}），未点击历史按钮；若需点击固定旧消息，请在规则中填写按钮消息链接或 ID"
                elif diag.get('hasBotMessagesWithoutMatch'):
                    reason = f"当前会话未找到可点击按钮「{label}」（可能今日已点击并由机器人收起按钮，或尚未收到新面板）"
            except Exception:
                pass
            raise RuntimeError(reason) from error
        button = None
        try:
            button = handle.as_element()
            if button is None:
                raise RuntimeError(f"签到按钮「{label}」在操作瞬间已消失")
            await self.assert_destination()
            if await self.page.locator('.popup-confirmation:visible').count():
                raise RuntimeError("当前已有 Telegram 弹窗，请先处理后再运行签到")
            origin = await button.evaluate("el => el.closest('.bubble')?.dataset?.mid || null")
            self._last_button_mid = str(origin) if origin else None
            observed = await self.page.evaluate(self._IN_COLLECT_JS, {'peer': peer, 'reset': False})
            if self._last_button_mid:
                rec = next((r for r in observed.get('items', []) if str(r.get('mid')) == self._last_button_mid), None)
                if rec is not None:
                    self._last_button_initial_text = rec.get('t', '')
                    self._last_button_initial_buttons = list(rec.get('btns') or [])
            try:
                await button.evaluate("el => el.scrollIntoView({block: 'nearest'})")
            except Exception:
                pass
            await self._dismiss_transient_overlays()
            await self._wait_connection_ready(raise_on_offline=True)
            if self.before_send:
                await self.before_send()
            await self._arm_popup_capture()
            capture_since = time.time()
            self._dispatch_attempted = True
            try:
                await button.click(timeout=2000)
            except Exception as original:
                error = RuntimeError("按钮点击结果待核对，请检查 Telegram，勿重复点击")
                error.sent = error.uncertain = True
                raise error from original
            self._start_send_clock(capture_since)
            return origin
        finally:
            if button is not None:
                try:
                    await button.dispose()
                except Exception:
                    pass
            try:
                await handle.dispose()
            except Exception:
                pass

    async def read_button_popup(self, seconds, *, poll_timeout=None):
        """Read the new Telegram callback alert or toast before dismissing its sole OK button."""
        base_remaining = (self.send_started_monotonic + seconds - time.monotonic()) if self.send_started_monotonic is not None else seconds
        if base_remaining <= 0:
            if poll_timeout is None:
                return ''
            remaining = 0.03
        else:
            remaining = min(base_remaining, poll_timeout) if poll_timeout is not None else base_remaining
        try:
            handle = await self.page.wait_for_function(r"""() => {
                const clean = v => String(v || '').replace(/[\u200b-\u200f\uFEFF\uFE0E\uFE0F\uE000-\uF8FF]/g, '').trim();
                const visible = el => el.checkVisibility() && el.getBoundingClientRect().height > 0;
                const cap = window.__checkinPopupCapture;
                const dialogs = [...document.querySelectorAll('.popup-confirmation, .popup.popup-peer')].filter(el => visible(el) && !cap?.preDialogs?.has(el));
                if (dialogs.length === 1) {
                    const popup = dialogs[0];
                    const buttons = [...popup.querySelectorAll('.popup-buttons button, .popup-footer button, .popup-button')].filter(visible);
                    const okBtn = buttons.length === 1 && !popup.querySelector('input, textarea, select');
                    const descEl = popup.querySelector('.popup-description, .popup-body, .popup-text');
                    const desc = clean(descEl ? (descEl.innerText || descEl.textContent) : '');
                    if (okBtn && desc) return {kind: 'popup', el: popup, text: desc};
                }
                if (cap?.toasts?.length) {
                    const text = cap.toasts.shift();
                    if (text) return {kind: 'toast', el: null, text};
                }
                const toasts = [...document.querySelectorAll('.toast')].filter(el => visible(el) && !cap?.preToasts?.has(el));
                if (toasts.length >= 1) {
                    const latest = toasts[toasts.length - 1];
                    cap?.preToasts?.add(latest);
                    const text = clean(latest.innerText || latest.textContent);
                    if (text) return {kind: 'toast', el: latest, text};
                }
                return null;
            }""", timeout=max(1, int(remaining*1000)))
        except PlaywrightTimeoutError:
            return ''
        try:
            info = await handle.evaluate("v => ({kind: v.kind, text: v.text})")
            if info['kind'] == 'toast':
                await self.assert_destination()
                return info['text']
            el_handle = await handle.get_property('el')
            try:
                popup = el_handle.as_element()
                if popup is None:
                    return info['text']
                await self.assert_destination()
                text = await popup.evaluate(r"""el => {
                    const d = el.querySelector('.popup-description, .popup-body, .popup-text');
                    return String(d ? (d.innerText || d.textContent) : '').replace(/[\u200b-\u200f\uFEFF\uFE0E\uFE0F\uE000-\uF8FF]/g, '').trim();
                }""") or info['text']
                button = await popup.query_selector('.popup-buttons button:visible, .popup-footer button:visible')
                try:
                    if button:
                        await button.click(timeout=1500)
                except Exception:
                    log.warning('已读到机器人弹窗，关闭按钮未就绪')
                finally:
                    if button:
                        try:
                            await button.dispose()
                        except Exception:
                            pass
                return text
            finally:
                await el_handle.dispose()
        finally:
            await handle.dispose()

    _LATEST_VIEW_JS = r"""({peer, element=false, align=false, forceClick=false}) => {
        const visible=(el,empty=false)=>{
            if(!el?.checkVisibility())return false;
            for(let p=el;p&&p!==document.body;p=p.parentElement){
                if(Number(getComputedStyle(p).opacity)<.05)return false;
            }
            const r=el.getBoundingClientRect();
            return r.width>0&&(empty||r.height>0)&&r.left<innerWidth&&r.right>0&&(empty||r.top<innerHeight&&r.bottom>0);
        };
        const activeChats=[...document.querySelectorAll('.chat.active')].filter(c=>visible(c,true));
        const root=activeChats.find(c=>c.querySelector('.peer-title')?.dataset?.peerId===peer)||activeChats[0]||document;
        const rawButtons=[...root.querySelectorAll('button.bubbles-go-down:not(.bubbles-go-down-mention):not([class*="mention"]):not([class*="reaction"])')].filter(b=>visible(b)&&!b.disabled);
        const button=rawButtons.find(b=>{
            const r=b.getBoundingClientRect(),top=document.elementFromPoint(r.left+r.width/2,r.top+r.height/2);
            return top===b||b.contains(top);
        });
        if(forceClick){if(rawButtons[0]){rawButtons[0].click();return true;}return false;}
        if(element)return button||null;
        const pane=[...root.querySelectorAll('.bubbles')].find(e=>visible(e,true));
        const owner=button?.closest('.chat')||pane?.closest('.chat');
        const pending=owner?owner.classList.contains('is-go-down-visible'):!!button;
        const peerBubbles=[...root.querySelectorAll('.bubbles .bubble[data-mid]')].filter(b=>b.dataset.peerId===peer&&visible(b));
        const bubble=peerBubbles[0];
        const maxTs=peerBubbles.reduce((m,b)=>Math.max(m,Number(b.dataset.timestamp||0)),0);
        const stale_slice=peer.startsWith('-')&&peerBubbles.length>0&&maxTs>0&&(Date.now()/1000-maxTs)>900;
        const has_unread_divider=[...root.querySelectorAll('.bubbles .is-unread, .bubbles .unread-divider')].some(e=>visible(e,true));
        const empty=[...root.querySelectorAll('.bubbles-inner.no-messages')].some(e=>visible(e,true));
        const has_inner=[...root.querySelectorAll('.bubbles-inner')].some(e=>visible(e,true));
        const has_loader=[...root.querySelectorAll('.bubbles .preloader, .bubbles .bubbles-loading, .bubbles .preloader-container')].some(e=>!e.closest('.bubble')&&!e.classList.contains('backwards')&&!e.closest('.backwards')&&visible(e,true));
        const scrolled_down=!!pane?.classList?.contains('scrolled-down');
        let scrolled=false;
        const viewport=pane?.querySelector('.bubbles-scrollable')||(pane?.classList?.contains('scrollable-y')?pane:null);
        const at_bottom=!viewport||(viewport.scrollTop>=0&&viewport.scrollTop+viewport.clientHeight>=viewport.scrollHeight-48);
        const initial_loading=!!viewport&&!bubble&&!empty&&viewport.scrollHeight<=viewport.clientHeight+10;
        if(align&&(!bubble||(pending&&!button))&&viewport&&viewport.scrollTop>=0&&viewport.scrollTop+viewport.clientHeight<viewport.scrollHeight-48){
            const before=viewport.scrollTop;viewport.scrollTop=viewport.scrollHeight;scrolled=Math.abs(viewport.scrollTop-before)>1;
        }
        if(!pending&&bubble&&viewport&&viewport.scrollTop>=0&&viewport.scrollTop+viewport.clientHeight<viewport.scrollHeight-48){
            const before=viewport.scrollTop;viewport.scrollTop=viewport.scrollHeight;scrolled||=Math.abs(viewport.scrollTop-before)>1;
        }
        if(!owner&&!pending&&bubble){
            for(let el=bubble.parentElement;el&&el!==document.body;el=el.parentElement){
                if(el.scrollHeight>el.clientHeight+10&&el.scrollTop>=0&&el.scrollTop+el.clientHeight<el.scrollHeight-48){
                    const before=el.scrollTop;el.scrollTop=el.scrollHeight;scrolled||=Math.abs(el.scrollTop-before)>1;
                }
            }
        }
        const unread=[...document.querySelectorAll('.chatlist-chat[data-peer-id]')].some(row=>{
            if(row.dataset.peerId!==peer||!row.checkVisibility())return false;
            const badge=row.querySelector('.dialog-subtitle-badge-unread, .unread');
            return !!(badge&&visible(badge)&&/\d/.test(badge.textContent||''));
        });
        const empty_preview=[...document.querySelectorAll('.chatlist-chat[data-peer-id]')].some(row=>row.dataset.peerId===peer&&row.checkVisibility()&&!row.querySelector('.dialog-subtitle-badge-unread, .unread')&&!(row.querySelector('.user-last-message, .dialog-subtitle')?.textContent||'').trim());
        return {ready:!!bubble||empty,has_jump:pending,clickable:!!button,has_raw_button:rawButtons.length>0,has_inner,has_loader,scrolled_down,empty_preview,at_bottom,scrolled,initial_loading,has_unread:unread,stale_slice,has_unread_divider};
    }"""

    async def _scroll_chat_bottom(self):
        await self.assert_destination()
        started=time.monotonic()
        deadline=started+18
        attempts=0;last_click=0;settled=None;stuck_since=None;reclicked_row=False;auto_scroll_hits=0
        while time.monotonic()<deadline:
            current=time.monotonic()
            align=attempts>0 or (stuck_since is not None and current-stuck_since>=.4)
            state=await self.page.evaluate(self._LATEST_VIEW_JS,{'peer':str(self._expected_peer),'align':align})
            waiting_initial=state['initial_loading'] and (current-started)<.9
            waiting_unread=bool(state.get('has_unread')) and attempts==0 and not state['has_jump'] and (current-started)<1.8
            waiting_stale=bool(state.get('stale_slice') or state.get('has_unread_divider')) and attempts==0 and not state['has_jump'] and (current-started)<1.5
            if state['has_jump'] and not state['clickable'] and not waiting_initial:
                stuck_since=stuck_since or current
            else:
                stuck_since=None
            if state['has_jump'] and state['clickable'] and not waiting_initial and attempts<10 and current-last_click>=(.8 if state['ready'] else 1.0):
                handle=await self.page.evaluate_handle(self._LATEST_VIEW_JS,{'peer':str(self._expected_peer),'element':True})
                try:
                    button=handle.as_element()
                    if button:
                        attempts+=1;last_click=current
                        try:await button.click(timeout=800)
                        except Exception:pass  # The navigation control can disappear during a valid jump.
                finally:await handle.dispose()
            elif stuck_since is not None and (current-stuck_since)>=1.2 and state.get('has_raw_button') and attempts<10 and (current-last_click)>=.8:
                if await self.page.evaluate(self._LATEST_VIEW_JS,{'peer':str(self._expected_peer),'forceClick':True}):
                    attempts+=1;last_click=current
            stale_jump_class=bool(
                state.get('at_bottom') and not state.get('has_loader') and (
                    (stuck_since is not None and (current-stuck_since)>=1.2 and (
                        not state.get('has_raw_button') or attempts>=2 or (current-stuck_since)>=2.0
                    ))
                    or (attempts>=3 and (current-last_click)>=1.2)
                )
            )
            effective_jump=bool(state['has_jump'] and not stale_jump_class)
            if state.get('ready') and not state.get('has_loader') and not effective_jump and state.get('scrolled'):
                auto_scroll_hits += 1
            if not state['ready'] and state.get('has_loader') and not effective_jump and not self._expected_topic and not reclicked_row and (current-started)>=2.5:
                reclicked_row=True
                await self._open_visible_chat(str(self._expected_peer))
            settled_inner=bool(state.get('has_inner') and not state.get('has_loader') and (current-started)>=1.2)
            empty_loader_settled=bool(state.get('has_inner') and state.get('at_bottom') and (state.get('scrolled_down') or state.get('empty_preview')) and not state.get('has_unread') and (current-started)>=4.5)
            busy_group_converged=bool(
                state.get('ready') and not state.get('has_loader') and not effective_jump
                and (
                    (attempts>=3 and (current-started)>=2.5)
                    or (auto_scroll_hits>=3 and (current-started)>=2.0)
                )
            )
            private_empty_settled=bool(
                str(self._expected_peer).isdigit()
                and not state.get('has_loader')
                and ((current-started)>=1.8 or state.get('empty_preview'))
            )
            if (state['ready'] or settled_inner or empty_loader_settled or private_empty_settled) and not waiting_initial and not waiting_unread and not waiting_stale and not effective_jump and (not state['scrolled'] or busy_group_converged):
                settled=settled or current
                if current-settled>=.15:
                    await self.assert_destination()
                    return
            else:settled=None
            await asyncio.sleep(.08)
        raise RuntimeError('无法同步到最新消息，已停止发送以避免漏抓反馈；请在 Telegram 核对')


    _IN_COLLECT_JS = r"""(options) => {
        let capture = window.__checkinCapture;
        if (!capture || capture.peer !== options.peer || options.reset) {
            if (capture) capture.observer.disconnect();
            capture = {peer:options.peer, records:new Map(), ids:new WeakMap(), aliases:[], aliasKeys:new Set(), observer:null};
            capture.read = b => {
                    if (!b?.matches?.('.bubble[data-mid]') || b.getAttribute('data-peer-id') !== options.peer) return;
                    const mid=b.getAttribute('data-mid'), previous=capture.ids.get(b);
                    if(previous && previous!==mid){
                        const k = previous + '->' + mid;
                        if(!capture.aliasKeys.has(k)){
                            capture.aliasKeys.add(k);
                            capture.aliases.push([previous,mid]);
                            if(capture.aliases.length > 200){
                                const old = capture.aliases.shift();
                                capture.aliasKeys.delete(old[0] + '->' + old[1]);
                            }
                        }
                    }
                    capture.ids.set(b,mid);
                    const connected = b.isConnected !== false;
                    const prev = capture.records.get(mid) || (previous ? capture.records.get(previous) : null);
                    const hadTimeNode=!!b.querySelector('.time');
                    const message=b.querySelector('.message');
                    const rawBody=message?.querySelector('[data-message-text-source]')||message;
                    let text='';
                    if(rawBody){
                        const clone=rawBody.cloneNode(true);
                        clone.querySelectorAll('br').forEach(br=>br.replaceWith('\n'));
                        clone.querySelectorAll('img[alt]').forEach(img=>img.replaceWith(img.alt));
                        clone.querySelectorAll('.time, .time-inner, .reactions, reactions-element, .reply-markup, .reply, .name, .bubble-name, .avatar, .peer-title, .webpage, .post-views').forEach(n=>n.remove());
                        text=clone.textContent||'';
                    }else{
                        const clone=b.cloneNode(true);
                        clone.querySelectorAll('br').forEach(br=>br.replaceWith('\n'));
                        clone.querySelectorAll('img[alt]').forEach(img=>img.replaceWith(img.alt));
                        clone.querySelectorAll('.time, .time-inner, .reactions, reactions-element, .reply-markup, .reply, .name, .bubble-name, .avatar, .peer-title, .webpage, .post-views').forEach(n=>n.remove());
                        text=clone.textContent||'';
                    }
                    let t=text.replace(/[\u200b-\u200f\uFEFF\uE000-\uF8FF]/g, '').trim();
                    if(!hadTimeNode) t=t.replace(/(?:\s*(?:edited|已编辑))?(?:\s*\d{1,2}:\d{2}(?:\s*[AP]M)?){1,2}\s*$/i, '').trim();
                    const btns=[...b.querySelectorAll('.reply-markup-button, .btn-reply-markup, .reply-markup .btn-item')].filter(el=>!connected||el.checkVisibility()).map(el=>{
                        const c=(el.querySelector('.reply-markup-button-text')||el).cloneNode(true);
                        c.querySelectorAll('img[alt]').forEach(img=>img.replaceWith(img.alt));
                        c.querySelectorAll('[data-sticker-emoji]').forEach(n=>n.replaceWith(n.dataset.stickerEmoji||''));
                        return (c.textContent||'').replace(/[\u200b-\u200f\uFEFF\uFE0E\uFE0F\uE000-\uF8FF]/g,'').replace(/\s+/g,' ').trim();
                    }).filter(Boolean);
                    const mentions=[...new Set([...rawBody?.querySelectorAll('[data-follow], a.mention[data-peer-id], a[href^="tg://user?id="]')||[]].map(e=>e.getAttribute('data-follow')||e.getAttribute('data-peer-id')||(e.getAttribute('href')||'').replace(/^tg:\/\/user\?id=/,'')).filter(id=>/^\d+$/.test(id)))];
                    const rawRm=b.getAttribute('data-reply-to-mid')||b.dataset?.replyToMid||b.querySelector('.reply[data-mid]')?.getAttribute('data-mid')||(b.message?.reply_to?.reply_to_msg_id!=null?String(b.message.reply_to.reply_to_msg_id):null)||(b.message?.replyToMsgId!=null?String(b.message.replyToMsgId):null)||(b.message?.reply_to_mid!=null?String(b.message.reply_to_mid):null)||null;
                    const replyEl=b.querySelector('.reply');
                    const replyDeleted=!!(replyEl&&(replyEl.classList.contains('is-deleted')||replyEl.querySelector('[data-i18n="DeletedMessage"], .i18n[data-key="DeletedMessage"]')||/^(?:deleted\s*message|已删除的消息|訊息已刪除)$/i.test((replyEl.textContent||'').trim())));
                    const mergedMentions=[...new Set([...(prev?.mentions||[]),...mentions])];
                    const record={mid,t:t||(prev?.t||''),btns:(btns.length||connected)?btns:(prev?.btns||[]),rm:rawRm||prev?.rm||null,ts:Number(b.getAttribute('data-timestamp')||0)||(prev?.ts||0),
                                  peer:options.peer,mentions:mergedMentions,replyDeleted:Boolean(replyDeleted||prev?.replyDeleted),removed:Boolean(prev?.removed||!connected),out:b.classList.contains('is-out')||Boolean(prev?.out),pending:b.classList.contains('is-sending')||mid.includes('.'),failed:b.classList.contains('is-error')};
                    capture.records.set(mid,record);
                    if(capture.records.size>1000)capture.records.delete(capture.records.keys().next().value);
            };
            capture.scan = () => {
                const activeChats = [...document.querySelectorAll('.chat.active')].filter(c => typeof c.checkVisibility !== 'function' || c.checkVisibility());
                const root = (options.peer && activeChats.find(c =>
                    c.querySelector('.peer-title')?.dataset?.peerId === String(options.peer)
                    || c.querySelector(`[data-peer-id="${CSS.escape(String(options.peer))}"]`)
                )) || activeChats[activeChats.length - 1] || document;
                root.querySelectorAll(`.bubbles .bubble[data-mid][data-peer-id="${CSS.escape(String(options.peer))}"]`).forEach(capture.read);
            };
            capture.observer=new MutationObserver(mutations => {
                // Bots can remove a command before the next poll, or even in the same DOM batch.
                const touched = new Set();
                for (const mutation of mutations) {
                    for (const node of mutation.addedNodes) {
                        if (node.nodeType !== 1) continue;
                        if (node.matches?.('.bubble[data-mid]')) touched.add(node);
                        if (node.querySelectorAll) node.querySelectorAll('.bubble[data-mid]').forEach(n => touched.add(n));
                    }
                    for (const node of mutation.removedNodes) {
                        if (node.nodeType !== 1) continue;
                        const markRemoved = b => {
                            capture.read(b);
                            const m = b?.getAttribute?.('data-mid');
                            if (m && capture.records.has(m)) capture.records.get(m).removed = true;
                        };
                        if (node.matches?.('.bubble[data-mid]')) markRemoved(node);
                        if (node.querySelectorAll) node.querySelectorAll('.bubble[data-mid]').forEach(markRemoved);
                    }
                    const target = mutation.target.nodeType === 1 ? mutation.target : mutation.target.parentElement;
                    const hostBubble = target?.closest?.('.bubble[data-mid]');
                    if (hostBubble) touched.add(hostBubble);
                }
                touched.forEach(b => capture.read(b));
            });
            capture.observer.observe(document.body,{subtree:true,childList:true,characterData:true,attributes:true,attributeFilter:['data-mid','data-reply-to-mid','data-peer-id','data-timestamp','class']});
            window.__checkinCapture=capture;
        }
        capture.scan();
        return {items:[...capture.records.values()],aliases:[...capture.aliases]};
    }"""

    _EXTRACT_SELF_UID_JS = r"""() => {
        try {
            const store = window.localStorage;
            if (!store) return {};
            const out = {};
            const keys = ['user_auth', 'account1', 'account2', 'account3', 'account4',
                          'account_num', 'currentAccount', 'current_account', 'activeAccount', 'active_account', 'accountNum'];
            for (const k of keys) {
                const v = store.getItem(k);
                if (typeof v === 'string' && v) out[k] = v;
            }
            return out;
        } catch {
            return {};
        }
    }"""

    async def resolve_self_user_id(self, *, persist=True, retries=3):
        """Resolve the real logged-in Telegram numeric user ID via localStorage first, then DOM avatar fallback."""
        existing = try_normalize_uid(self._self_peer)
        if existing:
            if persist and self.profile.exists():
                try:
                    write_account_uid_cache(self.name, existing, source='memory', profiles_dir=self.profile.parent)
                except Exception:
                    pass
            return existing
        attempts = max(1, int(retries or 1))
        for attempt in range(attempts):
            uid = ''
            source = ''
            if self.page is not None and hasattr(self.page, 'evaluate'):
                try:
                    storage = await self.page.evaluate(self._EXTRACT_SELF_UID_JS)
                    uid, source = extract_uid_from_local_storage(storage)
                except Exception:
                    uid, source = '', ''
            if not uid and self.page is not None and hasattr(self.page, 'locator'):
                if attempt > 0:
                    self._self_peer_checked_at = None
                try:
                    dom_uid = await self.current_user_peer()
                    clean_dom = try_normalize_uid(dom_uid)
                    if clean_dom:
                        uid, source = clean_dom, 'dom:avatar'
                except Exception:
                    pass
            if uid:
                self._self_peer = uid
                self._self_peer_checked_at = None
                if persist and self.profile.exists():
                    try:
                        write_account_uid_cache(self.name, uid, source=source, profiles_dir=self.profile.parent)
                    except Exception:
                        pass
                return uid
            if attempt + 1 < attempts:
                await asyncio.sleep(0.5)
        return None

    async def current_user_peer(self):
        """Read the active account's ID from its account-menu avatar, never storage."""
        if self._self_peer:
            return self._self_peer
        if self._self_peer_checked_at is not None and time.monotonic() - self._self_peer_checked_at < 30.0:
            return None
        toggle = self.page.locator('.sidebar-tools-button:visible').first
        if not await toggle.count():
            self._self_peer_checked_at = time.monotonic()
            return None
        opened = False
        try:
            if await toggle.get_attribute('aria-expanded') != 'true':
                await toggle.click(timeout=1200)
                opened = True
            avatar = self.page.locator('[role="menu"]:visible .avatar.active[data-peer-id]')
            await avatar.first.wait_for(state='visible', timeout=1200)
            peers = await avatar.evaluate_all('(items)=>[...new Set(items.map(e=>e.dataset.peerId))]')
            if len(peers) == 1 and str(peers[0]).isdigit():
                self._self_peer = str(peers[0])
                self._self_peer_checked_at = None
        except Exception:
            self._self_peer_checked_at = time.monotonic()
            return None
        finally:
            if opened:
                try:
                    if await self.page.locator('[role="menu"]:visible').count():
                        if await self.page.locator('.popup-confirmation:visible').count():
                            if await toggle.count():
                                await toggle.click(timeout=1000)
                        else:
                            await self.page.keyboard.press('Escape')
                except Exception:
                    pass
        if self._self_peer is None:
            self._self_peer_checked_at = time.monotonic()
        return self._self_peer

    async def _disarm_in_capture(self):
        """Disconnect the document-wide MutationObserver installed by _IN_COLLECT_JS on chat switch or close."""
        if self.page is None or not hasattr(self.page, 'evaluate'):
            return
        try:
            if hasattr(self.page, 'is_closed') and self.page.is_closed():
                return
            await asyncio.wait_for(
                self.page.evaluate(
                    "() => { try { if (window.__checkinCapture?.observer) window.__checkinCapture.observer.disconnect(); delete window.__checkinCapture; } catch {} }"
                ),
                timeout=0.5,
            )
        except Exception:
            pass

    async def collect_feedback_history(self, known, seconds=8):
        """Load the original send window by scrolling history; never edit or send."""
        if not isinstance(known, dict) or not known.get('peer') or not known.get('cutoff'):
            return {'items': [], 'aliases': []}
        await self.assert_destination()
        deadline, aliases = time.monotonic() + seconds, []
        data = {'items': []}
        stalled = 0
        did_scroll = False
        try:
            while True:
                data = await self.page.evaluate(self._IN_COLLECT_JS, {'peer':known['peer'], 'reset':False})
                aliases.extend(data.get('aliases', []))
                # 忽略远早于本轮发送窗的固定历史气泡（例如 inspect_message_by_mid 跳转采集的旧按钮消息）
                cutoff_ts = float(known['cutoff'])
                peer_str_h = str(known['peer'])
                baseline_max_mid_h = int(known.get('max_mid') or 0)
                stamps = [r['ts'] for r in data['items'] if r.get('ts') and r['ts'] >= cutoff_ts - 3600]
                short_mids_h = [_short_mid_int(peer_str_h, r.get('mid')) for r in data['items'] if _short_mid_int(peer_str_h, r.get('mid')) > 0]
                reached_base_mid = bool(baseline_max_mid_h > 0 and short_mids_h and min(short_mids_h) <= baseline_max_mid_h)
                reached_cutoff = reached_base_mid if baseline_max_mid_h > 0 else bool(stamps and min(stamps) < cutoff_ts - 2)
                if reached_cutoff or time.monotonic() >= deadline:
                    break
                previous = await self.page.evaluate('''peer => {
                    const active = [...document.querySelectorAll('.chat.active')].filter(c => c.checkVisibility());
                    const root = active.find(c => c.querySelector('.peer-title')?.dataset?.peerId === peer) || active[0] || document;
                    return [...root.querySelectorAll('.bubbles .bubble[data-mid]')].filter(b=>b.dataset.peerId===peer).map(b=>b.dataset.mid).join(',');
                }''', known['peer'])
                moved = await self.page.evaluate('''peer => {
                    const active = [...document.querySelectorAll('.chat.active')].filter(c => c.checkVisibility());
                    const root = active.find(c => c.querySelector('.peer-title')?.dataset?.peerId === peer) || active[0] || document;
                    const scroller=[...root.querySelectorAll('.bubbles .bubbles-scrollable')].find(e=>e.checkVisibility());
                    if(!scroller)return {ok:false, atTop:true, scrollable:false};
                    const scrollable = scroller.scrollHeight > scroller.clientHeight + 10;
                    const atTop = scroller.scrollTop <= 1;
                    scroller.scrollTop=0;scroller.dispatchEvent(new Event('scroll'));
                    return {ok:true, atTop, scrollable};
                }''', known['peer'])
                if not moved.get('ok'):
                    break
                if not moved.get('atTop'):
                    did_scroll = True
                try:
                    await self.page.wait_for_function('''({peer,previous}) => {
                        const active = [...document.querySelectorAll('.chat.active')].filter(c => c.checkVisibility());
                        const root = active.find(c => c.querySelector('.peer-title')?.dataset?.peerId === peer) || active[0] || document;
                        return [...root.querySelectorAll('.bubbles .bubble[data-mid]')].filter(b=>b.dataset.peerId===peer).map(b=>b.dataset.mid).join(',')!==previous;
                    }''', arg={'peer':known['peer'], 'previous':previous}, timeout=max(1,min(700,int((deadline-time.monotonic())*1000))))
                    stalled = 0
                except Exception:
                    if self.page.is_closed():
                        raise
                    stalled += 1
                    if moved.get('atTop') and (not moved.get('scrollable') or stalled >= 2):
                        break
        finally:
            if did_scroll and hasattr(self.page, 'is_closed') and not self.page.is_closed():
                try:
                    await self.page.evaluate(self._LATEST_VIEW_JS, {'peer': str(known['peer']), 'forceClick': True})
                    await self.page.evaluate(self._LATEST_VIEW_JS, {'peer': str(known['peer']), 'align': True})
                except Exception:
                    pass
        return {**data, 'aliases':aliases}

    async def recover_sent_mids(self, known, sent_text=None):
        """Recover only a unique own message or a reply explicitly naming this account."""
        empty = {'sent_mids': [], 'evidence': []}
        if not isinstance(known, dict) or not known.get('peer') or not isinstance(known.get('cutoff'), (int,float)):
            return empty
        await self.assert_destination()
        data = await self.page.evaluate(self._IN_COLLECT_JS, {'peer':known['peer'], 'reset':False})
        peer_str_r = str(known['peer'])
        seen = {str(mid) for mid in known.get('seen', [])}
        seen_expanded = _expand_peer_mids(peer_str_r, seen)
        baseline_max_mid = int(known.get('max_mid') or 0)
        window = [r for r in data['items'] if not r.get('pending') and (str(r['mid']) not in seen or str(r['mid']) in known.get('versions', {}))
                  and (
                      int(known['cutoff']) - 5 <= r.get('ts',0) <= known['cutoff'] + 30
                      or (baseline_max_mid > 0 and _short_mid_int(peer_str_r, r.get('mid')) > baseline_max_mid and r.get('ts', 0) <= known['cutoff'] + 1800)
                  )]
        expected_norm_text = _normalize_msg_text(sent_text) if sent_text is not None else None
        outgoing = [r for r in window if r.get('out') and expected_norm_text is not None and _normalize_msg_text(r.get('t')) == expected_norm_text]
        if len(outgoing) == 1:
            return {'sent_mids':[str(outgoing[0]['mid'])], 'evidence':outgoing, 'source':'own_outgoing_history'}
        if len(outgoing) > 1:
            return empty
        replies = [r for r in window if not r.get('out') and r.get('rm') and str(r['rm']) not in seen_expanded
                   and len(r.get('mentions', [])) == 1]
        if not replies:
            return empty
        own = await self.current_user_peer()
        await self.assert_destination()
        replies = [r for r in replies if r['mentions'] == [own]] if own else []
        ids = {str(r['rm']) for r in replies}
        if len(ids) != 1:
            return empty
        return {'sent_mids':sorted(ids), 'evidence':replies, 'source':'account_mention_reply', 'account_peer':own}

    async def snapshot_incoming(self, mode="after", *, scroll=True):
        self.send_started_at = None
        self.send_started_monotonic = None
        await self.assert_destination()
        if scroll:
            await self._scroll_chat_bottom()
            await asyncio.sleep(.12)
        else:
            try:
                await self.page.evaluate(self._LATEST_VIEW_JS, {"peer": str(self._expected_peer), "align": True})
            except Exception:
                pass
        data = await self.page.evaluate(self._IN_COLLECT_JS, {"peer": str(self._expected_peer), "reset": True})
        peer_str = str(self._expected_peer)
        short_mids = [_short_mid_int(peer_str, it.get("mid")) for it in data.get("items", [])]
        max_mid = max((m for m in short_mids if m > 0), default=0)
        baseline = {"seen": sorted({str(it["mid"]) for it in data.get("items", [])}), "versions": {},
                    "cutoff": time.time(), "peer": peer_str, "max_mid": max_mid}
        self._capture_by_chat[self._mids_chat] = baseline
        return baseline

    async def inspect_message_by_mid(self, known, target_mid):
        """只读定位指定历史/固定消息气泡采样文本与按钮变化，绝不点击或发送。"""
        if not isinstance(known, dict) or not known.get('peer') or not target_mid or not self.page or not hasattr(self.page, 'evaluate'):
            return
        peer_str = str(known['peer'])
        wanted = _expand_peer_mids(peer_str, [target_mid])
        data = await self.page.evaluate(self._IN_COLLECT_JS, {'peer': peer_str, 'reset': False})
        if any(str(r.get('mid') or '') in wanted for r in data.get('items', [])):
            return
        short_id = _short_mid_int(peer_str, target_mid)
        if short_id <= 0:
            return
        route = f"{peer_str}?message={short_id}"
        if self._expected_topic_id:
            route += f"&thread={self._expected_topic_id}"
        try:
            await self._set_hash(route, force=True)
            deadline = time.monotonic() + 2.5
            while time.monotonic() < deadline:
                snap = await self.page.evaluate(self._IN_COLLECT_JS, {'peer': peer_str, 'reset': False})
                if any(str(r.get('mid') or '') in wanted for r in snap.get('items', [])):
                    break
                await asyncio.sleep(0.15)
        finally:
            try:
                await self.page.evaluate(self._LATEST_VIEW_JS, {'peer': peer_str, 'forceClick': True})
                await self.page.evaluate(self._LATEST_VIEW_JS, {'peer': peer_str, 'align': True})
                if hasattr(self, '_scroll_chat_bottom'):
                    try:
                        await asyncio.wait_for(self._scroll_chat_bottom(timeout=3.0), timeout=3.5)
                    except Exception:
                        pass
            except Exception:
                pass

    async def watch_new_incoming(self, known, seconds, mode="after", idle_after=2.0, sent_mids=None, started_at=None, is_complete=None, *, watch_button_mid=None, button_initial_text=None, button_initial_buttons=None, check_popup=False):
        if not isinstance(known, dict) or not known.get("peer"):
            raise ValueError("缺少本轮消息 ID/时间边界，不能安全补查旧记录")
        seen = set(known.get("seen", []))
        baseline_seen = set(seen)
        known["seen"] = sorted(seen)
        known.setdefault("versions", {})
        relations = known.setdefault('relations', {})
        self._capture_by_chat[self._mids_chat] = known
        deadline = (started_at if started_at is not None else time.monotonic()) + max(0, seconds)
        found, replied, evidence = [], [], []
        allowed = set(sent_mids) if sent_mids is not None else self.last_sent_mids
        last_related = None
        first_read = True
        own_deleted_seen = False
        seen_popups = set()
        jumped_back = False
        loop_started_at = time.monotonic()
        button_mid_str = str(watch_button_mid) if watch_button_mid else None
        eff_init_text = button_initial_text if button_initial_text is not None else (getattr(self, '_last_button_initial_text', None) if button_mid_str and button_mid_str == getattr(self, '_last_button_mid', None) else None)
        eff_init_btns = button_initial_buttons if button_initial_buttons is not None else (getattr(self, '_last_button_initial_buttons', None) if button_mid_str and button_mid_str == getattr(self, '_last_button_mid', None) else None)
        initial_btns_set = set(eff_init_btns) if eff_init_btns is not None else None
        try:
            while first_read or time.monotonic() < deadline:
                first_read = False
                if check_popup:
                    popup_poll = 0.01 if (last_related is not None and (is_complete is None or is_complete(replied))) else 0.05
                    popup_text = await self.read_button_popup(seconds, poll_timeout=popup_poll)
                    if popup_text and popup_text not in seen_popups:
                        seen_popups.add(popup_text)
                        rec = {'source': 'button_popup', 't': popup_text, 'mid': button_mid_str, 'ts': time.time()}
                        found.append(popup_text)
                        replied.append(popup_text)
                        evidence.append(rec)
                        last_related = time.monotonic()
                        if is_complete is None or is_complete(replied):
                            break
                if not jumped_back and getattr(self, '_jumped_button_slice', False) and (not replied or (is_complete is not None and not is_complete(replied))) and time.monotonic() - loop_started_at >= 2.5:
                    jumped_back = True
                    self._jumped_button_slice = False
                    if hasattr(self.page, 'evaluate'):
                        try:
                            await self.page.evaluate(self._LATEST_VIEW_JS, {'peer': str(known['peer']), 'forceClick': True})
                            await self.page.evaluate(self._LATEST_VIEW_JS, {'peer': str(known['peer']), 'align': True})
                        except Exception:
                            pass
                remaining = deadline - time.monotonic()
                remaining = remaining if remaining > 0 else .25
                try:
                    data = await asyncio.wait_for(self.page.evaluate(self._IN_COLLECT_JS, {"peer": known["peer"], "reset": False}), timeout=remaining)
                except asyncio.TimeoutError:
                    break
                for old, new in data.get("aliases", []):
                    if str(old) in self.last_sent_mids:
                        self.last_sent_mids.add(str(new))
                    if str(old) in allowed:
                        allowed.add(str(new))
                has_server_mid = any('.' not in str(m) for m in allowed)
                if not has_server_mid and known.get('sent_at') and not known.get('button_only'):
                    recovered = await self.recover_sent_mids(known, self._automation_text)
                    allowed.update(recovered['sent_mids'])
                    self.last_sent_mids.update(allowed)
                items = list(data.get("items", []))
                sent_ref = float(known.get('sent_at') or known.get('cutoff') or 0)
                peer_str_w = str(known["peer"])
                baseline_max_mid = int(known.get('max_mid') or 0)
                allowed_expanded = _expand_peer_mids(peer_str_w, allowed)
                baseline_seen_expanded = _expand_peer_mids(peer_str_w, baseline_seen)
                button_mid_expanded = _expand_peer_mids(peer_str_w, [button_mid_str]) if button_mid_str else set()
                allowed_short_mids = sorted({m for m in (_short_mid_int(peer_str_w, x) for x in allowed) if m > 0})
                if any(
                    r.get('out') and r.get('removed')
                    and (str(r.get('mid')) in allowed_expanded or (str(r.get('mid')) not in baseline_seen and (r.get('ts', 0) >= int(sent_ref) - 5 or (baseline_max_mid > 0 and _short_mid_float(peer_str_w, r.get('mid')) > baseline_max_mid))))
                    for r in items
                ) or any(
                    not r.get('out')
                    and str(r.get('mid')) not in baseline_seen
                    and r.get('ts', 0) >= int(sent_ref) - 2
                    and self._MODERATION_DELETE_NOTICE_RE.search(str(r.get('t') or ''))
                    for r in items
                ):
                    own_deleted_seen = True
                for record in items:
                    mid = str(record["mid"])
                    if record.get("out"):
                        continue
                    rec_short = _short_mid_int(peer_str_w, mid)
                    rm_val = str(record.get("rm") or "").strip()
                    exact = bool(rm_val and rm_val in allowed_expanded)
                    is_target_btn = bool(button_mid_expanded and mid in button_mid_expanded)
                    edited_text = bool(is_target_btn and eff_init_text is not None and record.get('t', '') != eff_init_text)
                    new_btns = [lbl for lbl in (record.get('btns') or []) if lbl not in initial_btns_set] if (is_target_btn and initial_btns_set is not None) else []
                    edited_button = edited_text or bool(new_btns)
                    if is_target_btn and (eff_init_text is not None or initial_btns_set is not None) and not edited_button:
                        continue
                    if edited_text and new_btns:
                        effective_text = f"{record.get('t')}\n{' / '.join(new_btns)}" if record.get('t') else " / ".join(new_btns)
                    else:
                        effective_text = record.get("t") if (edited_text or not new_btns) else " / ".join(new_btns)
                    if not effective_text:
                        continue
                    after_our_send = bool(allowed_short_mids and rec_short > 0 and rec_short > min(allowed_short_mids))
                    newer_than_baseline = baseline_max_mid > 0 and rec_short > baseline_max_mid and mid not in baseline_seen
                    clock_skew_ok = after_our_send or (
                        not allowed_short_mids
                        and newer_than_baseline
                        and (str(known["peer"]).isdigit() or bool(record.get("mentions")))
                    )
                    if not exact and not edited_button and not clock_skew_ok and record.get("ts", 0) < int(known["cutoff"]) - 5:
                        continue
                    private = str(known["peer"]).isdigit()
                    mentioned_self = False
                    if not exact and not private and not edited_button and len(record.get("mentions") or []) == 1:
                        own = self._self_peer
                        if own is None:
                            own = await self.current_user_peer()
                            await self.assert_destination()
                        mentioned_self = bool(own and record["mentions"] == [own])
                    deleted_cmd_reply = False
                    if not exact and not private and not mentioned_self and not edited_button and own_deleted_seen:
                        is_mod_notice = bool(self._MODERATION_DELETE_NOTICE_RE.search(effective_text))
                        mentions = [str(m) for m in (record.get("mentions") or []) if m]
                        other_mentioned = bool(mentions) and not mentioned_self
                        rm_str = rm_val
                        rm_points_other = bool(rm_str and (
                            rm_str in baseline_seen_expanded
                            or any(not other.get("out") and str(other.get("mid") or "") in _expand_peer_mids(peer_str_w, [rm_str]) for other in items)
                        ))
                        in_window = sent_ref <= 0 or newer_than_baseline or (int(sent_ref) - 2 <= int(record.get("ts") or 0) <= int(sent_ref) + 12)
                        if not is_mod_notice and not other_mentioned and not rm_points_other and in_window:
                            adjacent_ok = False
                            if allowed_short_mids and rec_short > 0:
                                for smid in allowed_short_mids:
                                    if 0 < rec_short - smid <= 3:
                                        intervening = any(
                                            not other.get("out")
                                            and _short_mid_int(peer_str_w, other.get("mid")) > smid
                                            and _short_mid_int(peer_str_w, other.get("mid")) < rec_short
                                            and not self._MODERATION_DELETE_NOTICE_RE.search(str(other.get("t") or ""))
                                            for other in items
                                        )
                                        if not intervening:
                                            adjacent_ok = True
                                            break
                            reply_del_ok = bool(record.get("replyDeleted")) and (
                                not allowed_short_mids or rec_short <= 0 or rec_short > min(allowed_short_mids)
                            )
                            if adjacent_ok or reply_del_ok or (not has_server_mid and bool(_EXPLICIT_RESULT.search(effective_text))):
                                deleted_cmd_reply = True
                    relation = 'button_edit' if edited_button else ('reply:' + str(record.get('rm')) if exact else 'reply_deleted_sent' if deleted_cmd_reply else 'mention:' + str(record['mentions'][0]) if mentioned_self else 'private' if private else 'unrelated')
                    if not edited_button and mid in seen and (mid not in known['versions'] or known['versions'][mid] == effective_text and relations.get(mid, 'unrelated') == relation):
                        continue
                    if edited_button and known['versions'].get(mid) == effective_text and relations.get(mid) == 'button_edit':
                        continue
                    if not exact and not mentioned_self and not private and not edited_button and not deleted_cmd_reply and mode == "reply_only":
                        continue
                    seen.add(mid)
                    known["seen"] = sorted(seen)
                    known["versions"][mid] = effective_text
                    relations[mid] = relation
                    found.append(effective_text)
                    source = "button_popup" if edited_button else ("reply_to_sent" if (exact or deleted_cmd_reply) else "mention_self" if mentioned_self else "private_chat" if private else "unrelated")
                    record = {k: v for k, v in record.items() if k != "btns"}
                    record = {**record, "t": effective_text, "source": source}
                    evidence.append(record)
                    if exact or mentioned_self or private or edited_button or deleted_cmd_reply:
                        replied.append(effective_text)
                        last_related = time.monotonic()
                if last_related is not None and time.monotonic() - last_related >= idle_after and (is_complete is None or is_complete(replied)):
                    break
                step_wait = min(.2, idle_after if last_related is not None else .2, max(0, deadline - time.monotonic()))
                await asyncio.sleep(step_wait)
        finally:
            self._jumped_button_slice = False
            await self._disarm_popup_capture()
        self.last_replied, self.last_evidence = replied, evidence
        self.last_allowed_mids = sorted(allowed)
        return found

    async def _visible(self, selectors):
        try:
            await self._first(selectors, timeout=150)
            return True
        except RuntimeError:
            return False


    async def list_folders(self):
        """列出 Telegram 的会话分组（文件夹）名称。只读，不发送任何消息。"""
        await self.ensure_login()
        await self._wait_dialog_list()
        return await self._list_folders_raw()

    async def _open_folder(self, name):
        """切换到指定分组标签（界面导航，不发送任何消息）。"""
        try:
            ok = await self.page.evaluate("""(name) => {
                const bars = [...document.querySelectorAll('.folders-tabs-scrollable, .folders-sidebar')];
                const bar = bars.find(el => el.checkVisibility && el.checkVisibility()) || bars[0];
                if (!bar) return false;
                let target = null;
                for (const el of bar.querySelectorAll('*')) {
                    let direct = '';
                    for (const n of el.childNodes)
                        if (n.nodeType === 3) direct += n.textContent;
                    direct = direct.trim();
                    if (!direct) continue;
                    const base = direct.replace(/\\s*\\d+$/, '').trim();
                    if (base === name) { target = el; break; }
                }
                if (!target) return false;
                target.click();  // 事件冒泡到 K 的分组切换处理器
                return true;
            }""", name)
            if not ok:
                return False
            await self.page.wait_for_timeout(1500)
            return True
        except Exception:
            return False

    _TOPICS_JS = r"""({peer,scroll=false}) => {
        const clean=v=>String(v||'').replace(/[\uE000-\uF8FF\u200b-\u200f\uFEFF]/g,'').replace(/\s+/g,' ').trim();
        const visible=e=>{if(!e?.checkVisibility())return false;const r=e.getBoundingClientRect();return r.right>0&&r.left<innerWidth&&r.bottom>0&&r.top<innerHeight};
        const pane=[...document.querySelectorAll('.topics-slider .topics-container')].find(p=>visible(p)&&
            p.querySelector('.sidebar-header .peer-title[data-peer-id], .sidebar-header__title .peer-title[data-peer-id]')?.getAttribute('data-peer-id')===peer);
        if(!pane)return null;
        const items=[...pane.querySelectorAll('a[data-peer-id][data-thread-id]')].filter(e=>e.dataset.peerId===peer&&/^[1-9]\d*$/.test(e.dataset.threadId)).map(e=>({
            id:e.dataset.threadId,title:clean(e.querySelector('.row-title .peer-title')?.textContent),
            closed:!!e.querySelector('.topic-closed, .tgico-lock')
        })).filter(e=>e.title);
        const sc=pane.querySelector('.scrollable-y');let moved=false;
        if(sc&&scroll){const before=sc.scrollTop;sc.scrollTop+=Math.max(100,sc.clientHeight*.8);moved=sc.scrollTop>before;}
        return {is_forum:true,items,moved};
    }"""

    async def list_topics(self, chat_ref, title=None, folder=None):
        """Identify the exact peer and read its topic drawer; never touch a composer."""
        peer=str(chat_ref)
        if not _is_int_peer(peer):
            raise ValueError('请从会话列表选择数字 ID，再读取话题')
        if not peer.startswith('-'):
            return {'is_forum':False,'topics':[]}
        await self.ensure_login()
        current=await self.page.evaluate(self._TOPICS_JS,{'peer':peer})
        if not current:
            await self._close_topic_panel()
            await self.page.evaluate('peer=>{location.hash=peer}',peer)
            ready_js="""peer=>{
                const topics=("""+self._TOPICS_JS+""")({peer});
                if(topics)return topics;
                const info=("""+self._CHAT_VIEW_JS+""")();
                const row=[...document.querySelectorAll('.chatlist-chat')].find(e=>e.dataset.peerId===peer&&!e.closest('.topics-slider'));
                if(info.pid===peer&&!info.topic_id&&!row?.querySelector('.is-forum'))return {is_forum:false};
                return false;
            }"""
            try:
                handle=await self.page.wait_for_function(ready_js,arg=peer,timeout=3500)
            except Exception:
                if folder:await self._open_folder(folder)
                row=await self._scroll_find(peer,time.monotonic()+5)
                if row is not None:await row.click(timeout=2500)
                elif title:await self._open_by_search(str(title),int(peer),allow_topic_pane=True)
                handle=await self.page.wait_for_function(ready_js,arg=peer,timeout=6000)
            current=await handle.json_value();await handle.dispose()
        if not current['is_forum']:
            return {'is_forum':False,'topics':[]}
        found={};stable=0;deadline=time.monotonic()+15
        while time.monotonic()<deadline:
            data=await self.page.evaluate(self._TOPICS_JS,{'peer':peer,'scroll':True})
            if not data:raise RuntimeError('话题面板已改变，请重新读取')
            before=len(found)
            for item in data['items']:found[item['id']]=item
            stable=stable+1 if not data['moved'] and len(found)==before else 0
            if stable>=3:break
            await asyncio.sleep(.2)
        if stable<3:raise RuntimeError('话题列表尚未加载完整，请刷新话题')
        if not found:raise RuntimeError('已识别论坛群，但未读取到话题，请刷新后选择')
        return {'is_forum':True,'topics':list(found.values())}

    _DIALOG_LIST_JS = r"""({position=0, advance=false, readyOnly=false} = {}) => {
        const visible = el => el?.checkVisibility() && el.getBoundingClientRect().width > 0;
        const main = document.querySelector('#chatlist-container') || document;
        const selected = document.querySelector('.folders-tabs-scrollable [aria-selected="true"][aria-controls]');
        const pane = selected && document.getElementById(selected.getAttribute('aria-controls'));
        const lists = [...(pane || main).querySelectorAll('ul.chatlist')].filter(list => {
            const scroller = list.closest('.scrollable-y');
            const tab = list.closest('.tabs-tab');
            return visible(list) && visible(scroller || list) && !list.closest('.topics-slider') &&
                (!tab || tab.classList.contains('active'));
        });
        const populated = lists.find(el => el.querySelector('.chatlist-chat[data-peer-id]'));
        const empty = [...(pane || main).querySelectorAll('.chatlist-parts.active[data-placeholder-type] > .empty-placeholder')].some(visible);
        if (readyOnly) return !!populated || empty;
        const list = populated || lists[0];
        if (!list) return {items: [], next: position, empty, atEnd: false};
        const scroller = list.closest('.scrollable-y');
        const bottom = scroller ? Math.max(0, Math.floor(scroller.scrollHeight - scroller.clientHeight)) : 0;
        const current = Math.min(Math.floor(position), bottom);
        if (scroller && Math.abs(scroller.scrollTop - current) > 3) {
            // Repainting the list can move the scroll bar independently of the scan.
            scroller.scrollTop = current;
            const settled = Math.abs(scroller.scrollTop - current) > 3 ? Math.floor(scroller.scrollTop) : current;
            return {items: [], next: settled, empty: false, atEnd: false};
        }
        const items = lists.filter(el => el.closest('.scrollable-y') === scroller)
            .flatMap(el => [...el.querySelectorAll('.chatlist-chat[data-peer-id]')]).map(row => ({
            pid: row.dataset.peerId,
            is_forum: row.classList.contains('is-forum') || !!row.querySelector('.is-forum'),
            title: (row.querySelector('.user-title, .peer-title')?.textContent || '').replace(/[\uE000-\uF8FF\u200b-\u200f\uFEFF]/g, '').replace(/\s+/g, ' ').trim()
        }));
        const atEnd = current >= bottom - 2;
        const next = advance && scroller && items.length ? Math.min(bottom, current + Math.max(1, Math.floor(scroller.clientHeight * .8))) : current;
        if (scroller && next > current) scroller.scrollTop = next;
        return {items, next, empty: !items.length && empty, atEnd};
    }"""

    async def _wait_dialog_list(self, timeout=18000):
        try:
            handle = await self.page.wait_for_function(self._DIALOG_LIST_JS, arg={'readyOnly': True}, timeout=timeout)
            await handle.dispose()
        except PlaywrightTimeoutError as error:
            raise RuntimeError('Telegram 未返回会话列表。请刷新重试，或返回后输入会话 ID / @用户名。') from error

    async def list_chats(self, folder=None, on_progress=None):
        """Wait for the active chat list before reading its virtualized rows."""
        await self.ensure_login()
        await self._wait_dialog_list()
        if folder:
            if not await self._open_folder(folder):
                raise RuntimeError(f'文件夹「{folder}」不存在或无法打开')
            await self._wait_dialog_list()
        else:
            all_chats = self.page.locator('.folders-tabs-scrollable [data-filter-id="0"]:visible').first
            if await all_chats.count() and await all_chats.get_attribute('aria-selected') != 'true':
                await all_chats.click(timeout=2500)
                await all_chats.and_(self.page.locator('[aria-selected="true"]')).wait_for(timeout=3500)
                await self._wait_dialog_list()
        initial = await self.page.evaluate(self._DIALOG_LIST_JS, {})
        if initial.get('empty'):
            return []
        await asyncio.sleep(.15)
        result, seen = [], set()
        position = 0
        end_since = None
        complete = False
        loop = asyncio.get_running_loop()
        for _ in range(250):
            data = await self.page.evaluate(self._DIALOG_LIST_JS, {'position': position, 'advance': True})
            position = data['next']
            added = 0
            for it in data.get("items", []):
                pid = it.get("pid")
                if pid and pid not in seen:
                    seen.add(pid)
                    added += 1
                    result.append({"id": pid, "title": it.get("title") or "", "is_forum": bool(it.get('is_forum')),
                                   "type": "论坛群 · 含话题" if it.get('is_forum') else "私聊/机器人" if not str(pid).startswith("-")
                                   else "群组/频道"})
            if on_progress:
                try:
                    on_progress(len(result))
                except Exception:
                    pass
            if on_progress is None and added and \
                    (len(result) // 50) > ((len(result) - added) // 50):
                log.info("已读取 %d 个会话…", len(result))
            if data['atEnd'] and not added:
                if end_since is None:
                    end_since = loop.time()
                # Telegram can fetch another page asynchronously at the current bottom.
                if loop.time() - end_since >= 3:
                    complete = True
                    break
            else:
                end_since = None
            await asyncio.sleep(0.3)
        # 回到列表顶部，避免影响后续操作
        try:
            await self.page.evaluate(self._DIALOG_LIST_JS, {})
        except Exception:
            pass
        if not result or not complete:
            raise RuntimeError('Telegram 会话列表尚未加载完成，请刷新重试。')
        return result

    _DELETE_PREFLIGHT_JS = r"""(peer) => {
        const visible = el => {
            if (!el) return false;
            if (typeof el.checkVisibility === 'function' && !el.checkVisibility()) return false;
            const r = el.getBoundingClientRect ? el.getBoundingClientRect() : {width: 0, height: 0};
            return r.width > 0 || r.height > 0 || el.offsetParent !== null;
        };
        const activeChats = [...document.querySelectorAll('.chat.active')].filter(visible);
        const root = (peer && activeChats.find(c =>
            c.querySelector(`.peer-title[data-peer-id="${peer}"], [data-peer-id="${peer}"]`)
        )) || activeChats[0] || document;
        const hasMenu = [...document.querySelectorAll('.btn-menu.contextmenu, .btn-menu.active')].some(visible);
        const isSelecting = [...root.querySelectorAll('.selection-container, .selection-wrapper, .bubbles.is-selecting')].some(visible);
        const isEditing = [...root.querySelectorAll('.chat-input .btn-send.edit, .chat-input button.edit')].some(visible);
        const hasBlockingPopup = [...document.querySelectorAll('.popup.active, .popup-confirmation, .popup-delete-chat, .popup-delete-megagroup-messages')].some(visible);
        return {hasMenu, isSelecting, isEditing, hasBlockingPopup};
    }"""

    _PREPARE_DELETE_BUBBLE_JS = r"""({peer, mid, expectedText, sentTs, token}) => {
        const norm = v => String(v || '').replace(/[\u200b-\u200f\uFEFF\uFE0E\uFE0F\uE000-\uF8FF]/g, '').replace(/\s+/g, ' ').trim();
        const visible = el => {
            if (!el) return false;
            if (typeof el.checkVisibility === 'function' && !el.checkVisibility()) return false;
            const r = el.getBoundingClientRect ? el.getBoundingClientRect() : {width: 0, height: 0};
            return r.width > 0 || r.height > 0 || el.offsetParent !== null;
        };
        const matchMid = (bMid, target) => {
            const s = String(bMid || ''), t = String(target || '');
            if (!s || !t) return false;
            if (s === t) return true;
            if (String(peer || '').startsWith('-') && /^\d+$/.test(t) && /^\d+$/.test(s)) {
                const n = Number(t);
                if (n < 4294967296) return s === String(4294967296 + n);
                return s === String(n - 4294967296);
            }
            return false;
        };
        const activeChats = [...document.querySelectorAll('.chat.active')].filter(visible);
        const root = (peer && activeChats.find(c =>
            c.querySelector(`.peer-title[data-peer-id="${peer}"], [data-peer-id="${peer}"]`)
        )) || activeChats[0] || document;
        document.querySelectorAll('[data-checkin-del-target]').forEach(el => el.removeAttribute('data-checkin-del-target'));
        const visibleNodes = [...root.querySelectorAll('.bubbles .bubble[data-mid]')].filter(b => {
            if (!visible(b)) return false;
            const bp = b.dataset.peerId;
            return !(bp && peer && bp !== String(peer));
        });
        let minMid = null, maxMid = null;
        for (const vb of visibleNodes) {
            const raw = String(vb.dataset.mid || '').trim();
            if (/^\d+$/.test(raw)) {
                const val = Number(raw);
                if (minMid === null || val < minMid) minMid = val;
                if (maxMid === null || val > maxMid) maxMid = val;
            }
        }
        const allBubbles = visibleNodes.filter(b => matchMid(b.dataset.mid, mid));
        const pane = [...root.querySelectorAll('.bubbles')].find(visible);
        const hasLoader = [...root.querySelectorAll('.bubbles .preloader, .bubbles .bubbles-loading, .bubbles .preloader-container')].some(e => !e.closest('.bubble') && visible(e));
        const hasLoadedSlice = !!(root.querySelector('.bubbles .bubble[data-mid]') || root.querySelector('.no-messages, .empty-placeholder, .bubbles-empty'));
        const chatReady = !!(pane && !hasLoader && hasLoadedSlice);
        const goDownVisible = [...root.querySelectorAll('.bubbles-go-down')].some(visible);
        const scrollable = pane ? (pane.scrollHeight - pane.clientHeight) : 0;
        const atBottom = !goDownVisible && (!pane || scrollable <= 24 || (pane.scrollHeight - pane.clientHeight - pane.scrollTop) <= 80);
        if (!allBubbles.length) return {found: false, chatReady, atBottom, minMid, maxMid, visibleCount: visibleNodes.length};
        if (allBubbles.length > 1) return {found: true, match: false, reason: '存在多个同 ID 气泡，安全拒绝删除'};
        const b = allBubbles[0];
        if (!b.classList.contains('is-out')) return {found: true, match: false, reason: '目标气泡非本人发出（缺少 is-out），绝对禁止删除'};
        if (b.classList.contains('is-sending') || b.classList.contains('is-error') || b.classList.contains('is-forwarded')) {
            return {found: true, match: false, reason: '目标气泡处于发送中/错误/转发状态，安全拒绝删除'};
        }
        const hasRealMedia = [...b.querySelectorAll('.attachment, media-photo, media-video, audio-element, poll-element, .document-container, .document')].some(el => !el.closest('.webpage, .reply'));
        if (hasRealMedia) {
            return {found: true, match: false, reason: '目标气泡包含附件或媒体组件，与纯文本记录不符'};
        }
        const ts = Number(b.dataset.timestamp || 0);
        if (sentTs !== null && sentTs !== undefined && ts > 0 && Math.abs(ts - Number(sentTs)) > 600) {
            return {found: true, match: false, reason: '目标气泡时间戳与发送记录偏差过大'};
        }
        const hadTimeNode = !!b.querySelector('.time');
        const message = b.querySelector('.message');
        const rawBody = message?.querySelector('[data-message-text-source]') || message;
        let text = '';
        if (rawBody) {
            const clone = rawBody.cloneNode(true);
            clone.querySelectorAll('br').forEach(br => br.replaceWith('\n'));
            clone.querySelectorAll('img[alt]').forEach(img => img.replaceWith(img.alt));
            clone.querySelectorAll('.time, .time-inner, .reactions, reactions-element, .reply-markup, .reply, .name, .bubble-name, .avatar, .peer-title, .webpage, .post-views').forEach(n => n.remove());
            text = clone.textContent || '';
        } else {
            const clone = b.cloneNode(true);
            clone.querySelectorAll('br').forEach(br => br.replaceWith('\n'));
            clone.querySelectorAll('img[alt]').forEach(img => img.replaceWith(img.alt));
            clone.querySelectorAll('.time, .time-inner, .reactions, reactions-element, .reply-markup, .reply, .name, .bubble-name, .avatar, .peer-title, .webpage, .post-views').forEach(n => n.remove());
            text = clone.textContent || '';
        }
        let extracted = String(text || '').replace(/[\u200b-\u200f\uFEFF\uE000-\uF8FF]/g, '').trim();
        if (!hadTimeNode) extracted = extracted.replace(/(?:\s*(?:edited|已编辑))?(?:\s*\d{1,2}:\d{2}(?:\s*[AP]M)?){1,2}\s*$/i, '').trim();
        const actualNorm = norm(extracted);
        if (actualNorm !== expectedText) {
            return {found: true, match: false, reason: `气泡正文与发送记录不一致（期望「${expectedText.slice(0, 30)}」，实际「${actualNorm.slice(0, 30)}」）`};
        }
        try {
            b.scrollIntoView({block: 'center', behavior: 'instant'});
        } catch (_) {
            b.scrollIntoView({block: 'center'});
        }
        b.setAttribute('data-checkin-del-target', token);
        return {found: true, match: true};
    }"""

    _FIND_DELETE_MENU_JS = r"""(token) => {
        const norm = v => String(v || '').replace(/[\u200b-\u200f\uFEFF\uE000-\uF8FF]/g, '').replace(/\s+/g, ' ').trim();
        const visible = el => {
            if (!el) return false;
            if (typeof el.checkVisibility === 'function' && !el.checkVisibility()) return false;
            const r = el.getBoundingClientRect ? el.getBoundingClientRect() : {width: 0, height: 0};
            return r.width > 0 || r.height > 0 || el.offsetParent !== null;
        };
        const itemLabel = el => {
            const textNode = el.querySelector('.btn-menu-item-text');
            if (textNode) {
                const clone = textNode.cloneNode(true);
                clone.querySelectorAll('.btn-menu-item-shortcut, .tgico, .btn-menu-item-icon, svg, .c-ripple').forEach(n => n.remove());
                const t = norm(clone.textContent || '');
                if (t) return t;
            }
            const clone = el.cloneNode(true);
            clone.querySelectorAll('.btn-menu-item-shortcut, .tgico, .tgico-delete, .btn-menu-item-icon, svg, .c-ripple').forEach(n => n.remove());
            return norm(clone.textContent || '');
        };
        const menus = [...document.querySelectorAll('.btn-menu.contextmenu, .btn-menu.active')].filter(visible);
        if (!menus.length) return {ready: false};
        if (menus.length > 1) return {ready: true, ok: false, reason: '存在多个上下文菜单，安全中止'};
        const openOwners = [...document.querySelectorAll('.bubble.menu-open, .chatlist-chat.menu-open')];
        if (openOwners.some(el => el.getAttribute('data-checkin-del-target') !== token)) {
            return {ready: true, ok: false, reason: '右键菜单未绑定到目标气泡，安全中止'};
        }
        const menu = menus[0];
        const items = [...menu.querySelectorAll('.btn-menu-item')].filter(el => visible(el) && !el.disabled && el.getAttribute('aria-disabled') !== 'true');
        if (!items.length) return {ready: false};
        const isDelText = s => /^(?:delete|删除|刪除|撤回|удалить)(?:\s+message)?$/i.test(s);
        const isDelItem = el => {
            const t = itemLabel(el);
            const i18nKeys = [el, ...el.querySelectorAll('[data-i18n]')].map(n => n.getAttribute('data-i18n') || '').filter(Boolean);
            const hasBulkI18n = i18nKeys.some(k => /all|chat|history|clear/i.test(k));
            if (hasBulkI18n || (t && /all|chat|history|clear|全部|所有|清空|对话|会话/i.test(t))) return false;
            const hasDeleteI18n = i18nKeys.some(k => /^(?:Delete|Message\.Delete)$/i.test(k));
            const exactText = isDelText(t) || hasDeleteI18n;
            if (!t && !hasDeleteI18n) return false;
            const hasDanger = el.classList.contains('danger') || el.classList.contains('is-danger');
            const iconNodes = [...el.querySelectorAll('.tgico, .btn-menu-item-icon, [class*="tgico-"]')];
            const hasIcon = !!el.querySelector('.tgico-delete, [class*="delete"]')
                || iconNodes.some(n => /^(?:delete|trash)$/i.test(norm(n.textContent || '')) || /delete/i.test(n.dataset?.icon || ''));
            return (exactText && (hasDanger || hasIcon || items.filter(x => isDelText(itemLabel(x))).length === 1))
                || (hasDanger && hasIcon && (hasDeleteI18n || /delete|删除|刪除|撤回|удалить/i.test(t)));
        };
        const matches = items.filter(isDelItem);
        if (matches.length !== 1) {
            return {
                ready: true,
                ok: false,
                zeroMatch: matches.length === 0,
                reason: `上下文菜单中删除项不唯一（命中 ${matches.length} 项），安全中止`,
            };
        }
        return {ready: true, ok: true, el: matches[0]};
    }"""

    _INSPECT_DELETE_POPUP_JS = r"""() => {
        const norm = v => String(v || '').replace(/[\u200b-\u200f\uFEFF\uE000-\uF8FF]/g, '').replace(/\s+/g, ' ').trim();
        const visible = el => {
            if (!el) return false;
            if (typeof el.checkVisibility === 'function' && !el.checkVisibility()) return false;
            const r = el.getBoundingClientRect ? el.getBoundingClientRect() : {width: 0, height: 0};
            return r.width > 0 || r.height > 0 || el.offsetParent !== null;
        };
        const btnLabel = el => {
            const clone = el.cloneNode(true);
            clone.querySelectorAll('.tgico, .btn-menu-item-icon, svg, .c-ripple').forEach(n => n.remove());
            return norm(clone.textContent || '');
        };
        const mega = [...document.querySelectorAll('.popup-delete-megagroup-messages')].some(visible);
        if (mega) return {ready: true, ok: false, reason: '检测到群管删除他人消息弹窗，安全中止'};
        let popups = [...document.querySelectorAll('.popup.popup-delete-chat, .popup.popup-delete-messages')].filter(visible);
        if (!popups.length) {
            const peerPopups = [...document.querySelectorAll('.popup.popup-peer.active, .popup.popup-confirmation.active')].filter(visible);
            const singleDelPopups = peerPopups.filter(p => {
                const txt = norm(p.innerText || p.textContent || '');
                if (!/delete|删除|刪除|撤回|удалить/i.test(txt)) return false;
                if (/clear\s+history|delete\s+chat|leave|清空|删除对话|删除会话|退出群/i.test(txt)) return false;
                return true;
            });
            if (singleDelPopups.length) {
                popups = singleDelPopups;
            } else {
                const anyPopup = [...document.querySelectorAll('.popup.active, .popup-confirmation')].some(visible);
                if (anyPopup) return {ready: true, ok: false, reason: '弹出框类型非单条撤回确认框，安全中止'};
                return {ready: false};
            }
        }
        if (popups.length > 1) return {ready: true, ok: false, reason: '存在多个删除弹窗，安全中止'};
        const popup = popups[0];
        const allBtns = [...popup.querySelectorAll('.popup-buttons button, .popup-buttons .popup-button, .popup-footer button, .popup-footer .popup-button')].filter(visible);
        if (!allBtns.length) return {ready: false};
        const bodyTxt = norm(popup.innerText || popup.textContent || '');
        if (/(?:^|\s)([2-9]\d*|\d{2,})\s*(?:messages?|条消息|則訊息)/i.test(bodyTxt)) {
            return {ready: true, ok: false, reason: '删除确认框包含多条消息提示，安全中止'};
        }
        const checkboxes = [...popup.querySelectorAll('input[type="checkbox"]')];
        if (checkboxes.length > 1) {
            return {ready: true, ok: false, reason: '删除弹窗存在多余复选框，安全中止'};
        }
        let checkTarget = null;
        if (checkboxes.length === 1) {
            const cb = checkboxes[0];
            const row = cb.closest('.popup-peer-checkbox-row, label, .checkbox-field') || cb.parentElement;
            const rowTxt = norm(row?.innerText || row?.textContent || '');
            if (/ban|report|spam|封禁|举报|禁言/i.test(rowTxt)) {
                return {ready: true, ok: false, reason: '删除弹窗包含封禁或举报选项，安全中止'};
            }
            if (!cb.checked) {
                checkTarget = cb.closest('.checkbox-field, label') || cb;
            }
        }
        const dangerBtns = allBtns.filter(btn => {
            if (btn.disabled || btn.getAttribute('aria-disabled') === 'true') return false;
            const t = btnLabel(btn);
            if (/cancel|取消/i.test(t)) return false;
            return btn.classList.contains('danger') || btn.classList.contains('is-danger');
        });
        if (dangerBtns.length !== 1) {
            return {ready: true, ok: false, reason: `删除弹窗确认按钮不唯一（命中 ${dangerBtns.length} 个），安全中止`};
        }
        return {ready: true, ok: true, checkTarget, confirmBtn: dangerBtns[0]};
    }"""

    _DISPATCH_SYNTHETIC_CONTEXTMENU_JS = r"""(token) => {
        const bubble = document.querySelector(`[data-checkin-del-target="${token}"]`);
        if (!bubble) return false;
        try {
            bubble.scrollIntoView({block: 'center', behavior: 'instant'});
        } catch (_) {
            bubble.scrollIntoView({block: 'center'});
        }
        const target = bubble.querySelector('.bubble-content') || bubble.querySelector('.message') || bubble;
        const r = target.getBoundingClientRect();
        if (!(r.width > 0 && r.height > 0)) return false;
        const cx = Math.round(r.left + Math.min(Math.max(16, r.width * 0.45), r.width - 8));
        const cy = Math.round(r.top + Math.min(Math.max(10, r.height * 0.5), r.height - 6));
        const common = {
            bubbles: true,
            cancelable: true,
            composed: true,
            view: window,
            clientX: cx,
            clientY: cy,
            screenX: cx,
            screenY: cy,
            button: 2,
            buttons: 2,
        };
        try {
            if (typeof PointerEvent === 'function') {
                target.dispatchEvent(new PointerEvent('pointerdown', {...common, pointerId: 1, pointerType: 'mouse', isPrimary: true}));
            }
        } catch (_) {}
        target.dispatchEvent(new MouseEvent('mousedown', common));
        target.dispatchEvent(new MouseEvent('mouseup', {...common, buttons: 0}));
        target.dispatchEvent(new MouseEvent('contextmenu', {...common, buttons: 0}));
        return true;
    }"""

    async def delete_own_message(self, mid, expected_text, *, sent_ts=None, allow_hash_jump=True):
        """Delete one verified outgoing text message with 8-layer identity/content safety locks."""
        mid_str = str(mid or '').strip()
        if not (mid_str.isdigit() and int(mid_str) > 0):
            return {'ok': False, 'status': 'skipped_mismatch', 'reason': '仅支持纯正整数正式消息 ID，拒绝临时或无效 ID'}
        expected_norm = _normalize_msg_text(expected_text)
        if not expected_norm:
            return {'ok': False, 'status': 'skipped_mismatch', 'reason': '缺少消息原文指纹，拒绝删除'}

        await self.assert_destination(require_composer=False)
        peer_str = str(self._expected_peer or '').strip()
        topic_id_str = str(self._expected_topic_id or '').strip()

        pre = await self.page.evaluate(self._DELETE_PREFLIGHT_JS, peer_str)
        if pre.get('hasMenu'):
            try:
                await self.page.keyboard.press('Escape')
                await asyncio.sleep(0.15)
            except Exception:
                pass
        if pre.get('isSelecting'):
            try:
                await self.page.keyboard.press('Escape')
                await asyncio.sleep(0.15)
            except Exception:
                pass
            pre = await self.page.evaluate(self._DELETE_PREFLIGHT_JS, peer_str)
            if pre.get('isSelecting'):
                return {'ok': False, 'status': 'skipped_mismatch', 'reason': '会话处于多选状态，为防误删已安全跳过'}
        if pre.get('isEditing'):
            return {'ok': False, 'status': 'skipped_mismatch', 'reason': '输入框处于编辑消息状态，已安全跳过'}
        if pre.get('hasBlockingPopup'):
            return {'ok': False, 'status': 'skipped_mismatch', 'reason': '页面存在未关闭确认弹窗，已安全跳过'}

        token = uuid.uuid4().hex[:12]
        jumped = False
        try:
            prep_args = {
                'peer': peer_str,
                'mid': mid_str,
                'expectedText': expected_norm,
                'sentTs': float(sent_ts) if sent_ts is not None else None,
                'token': token,
            }
            prep = await self.page.evaluate(self._PREPARE_DELETE_BUBBLE_JS, prep_args)
            if not prep.get('found'):
                if not allow_hash_jump:
                    return {'ok': False, 'status': 'not_in_view', 'reason': '目标气泡当前未在屏幕视口，留待批外跳转清理'}
                jumped = True
                mid_num = int(mid_str)
                # Telegram Web K Hash 路由在超级群/频道（负数 peer）中使用短服务器消息 ID（减去 2^32 偏移）
                route_mids = [str(mid_num - 4294967296), mid_str] if (peer_str.startswith('-') and mid_num >= 4294967296) else [mid_str]
                for idx_r, r_mid in enumerate(route_mids):
                    route = f"{peer_str}?message={r_mid}" + (f"&thread={topic_id_str}" if topic_id_str else "")
                    await self._set_hash(route, force=True)
                    wait_sec = 2.6 if (len(route_mids) > 1 and idx_r == 0) else (1.4 if len(route_mids) > 1 else 3.5)
                    jump_deadline = time.monotonic() + wait_sec
                    while time.monotonic() < jump_deadline:
                        await self.assert_destination(require_composer=False)
                        prep = await self.page.evaluate(self._PREPARE_DELETE_BUBBLE_JS, prep_args)
                        if prep.get('found'):
                            break
                        await asyncio.sleep(0.15)
                    if prep.get('found'):
                        break
                if not prep.get('found'):
                    if prep.get('chatReady'):
                        cur_min = prep.get('minMid')
                        cur_max = prep.get('maxMid')
                        target_cmp = mid_num
                        if peer_str.startswith('-') and cur_max is not None:
                            if cur_max < 4294967296 and mid_num >= 4294967296:
                                target_cmp = mid_num - 4294967296
                            elif cur_max >= 4294967296 and mid_num < 4294967296:
                                target_cmp = mid_num + 4294967296
                        if cur_min is not None and target_cmp < cur_min:
                            return {'ok': False, 'status': 'error', 'reason': '跳转历史切片未到达目标位置，暂缓重试'}
                        if cur_max is not None and target_cmp > cur_max and not prep.get('atBottom', True):
                            return {'ok': False, 'status': 'error', 'reason': '当前停留在较旧历史切片，未覆盖目标消息，暂缓重试'}
                        return {'ok': True, 'status': 'already_gone', 'reason': '消息已不存在，安全跳过'}
                    return {'ok': False, 'status': 'error', 'reason': '未能定位待删除消息所在列表，暂缓重试'}

            if not prep.get('match'):
                return {'ok': False, 'status': 'skipped_mismatch', 'reason': prep.get('reason') or '气泡核验不一致，安全拒绝删除'}

            await asyncio.sleep(0.06)
            target_sel = f'[data-checkin-del-target="{token}"]'
            click_target = None
            for sub in (f'{target_sel} .bubble-content', f'{target_sel} .message', target_sel):
                loc = self.page.locator(sub).first
                if await loc.count() and await loc.is_visible():
                    click_target = loc
                    break
            if click_target is None:
                return {'ok': False, 'status': 'error', 'reason': '目标气泡不可见，暂缓重试'}

            async def _safe_click_rechecked(el, js_fn, js_arg, prop_name, *, timeout=1500, allow_none=False):
                try:
                    await el.click(timeout=timeout)
                    return
                except Exception as click_err:
                    recheck = await self.page.evaluate_handle(js_fn, js_arg) if js_arg is not None else await self.page.evaluate_handle(js_fn)
                    try:
                        reinfo = await recheck.evaluate('v => ({ready: v.ready, ok: v.ok})')
                        if not (reinfo.get('ready') and reinfo.get('ok')):
                            raise click_err
                        re_prop = await recheck.get_property(prop_name)
                        try:
                            re_el = re_prop.as_element()
                            if re_el is None:
                                if allow_none:
                                    return
                                raise click_err
                            await re_el.evaluate('node => node.click()')
                        finally:
                            await re_prop.dispose()
                    finally:
                        await recheck.dispose()

            await self._dismiss_transient_overlays()
            right_clicked = False
            try:
                await click_target.click(button='right', timeout=1800)
                right_clicked = True
            except Exception:
                pass
            if not right_clicked:
                await self.page.evaluate(self._DISPATCH_SYNTHETIC_CONTEXTMENU_JS, token)

            menu_started = time.monotonic()
            menu_deadline = menu_started + 2.4
            synthetic_retried = not right_clicked
            zero_match_since = None
            menu_res = None
            while time.monotonic() < menu_deadline:
                handle = await self.page.evaluate_handle(self._FIND_DELETE_MENU_JS, token)
                try:
                    info = await handle.evaluate('v => ({ready: v.ready, ok: v.ok, zeroMatch: !!v.zeroMatch, reason: v.reason || ""})')
                    if info.get('ready'):
                        if not info.get('ok'):
                            # 兼容 Web K 异步追加权限菜单项：0 命中时给予最多 0.35s 渲染宽限期，多命中（>=2）则立即拦截
                            if info.get('zeroMatch'):
                                if zero_match_since is None:
                                    zero_match_since = time.monotonic()
                                if time.monotonic() - zero_match_since < 0.35 and time.monotonic() + 0.08 < menu_deadline:
                                    await asyncio.sleep(0.08)
                                    continue
                            try:
                                await self.page.keyboard.press('Escape')
                            except Exception:
                                pass
                            return {'ok': False, 'status': 'skipped_mismatch', 'reason': info.get('reason') or '菜单校验未通过，安全中止'}
                        el_prop = await handle.get_property('el')
                        try:
                            del_item = el_prop.as_element()
                            if del_item is None:
                                return {'ok': False, 'status': 'error', 'reason': '未能取得删除菜单项句柄'}
                            await _safe_click_rechecked(del_item, self._FIND_DELETE_MENU_JS, token, 'el', timeout=1500)
                        finally:
                            await el_prop.dispose()
                        menu_res = True
                        break
                finally:
                    await handle.dispose()
                if not synthetic_retried and time.monotonic() - menu_started >= 0.55:
                    synthetic_retried = True
                    try:
                        await self.page.evaluate(self._DISPATCH_SYNTHETIC_CONTEXTMENU_JS, token)
                    except Exception:
                        pass
                await asyncio.sleep(0.08)

            if not menu_res:
                try:
                    await self.page.keyboard.press('Escape')
                except Exception:
                    pass
                return {'ok': False, 'status': 'error', 'reason': '右键删除菜单超时未弹出，暂缓重试'}

            popup_deadline = time.monotonic() + 2.8
            confirmed = False
            while time.monotonic() < popup_deadline:
                handle = await self.page.evaluate_handle(self._INSPECT_DELETE_POPUP_JS)
                try:
                    info = await handle.evaluate('v => ({ready: v.ready, ok: v.ok, reason: v.reason || ""})')
                    if info.get('ready'):
                        if not info.get('ok'):
                            try:
                                await self.page.keyboard.press('Escape')
                            except Exception:
                                pass
                            return {'ok': False, 'status': 'skipped_mismatch', 'reason': info.get('reason') or '删除弹窗校验未通过，安全中止'}
                        cb_prop = await handle.get_property('checkTarget')
                        try:
                            cb_el = cb_prop.as_element()
                            if cb_el is not None:
                                await _safe_click_rechecked(cb_el, self._INSPECT_DELETE_POPUP_JS, None, 'checkTarget', timeout=1200, allow_none=True)
                                try:
                                    await self.page.evaluate(r"""() => {
                                        const p = [...document.querySelectorAll('.popup.popup-delete-chat, .popup.popup-delete-messages, .popup.popup-peer.active')].find(el => typeof el.checkVisibility !== 'function' || el.checkVisibility());
                                        const cb = p && p.querySelector('input[type="checkbox"]');
                                        if (cb && !cb.checked) cb.click();
                                    }""")
                                except Exception:
                                    pass
                        finally:
                            await cb_prop.dispose()
                        btn_prop = await handle.get_property('confirmBtn')
                        try:
                            confirm_btn = btn_prop.as_element()
                            if confirm_btn is None:
                                return {'ok': False, 'status': 'error', 'reason': '未能取得删除确认按钮句柄'}
                            await _safe_click_rechecked(confirm_btn, self._INSPECT_DELETE_POPUP_JS, None, 'confirmBtn', timeout=1500)
                        finally:
                            await btn_prop.dispose()
                        confirmed = True
                        break
                finally:
                    await handle.dispose()
                await asyncio.sleep(0.08)

            if not confirmed:
                try:
                    await self.page.keyboard.press('Escape')
                except Exception:
                    pass
                return {'ok': False, 'status': 'error', 'reason': '删除确认弹窗超时未出现，已安全取消'}

            gone_deadline = time.monotonic() + 5.5
            while time.monotonic() < gone_deadline:
                gone = await self.page.evaluate(r"""tok => {
                    const el = document.querySelector(`[data-checkin-del-target="${tok}"]`);
                    if (!el) return true;
                    return typeof el.checkVisibility === 'function' ? !el.checkVisibility() : false;
                }""", token)
                if gone:
                    log.info('[%s] 已安全删除本人消息 mid=%s', self.name, mid_str)
                    return {'ok': True, 'status': 'deleted', 'reason': ''}
                await asyncio.sleep(0.1)

            return {'ok': False, 'status': 'error', 'reason': '已点击删除但气泡未在预期时间内消失'}
        finally:
            try:
                await self._dismiss_transient_overlays()
            except Exception:
                pass
            try:
                await self.page.evaluate(r"""tok => {
                    document.querySelectorAll(`[data-checkin-del-target="${tok}"]`).forEach(el => el.removeAttribute('data-checkin-del-target'));
                }""", token)
            except Exception:
                pass
            if jumped:
                try:
                    await self.page.evaluate(self._LATEST_VIEW_JS, {'peer': peer_str, 'forceClick': True})
                    await self.page.evaluate(self._LATEST_VIEW_JS, {'peer': peer_str, 'align': True})
                except Exception:
                    pass


_SUPERGROUP_MID_OFFSET = 4294967296


def _short_mid_int(peer, mid_val):
    s = str(mid_val or '').strip()
    if not s.isdigit():
        return 0
    n = int(s)
    if str(peer or '').startswith('-') and n >= _SUPERGROUP_MID_OFFSET:
        return n - _SUPERGROUP_MID_OFFSET
    return n


def _short_mid_float(peer, mid_val):
    """Parse integer or temporary fractional Web K data-mid (e.g. 4294967396.001) into comparable short mid float."""
    s = str(mid_val or '').strip()
    if not s:
        return 0.0
    try:
        n = float(s)
    except ValueError:
        return 0.0
    if not math.isfinite(n) or n <= 0:
        return 0.0
    if str(peer or '').startswith('-') and n >= _SUPERGROUP_MID_OFFSET:
        return n - _SUPERGROUP_MID_OFFSET
    return n


def _expand_peer_mids(peer, mids):
    out = set()
    is_group = str(peer or '').startswith('-')
    for m in (mids or ()):
        s = str(m or '').strip()
        if not s:
            continue
        out.add(s)
        if is_group and s.isdigit():
            n = int(s)
            if n < _SUPERGROUP_MID_OFFSET:
                out.add(str(_SUPERGROUP_MID_OFFSET + n))
            else:
                out.add(str(n - _SUPERGROUP_MID_OFFSET))
    return out


def _normalize_msg_text(value):
    return ' '.join(re.sub(r'[\u200b-\u200f\uFEFF\uFE0E\uFE0F\uE000-\uF8FF]', '', str(value or '')).split()).strip()


def _normalize_draft_cmp(value):
    s = re.sub(r'[\u200b-\u200f\uFEFF]', '', str(value or '')).replace('\u00a0', ' ').replace('\r\n', '\n').replace('\r', '\n')
    return '\n'.join(re.sub(r'[ \t]+', ' ', ln).strip() for ln in s.split('\n')).strip()


def random_delay(lo, hi):
    import random
    return random.randint(lo, hi)


# ---------- 单命令入口 ----------

def load_cfg():
    import yaml
    path = BASE_DIR / "config.yaml"
    try:
        with open(path, encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
        if not isinstance(cfg, dict):
            raise ValueError("配置必须是对象")
        return cfg
    except (OSError, ValueError, yaml.YAMLError) as error:
        sys.exit(f"无法读取 config.yaml：{error}")


def find_account(cfg, name):
    for acc in cfg.get("accounts") or []:
        if acc.get("name") == name:
            return acc
    sys.exit(f"config.yaml 里找不到账号：{name}")


async def cmd_login(name):
    cfg = load_cfg()
    acc = find_account(cfg, name)
    if not await WebEngine(acc, cfg).login_interactive():
        raise SystemExit("登录未完成")


async def cmd_test(name):
    cfg = load_cfg()
    acc = find_account(cfg, name)
    eng = WebEngine(acc, cfg)
    if not (cfg.get('_skip_proxy_preflight') or cfg.get('skip_proxy_preflight')):
        await eng.preflight_network()
    await eng.launch()
    try:
        ok = await eng.is_logged_in()
        print("登录状态：", "✅ 有效" if ok else "❌ 失效（需要重新 login）")
        if ok:
            eng.marker().write_text("ok", encoding="utf-8")
    finally:
        await eng.close()


class HeadlessQrLoginSession:
    """In-memory headless QR + 2FA login bridge for remote/cloud web console use."""

    _QR_CANVAS_SELECTORS = (
        '#auth-pages [class*="qrContainer"] canvas',
        '[class*="qrContainer"] canvas',
        '#auth-pages canvas[class*="qrCanvas"]',
        'canvas[class*="qrCanvas"]',
        '.page-signQR canvas',
        '.qr-container canvas',
        'canvas.qr-canvas',
        '.auth-image canvas',
        '#auth-pages [class*="pageSignQR"] canvas',
    )
    _QR_SELECTORS = (
        *_QR_CANVAS_SELECTORS,
        '#auth-pages [class*="qrContainer"] svg:not(.preloader-circular)',
        '[class*="qrContainer"] svg:not(.preloader-circular)',
        '.page-signQR .qr-container',
        '.page-signQR .auth-image',
        '.qr-container',
        '.auth-image svg:not(.preloader-circular)',
        '.auth-image',
        '#auth-pages [class*="qrContainer"]',
        '[class*="qrContainer"]',
    )
    _QR_LOADING_SELECTORS = (
        '#auth-pages [class*="qrContainer"]',
        '[class*="qrContainer"]',
        '#auth-pages [class*="pageSignQR"]',
        '.page-signQR .qr-container',
        '.page-signQR .auth-image',
    )
    _QR_SWITCH_SELECTORS = (
        '#auth-pages button:has-text("Log in by QR Code")',
        '#auth-pages button:has-text("QR Code")',
        '#auth-pages button:has-text("二维码")',
        '.page-sign button:has-text("Log in by QR Code")',
        '.page-sign button:has-text("QR Code")',
        '.page-sign button:has-text("二维码")',
        'button:has-text("Log in by QR Code")',
        'button:has-text("使用二维码")',
    )
    _PASSWORD_SELECTORS = (
        '.page-password input[type="password"]',
        '#auth-pages input[type="password"]',
        'input[name="notsearch_password"]',
        'input[type="password"]',
    )

    def __init__(self, account, cfg, *, timeout_seconds=300, on_done=None, engine_cls=None):
        self.account_name = str(account['name'])
        self.account = dict(account)
        self.cfg = {**dict(cfg or {}), 'web_headless': True}
        self.timeout_seconds = max(30, min(600, int(timeout_seconds)))
        self.on_done = on_done
        self._engine_cls = engine_cls or WebEngine
        self.engine = self._engine_cls(self.account, self.cfg)

        self.status = 'starting'
        self.phase = '正在启动无头浏览器并连接 Telegram Web…'
        self.qr_image = ''
        self.qr_seq = 0
        self.password_hint = ''
        self.password_submitting = False
        self.password_error = ''
        self.error = ''
        self.started_monotonic = time.monotonic()
        self._last_qr_hash = ''
        self._loading_since = None
        self._reload_attempts = 0
        self._cancel_requested = False
        self._task = None
        self._action_lock = asyncio.Lock()
        self._close_lock = asyncio.Lock()
        self._closed = False
        self._done_event = asyncio.Event()

    async def _close_engine_once(self):
        async with self._close_lock:
            if self._closed:
                return
            self._closed = True
            try:
                await self.engine.close()
            except Exception:
                pass

    def is_active(self):
        return self.status in ('starting', 'waiting_qr', 'awaiting_password')

    def is_finished(self):
        return (not self.is_active()) and self._done_event.is_set()

    def snapshot(self):
        remaining = max(0, int(round(self.timeout_seconds - (time.monotonic() - self.started_monotonic))))
        return {
            'ok': True,
            'account': self.account_name,
            'active': self.is_active(),
            'status': self.status,
            'phase': self.phase,
            'qr_image': self.qr_image,
            'qr_seq': self.qr_seq,
            'password_hint': self.password_hint,
            'password_submitting': self.password_submitting,
            'password_error': self.password_error,
            'error': self.error,
            'remaining_seconds': remaining if self.is_active() else 0,
        }

    async def _confirm_logged_in(self):
        page = self.engine.page
        if page and hasattr(page, 'wait_for_function'):
            try:
                await page.wait_for_function(
                    f"() => {{ const hasTelegramAuth = {_HAS_TELEGRAM_AUTH_JS}; return Boolean(document.querySelector('.chatlist-chat[data-peer-id]') && hasTelegramAuth(window.localStorage)); }}",
                    timeout=5000,
                )
            except Exception:
                pass
        await asyncio.sleep(1.0)
        if self.engine.profile.exists():
            try:
                self.engine.marker().write_text('ok', encoding='utf-8')
            except OSError:
                pass
        if hasattr(self.engine, '_cleanup_staged_session_files'):
            self.engine._cleanup_staged_session_files()
        if hasattr(self.engine, 'resolve_self_user_id'):
            try:
                await self.engine.resolve_self_user_id(persist=True, retries=2)
            except Exception:
                pass
        self.status = 'completed'
        self.qr_image = ''
        self.password_error = ''
        self.password_submitting = False
        self.phase = '登录成功，已保存离线会话'
        self.error = ''

    async def _visible_first(self, selectors):
        page = self.engine.page
        if not page:
            return None
        for sel in selectors:
            try:
                loc = page.locator(sel)
                cnt = await loc.count()
                for idx in range(min(cnt, 8)):
                    cand = loc.nth(idx)
                    if await cand.is_visible():
                        return cand
            except Exception:
                continue
        return None

    async def _detect_password_hint(self):
        page = self.engine.page
        if not page or not hasattr(page, 'evaluate'):
            return ''
        try:
            hint = await page.evaluate(r"""() => {
                const selectors = ['.page-password input[type="password"]', '#auth-pages input[type="password"]', 'input[name="notsearch_password"]', 'input[type="password"]'];
                for (const sel of selectors) {
                    for (const inp of document.querySelectorAll(sel)) {
                        if (!inp.checkVisibility || !inp.checkVisibility()) continue;
                        const field = inp.closest('.input-field');
                        const lbl = field?.querySelector('.input-field-label, label');
                        const lblTxt = String(lbl?.textContent || '').trim();
                        const ph = String(inp.getAttribute('placeholder') || '').trim();
                        const sub = String(document.querySelector('.page-password .subtitle, .page-password p, #auth-pages .subtitle, #auth-pages p')?.textContent || '').trim();
                        const chosen = lblTxt && !/^(password|密码)$/i.test(lblTxt) ? lblTxt : (ph && !/^(password|密码)$/i.test(ph) ? ph : '');
                        return chosen || sub.slice(0, 80);
                    }
                }
                return '';
            }""")
            return str(hint or '').strip()
        except Exception:
            return ''

    async def _probe_qr_element(self, cand):
        """Check whether candidate holds a painted QR code (vs. loading preloader) and extract PNG when possible."""
        if not hasattr(cand, 'evaluate'):
            return {'ready': True, 'loading_only': False, 'data_url': ''}
        try:
            res = await cand.evaluate(r"""(el) => {
                if (!el) return {ready: false, loading_only: false, data_url: ''};
                const cvs = el.tagName === 'CANVAS' ? el : el.querySelector('canvas');
                if (cvs) {
                    if (cvs.width < 80 || cvs.height < 80) {
                        return {ready: false, loading_only: true, data_url: ''};
                    }
                    try {
                        const ctx2d = cvs.getContext('2d');
                        if (!ctx2d) return {ready: true, loading_only: false, data_url: ''};
                        const data = ctx2d.getImageData(0, 0, cvs.width, cvs.height).data;
                        let dark = 0;
                        for (let i = 0; i < data.length; i += 4) {
                            if (data[i + 3] > 20 && (data[i] < 180 || data[i + 1] < 180 || data[i + 2] < 180)) {
                                dark++;
                                if (dark >= 20) break;
                            }
                        }
                        if (dark < 20) {
                            return {ready: false, loading_only: true, data_url: ''};
                        }
                        // Paint onto an opaque white offscreen canvas so dark mode and fading preloaders never obscure QR scans.
                        const pad = 16;
                        const off = document.createElement('canvas');
                        off.width = cvs.width + pad * 2;
                        off.height = cvs.height + pad * 2;
                        const offCtx = off.getContext('2d');
                        if (offCtx) {
                            offCtx.fillStyle = '#ffffff';
                            offCtx.fillRect(0, 0, off.width, off.height);
                            offCtx.drawImage(cvs, pad, pad);
                            const dataUrl = off.toDataURL('image/png');
                            if (dataUrl && dataUrl.startsWith('data:image/png;base64,')) {
                                return {ready: true, loading_only: false, data_url: dataUrl};
                            }
                        }
                    } catch (e) {
                        return {ready: true, loading_only: false, data_url: ''};
                    }
                    return {ready: true, loading_only: false, data_url: ''};
                }
                const svgs = el.tagName.toLowerCase() === 'svg' ? [el] : Array.from(el.querySelectorAll('svg'));
                for (const svg of svgs) {
                    if (svg.classList && svg.classList.contains('preloader-circular')) continue;
                    const rect = svg.getBoundingClientRect();
                    if (rect.width >= 80 && rect.height >= 80) {
                        return {ready: true, loading_only: false, data_url: ''};
                    }
                }
                const imgs = el.tagName === 'IMG' ? [el] : Array.from(el.querySelectorAll('img'));
                for (const img of imgs) {
                    if (img.complete && img.naturalWidth >= 80 && img.naturalHeight >= 80) {
                        return {ready: true, loading_only: false, data_url: ''};
                    }
                }
                const cls = typeof el.className === 'string' ? el.className : '';
                if (
                    el.querySelector('.preloader, .preloader-circular, [class*="preloader"]') ||
                    el.closest('.preloader, [class*="preloader"]') ||
                    /qrContainer|qr-container|auth-image/.test(cls)
                ) {
                    return {ready: false, loading_only: true, data_url: ''};
                }
                return {ready: true, loading_only: false, data_url: ''};
            }""")
            if isinstance(res, dict):
                return {
                    'ready': bool(res.get('ready')),
                    'loading_only': bool(res.get('loading_only')),
                    'data_url': str(res.get('data_url') or ''),
                }
        except Exception:
            pass
        return {'ready': True, 'loading_only': False, 'data_url': ''}

    async def _capture_qr_once(self):
        page = self.engine.page
        if not page:
            return False
        qr_el = None
        inline_data_url = ''
        saw_loading = False
        for sel in self._QR_SELECTORS:
            try:
                loc = page.locator(sel)
                cnt = await loc.count()
                for idx in range(min(cnt, 5)):
                    cand = loc.nth(idx)
                    if await cand.is_visible():
                        box = await cand.bounding_box()
                        if box and box.get('width', 0) >= 80 and box.get('height', 0) >= 80:
                            probe = await self._probe_qr_element(cand)
                            if probe['ready']:
                                qr_el = cand
                                inline_data_url = probe['data_url']
                                break
                            if probe['loading_only']:
                                saw_loading = True
                if qr_el is not None:
                    break
            except Exception:
                continue

        if qr_el is None:
            if not saw_loading and await self._visible_first(self._QR_LOADING_SELECTORS) is not None:
                saw_loading = True
            if saw_loading:
                now_m = time.monotonic()
                if self._loading_since is None:
                    self._loading_since = now_m
                if not self.qr_image:
                    self.phase = '已连接 Telegram Web，正在生成登录二维码，请稍候…'
                if (now_m - self._loading_since) >= 40.0 and self._reload_attempts < 2 and hasattr(page, 'reload'):
                    self._reload_attempts += 1
                    self._loading_since = now_m
                    self.phase = f'二维码生成超时，正在自动重试连接 Telegram Web（第 {self._reload_attempts}/2 次）…'
                    try:
                        await page.reload(wait_until='domcontentloaded', timeout=15000)
                    except Exception:
                        pass
                return False

            btn = await self._visible_first(self._QR_SWITCH_SELECTORS)
            if btn is not None:
                try:
                    await btn.click(timeout=1500)
                    await asyncio.sleep(0.6)
                except Exception:
                    pass
                return False
            return False

        self._loading_since = None
        raw_png = None
        if inline_data_url.startswith('data:image/png;base64,'):
            try:
                decoded = base64.b64decode(inline_data_url.split(',', 1)[1], validate=True)
                if decoded.startswith(b'\x89PNG') and len(decoded) > 32:
                    raw_png = decoded
            except Exception:
                raw_png = None
        if not raw_png:
            try:
                raw_png = await qr_el.screenshot(type='png')
            except Exception:
                try:
                    box = await qr_el.bounding_box()
                    if box and box.get('width', 0) >= 80 and box.get('height', 0) >= 80:
                        raw_png = await page.screenshot(type='png', clip=box)
                except Exception:
                    raw_png = None
        if not raw_png:
            return False
        digest = hashlib.sha256(raw_png).hexdigest()
        if digest != self._last_qr_hash:
            self._last_qr_hash = digest
            self.qr_image = 'data:image/png;base64,' + base64.b64encode(raw_png).decode('ascii')
            self.qr_seq += 1
        self.status = 'waiting_qr'
        self.phase = '请使用手机 Telegram 扫描下方二维码（设置 → 设备 → 连接桌面设备）'
        return True

    async def run(self):
        self._task = asyncio.current_task()
        self.started_monotonic = time.monotonic()
        try:
            if self._engine_cls is WebEngine and isinstance(self.engine, WebEngine) and not (self.cfg.get('_skip_proxy_preflight') or self.cfg.get('skip_proxy_preflight')):
                self.phase = '正在检测网络与 VPN 代理连通性…'
                await self.engine.preflight_network()
            await self.engine.launch()
            self.phase = '无头浏览器已就绪，正在打开 Telegram Web 登录页…'
            if await _call_is_logged_in(self.engine, allow_relogin=True):
                await self._confirm_logged_in()
                return self.snapshot()

            deadline = self.started_monotonic + self.timeout_seconds
            web_k_fix_attempts = 0
            while not self._cancel_requested and time.monotonic() < deadline:
                if self.status == 'completed':
                    return self.snapshot()
                async with self._action_lock:
                    if self._cancel_requested or self.status == 'completed':
                        break
                    try:
                        page = getattr(self.engine, 'page', None)
                        cur_url = str(getattr(page, 'url', '') or '') if page is not None else ''
                        if ('/a/' in cur_url or '/z/' in cur_url) and '/k/' not in cur_url and web_k_fix_attempts < 3 and hasattr(self.engine, 'ensure_web_k'):
                            if await self.engine.ensure_web_k():
                                web_k_fix_attempts += 1
                        if await self.engine._looks_logged_in_now():
                            await self._confirm_logged_in()
                            return self.snapshot()
                        pwd_el = await self._visible_first(self._PASSWORD_SELECTORS)
                        if pwd_el is not None:
                            if self.status != 'awaiting_password':
                                self.password_hint = await self._detect_password_hint()
                                self.qr_image = ''
                                self.status = 'awaiting_password'
                                self.phase = '扫码已确认，请输入 Telegram 两步验证密码'
                        else:
                            self.password_error = ''
                            await self._capture_qr_once()
                    except asyncio.CancelledError:
                        raise
                    except Exception as poll_err:
                        log.debug('[%s] 远程扫码轮询瞬态异常：%s', self.account_name, poll_err)
                await asyncio.sleep(0.7 if (self.status == 'starting' and not self.qr_image) else 1.2)

            if self._cancel_requested and self.status != 'completed':
                self.status = 'cancelled'
                self.qr_image = ''
                self.phase = '用户已取消扫码登录'
            elif self.status not in ('completed', 'failed', 'cancelled'):
                self.status = 'failed'
                self.qr_image = ''
                self.error = '扫码登录超时，请关闭弹窗后重试'
                self.phase = self.error
        except asyncio.CancelledError:
            self.status = 'cancelled'
            self.qr_image = ''
            self.phase = '用户已取消扫码登录'
        except Exception as err:
            self.status = 'failed'
            self.qr_image = ''
            self.error = str(err) or '无头浏览器登录启动失败'
            self.phase = self.error
            log.warning('[%s] 无头网页扫码异常：%s', self.account_name, err)
        finally:
            async def _qr_cleanup():
                try:
                    await asyncio.wait_for(self._action_lock.acquire(), timeout=12.5)
                    try:
                        await self._close_engine_once()
                    finally:
                        self._action_lock.release()
                except asyncio.TimeoutError:
                    await self._close_engine_once()
                except Exception:
                    await self._close_engine_once()
                self._done_event.set()
                if self.on_done:
                    try:
                        self.on_done(self)
                    except Exception:
                        pass

            cleanup_task = asyncio.create_task(_qr_cleanup())
            cancelled_in_finally = False
            while not cleanup_task.done():
                try:
                    await asyncio.shield(cleanup_task)
                except asyncio.CancelledError:
                    cancelled_in_finally = True
            if cancelled_in_finally:
                raise asyncio.CancelledError()
        return self.snapshot()

    async def submit_password(self, password):
        pwd = str(password or '')
        if not pwd:
            raise ValueError('请输入两步验证密码')
        if self.status == 'completed':
            return self.snapshot()
        if self.status != 'awaiting_password':
            raise RuntimeError('当前不处于两步验证密码输入阶段')
        if self.password_submitting:
            raise RuntimeError('正在提交验证密码，请稍候')

        async with self._action_lock:
            if self.status == 'completed':
                return self.snapshot()
            if self.status != 'awaiting_password':
                raise RuntimeError('当前登录状态已变化，请核对弹窗状态')
            if self.password_submitting:
                raise RuntimeError('正在提交验证密码，请稍候')
            self.password_submitting = True
            self.password_error = ''
            self.phase = '正在校验两步验证密码…'
            try:
                pwd_el = await self._visible_first(self._PASSWORD_SELECTORS)
                if pwd_el is None:
                    if await self.engine._looks_logged_in_now():
                        await self._confirm_logged_in()
                        self.password_submitting = False
                        return self.snapshot()
                    raise RuntimeError('页面上未找到两步验证密码输入框')
                prev_err_txt = ''
                try:
                    prev_err_txt = await self.engine.page.evaluate(r"""() => {
                        const els = document.querySelectorAll('.page-password .input-field.error .input-field-label, .page-password .input-field-input.error, .page-password .error, #auth-pages .input-field.error .input-field-label, #auth-pages .input-field-input.error');
                        for (const el of els) {
                            const vis = typeof el.checkVisibility === 'function' ? el.checkVisibility() : Boolean(el.offsetParent);
                            if (!vis) continue;
                            const txt = String(el.textContent || '').trim();
                            if (txt) return txt;
                        }
                        return '';
                    }""")
                except Exception:
                    prev_err_txt = ''
                await pwd_el.click(timeout=1500)
                await pwd_el.fill('')
                await pwd_el.fill(pwd)
                await self.engine.page.keyboard.press('Enter')
                await asyncio.sleep(1.0)
                if not await self.engine._looks_logged_in_now():
                    submit_btn = await self._visible_first((
                        '.page-password button.btn-primary',
                        '.page-password button[type="submit"]',
                        '#auth-pages button.btn-primary',
                        '#auth-pages button[type="submit"]',
                    ))
                    if submit_btn is not None:
                        try:
                            btn_busy = await submit_btn.evaluate(
                                "el => Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true' || el.classList.contains('is-loading') || el.querySelector('.preloader, .preloader-container'))"
                            ) if hasattr(submit_btn, 'evaluate') else False
                            if not btn_busy:
                                await submit_btn.click(timeout=1000)
                        except Exception:
                            pass

                submit_ts = time.monotonic()
                wait_until = submit_ts + 10.0
                while time.monotonic() < wait_until and not self._cancel_requested:
                    await asyncio.sleep(0.45)
                    if await self.engine._looks_logged_in_now():
                        await self._confirm_logged_in()
                        self.password_submitting = False
                        return self.snapshot()
                    err_txt = ''
                    try:
                        err_txt = await self.engine.page.evaluate(r"""() => {
                            const els = document.querySelectorAll('.page-password .input-field.error .input-field-label, .page-password .input-field-input.error, .page-password .error, #auth-pages .input-field.error .input-field-label, #auth-pages .input-field-input.error');
                            for (const el of els) {
                                const vis = typeof el.checkVisibility === 'function' ? el.checkVisibility() : Boolean(el.offsetParent);
                                if (!vis) continue;
                                const txt = String(el.textContent || '').trim();
                                if (txt) return txt;
                            }
                            return '';
                        }""")
                    except Exception:
                        err_txt = ''
                    if err_txt and prev_err_txt and err_txt == prev_err_txt and (time.monotonic() - submit_ts) < 0.9:
                        continue
                    if err_txt:
                        lower_err = err_txt.lower()
                        if any(k in lower_err for k in ('flood', 'too many requests', '频繁', '稍后再试', 'network', 'disconnected', 'timeout')):
                            sanitized = re.sub(r'https?://\S+', '', err_txt).strip()
                            self.password_error = f'两步验证遇到限流或网络异常：{sanitized[:120]}'
                        else:
                            self.password_error = '两步验证密码不正确，请核对后重试'
                        self.phase = self.password_error
                        try:
                            await pwd_el.fill('')
                        except Exception:
                            pass
                        self.password_submitting = False
                        return self.snapshot()

                if await self.engine._looks_logged_in_now():
                    await self._confirm_logged_in()
                else:
                    self.password_error = '两步验证密码未通过或响应超时，请核对后重试'
                    self.phase = self.password_error
                self.password_submitting = False
                return self.snapshot()
            finally:
                self.password_submitting = False

    def cancel(self):
        self._cancel_requested = True
        if self._task and not self._task.done():
            self._task.cancel()

    async def wait_closed(self, timeout=15):
        try:
            await asyncio.wait_for(self._done_event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) < 3 or sys.argv[1] not in ("login", "test"):
        print(__doc__)
        sys.exit(1)
    asyncio.run({"login": cmd_login, "test": cmd_test}[sys.argv[1]](sys.argv[2]))
