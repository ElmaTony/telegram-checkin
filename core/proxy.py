"""Unified proxy resolution, system proxy probing, and HTTP/SOCKS5 urllib transport."""
import base64
from concurrent.futures import ThreadPoolExecutor
import http.client
import ipaddress
import os
import re
import socket
import ssl
import struct
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

COMMON_PROXY_PORTS = [
    ("http", 7890),    # Clash / Mihomo 混合端口
    ("http", 7897),    # Clash Verge 默认
    ("http", 10809),   # v2rayN HTTP
    ("socks5", 10808), # v2rayN SOCKS5
    ("http", 7891),    # Clash HTTP
    ("socks5", 7891),  # Clash SOCKS5
    ("http", 2081),    # sing-box / nekoray HTTP
    ("socks5", 2080),  # sing-box / nekoray SOCKS5
    ("socks5", 1080),  # 通用 SOCKS5
    ("http", 7892),
    ("http", 7893),
    ("http", 10810),
    ("socks5", 10811),
    ("socks5", 1081),
    ("http", 1082),
    ("socks5", 1086),
    ("http", 1087),
    ("http", 12334),
    ("http", 3067),
    ("http", 20171),
    ("socks5", 20170),
    ("http", 20172),
    ("http", 8889),
    ("socks5", 1089),
    ("http", 8118),
    ("http", 6152),
    ("socks5", 6153),
    ("http", 33210),
    ("http", 4780),
    ("http", 15732),
]

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]", "0.0.0.0"}
_PROBE_CACHE_LOCK = threading.Lock()
_PROBE_CACHE = {}  # (host, port) -> (ts, ok)
_PROBE_TTL_SECONDS = 5.0


class ProxyConnectivityError(RuntimeError):
    """Raised when pre-flight proxy or network connectivity fails before launching a browser."""

    def __init__(self, message, *, detail=None):
        super().__init__(message)
        self.sent = False
        self.uncertain = False
        self.detail = dict(detail or {})


def is_real_web_engine(engine, cfg=None):
    """Return True only when engine is an unmocked WebEngine instance and preflight is not disabled."""
    if isinstance(cfg, dict) and (cfg.get("_skip_proxy_preflight") or cfg.get("skip_proxy_preflight")):
        return False
    if engine is None:
        return False
    cls = type(engine)
    return (
        cls.__module__ == "web_engine"
        and cls.__name__ == "WebEngine"
        and hasattr(engine, "preflight_network")
    )


def build_ssl_context(*, verify=True):
    """Build a TLS context merging OS trust store with certifi CA bundle when verify=True."""
    if not verify:
        return ssl._create_unverified_context()
    ctx = ssl.create_default_context()
    try:
        import certifi
        cafile = certifi.where()
        if cafile and os.path.isfile(cafile):
            ctx.load_verify_locations(cafile=cafile)
    except Exception:
        pass
    return ctx


def _format_host(host):
    clean = str(host or "").strip()
    if clean.startswith("[") and clean.endswith("]"):
        return clean
    if ":" in clean:
        return f"[{clean}]"
    return clean


def _is_loopback_host(host):
    clean = str(host or "").strip().lower().strip("[]")
    return clean in {"127.0.0.1", "localhost", "::1", "0.0.0.0"}


def _tcp_listening(host, port, timeout=0.25, *, use_cache=True):
    if not host or not port:
        return False
    raw_clean = str(host).strip().lower().strip("[]")
    if raw_clean == "localhost":
        targets = ["127.0.0.1", "::1"]
    elif raw_clean == "0.0.0.0":
        targets = ["127.0.0.1"]
    else:
        targets = [str(host).strip().strip("[]")]
    key = (",".join(targets), int(port))
    now_m = time.monotonic()
    if use_cache:
        with _PROBE_CACHE_LOCK:
            cached = _PROBE_CACHE.get(key)
            if cached and (now_m - cached[0]) < _PROBE_TTL_SECONDS:
                return cached[1]
    ok = False
    for probe_host in targets:
        try:
            with socket.create_connection((probe_host, int(port)), timeout=timeout):
                ok = True
                break
        except OSError:
            continue
    if use_cache:
        with _PROBE_CACHE_LOCK:
            _PROBE_CACHE[key] = (now_m, ok)
    return ok


def _probe_common_ports(host="127.0.0.1", *, timeout=0.35, use_cache=True):
    clean_host = str(host or "127.0.0.1").strip() or "127.0.0.1"
    unique_ports = []
    seen_ports = set()
    for _scheme, port in COMMON_PROXY_PORTS:
        if port not in seen_ports:
            seen_ports.add(port)
            unique_ports.append(port)

    results = {}
    # Windows 未监听回环端口会阻塞满 socket timeout，需用足够并发确保总扫描耗时保持亚秒级
    with ThreadPoolExecutor(max_workers=min(24, max(1, len(unique_ports)))) as pool:
        futs = {port: pool.submit(_tcp_listening, clean_host, port, timeout, use_cache=use_cache) for port in unique_ports}
        for port, fut in futs.items():
            try:
                results[port] = bool(fut.result())
            except Exception:
                results[port] = False

    host_fmt = _format_host(clean_host)
    active = []
    seen_urls = set()
    for scheme, port in COMMON_PROXY_PORTS:
        if results.get(port):
            url = f"{scheme}://{host_fmt}:{port}"
            if url not in seen_urls:
                seen_urls.add(url)
                active.append(url)
    return active


def _build_proxy_dict(raw):
    value = str(raw or "").strip().strip(";").strip()
    if not value or value.lower() in ("direct", "none"):
        return None
    if value.startswith("//"):
        value = "http:" + value
    if "://" not in value:
        value = "http://" + value
    try:
        parsed = urllib.parse.urlsplit(value)
        port = parsed.port
    except ValueError:
        return None
    host = parsed.hostname
    if not host:
        return None
    scheme = (parsed.scheme or "http").lower()
    if scheme == "socks":
        scheme = "socks5"
    if scheme not in ("http", "https", "socks4", "socks5", "socks5h"):
        return None
    host_fmt = _format_host(host)
    netloc = f"{host_fmt}:{port}" if port else host_fmt
    clean_path = "" if (parsed.path or "") == "/" and not parsed.query else (parsed.path or "")
    server = urllib.parse.urlunsplit((scheme, netloc, clean_path, parsed.query or "", ""))
    result = {"server": server}
    if parsed.username is not None:
        result["username"] = urllib.parse.unquote(parsed.username)
        if parsed.password is not None:
            result["password"] = urllib.parse.unquote(parsed.password)
    return result


def to_playwright_proxy(proxy_dict):
    """Convert internal proxy dict (which may contain socks5h://) into Playwright-compatible form."""
    if not isinstance(proxy_dict, dict):
        return None
    srv = str(proxy_dict.get("server") or "").strip()
    if not srv:
        return None
    out = dict(proxy_dict)
    parsed = urllib.parse.urlsplit(srv)
    if parsed.scheme.lower() == "socks5h":
        out["server"] = urllib.parse.urlunsplit(("socks5", parsed.netloc, parsed.path, parsed.query, ""))
    return out


def format_proxy_url(proxy_dict):
    """Build full proxy URL (safely quoting credentials and preserving IPv6 brackets)."""
    if not isinstance(proxy_dict, dict):
        return None
    server = str(proxy_dict.get("server") or "").strip()
    if not server:
        return None
    try:
        parsed = urllib.parse.urlsplit(server)
        port = parsed.port
    except ValueError:
        return None
    host = parsed.hostname
    if not host:
        return None
    host_fmt = _format_host(host)
    netloc = f"{host_fmt}:{port}" if port else host_fmt
    if proxy_dict.get("username") is not None or proxy_dict.get("password") is not None:
        user = urllib.parse.quote(str(proxy_dict.get("username") or ""), safe="")
        pwd = urllib.parse.quote(str(proxy_dict.get("password") or ""), safe="")
        netloc = f"{user}:{pwd}@{netloc}"
    return urllib.parse.urlunsplit((parsed.scheme.lower(), netloc, parsed.path, parsed.query, ""))


def _proxy_is_reachable(proxy_url, *, timeout=0.8, use_cache=True):
    parsed = urllib.parse.urlsplit(proxy_url)
    host = parsed.hostname
    if not host:
        return False
    port = parsed.port
    if port is None:
        scheme = (parsed.scheme or "http").lower()
        port = 1080 if scheme.startswith("socks") else (443 if scheme == "https" else 80)
    if _is_loopback_host(host):
        return _tcp_listening(host, port, timeout=timeout, use_cache=use_cache)
    return True


def _parse_windows_proxy_server(raw):
    """Parse Windows Internet Settings ProxyServer strings robustly (tolerates semicolons, spaces, and schemes)."""
    text = str(raw or "").strip().strip(";").strip()
    if not text:
        return []
    if "=" not in text:
        out = []
        seen = set()
        for part in text.split(";"):
            item = part.strip()
            if not item:
                continue
            d = _build_proxy_dict(item)
            if d:
                u = format_proxy_url(d)
                if u and u not in seen:
                    seen.add(u)
                    out.append((u, u.lower().startswith("socks")))
        return out

    order_weight = {"https": 0, "http": 1, "all": 2, "socks5": 3, "socks": 3, "socks4": 4}
    parsed_items = []
    for part in text.split(";"):
        seg = part.strip()
        if not seg or "=" not in seg:
            continue
        proto, addr = seg.split("=", 1)
        proto_l = proto.strip().lower()
        addr_s = addr.strip()
        if not addr_s:
            continue
        if "://" not in addr_s:
            # Windows 注册表中 https=host:port 指“HTTPS 流量走该代理”，代理节点本身通常仍使用 HTTP CONNECT
            if proto_l in ("http", "https", "all"):
                candidate = f"http://{addr_s}"
            elif proto_l in ("socks", "socks5", "socks5h"):
                candidate = f"socks5://{addr_s}"
            elif proto_l == "socks4":
                candidate = f"socks4://{addr_s}"
            else:
                candidate = f"http://{addr_s}"
        else:
            candidate = addr_s
        d = _build_proxy_dict(candidate)
        if d:
            u = format_proxy_url(d)
            if u:
                parsed_items.append((order_weight.get(proto_l, 9), u, proto_l in ("socks", "socks5", "socks5h")))

    parsed_items.sort(key=lambda item: item[0])
    out = []
    seen = set()
    for _w, u, pref_s5 in parsed_items:
        if u not in seen:
            seen.add(u)
            out.append((u, pref_s5))
    return out


def _read_local_pac_proxies(pac_url, *, timeout=1.5, max_bytes=262144):
    """Extract proxy candidates from a local file:// or loopback AutoConfigURL PAC script only."""
    raw = str(pac_url or "").strip()
    if not raw:
        return []
    try:
        parsed = urllib.parse.urlsplit(raw)
    except ValueError:
        return []
    scheme = (parsed.scheme or "").lower()
    content = ""
    try:
        if scheme == "file":
            pac_path = urllib.request.url2pathname(parsed.path or "")
            netloc_raw = (parsed.netloc or "").strip()
            netloc_low = netloc_raw.lower()
            if netloc_raw and netloc_low != "localhost" and not pac_path.startswith("\\\\"):
                if re.fullmatch(r"[a-zA-Z]:", netloc_raw):
                    pac_path = f"{netloc_raw}{pac_path}"
                else:
                    pac_path = f"//{netloc_raw}{pac_path}"
            if pac_path and os.path.isfile(pac_path):
                with open(pac_path, "rb") as fh:
                    content = fh.read(max_bytes).decode("utf-8", errors="ignore")
        elif scheme in ("http", "https") and _is_loopback_host(parsed.hostname):
            req = urllib.request.Request(raw, headers={"User-Agent": "telegram-checkin-pac-reader"})
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({}),
                urllib.request.HTTPSHandler(context=build_ssl_context()),
            )
            with opener.open(req, timeout=timeout) as resp:
                content = resp.read(max_bytes).decode("utf-8", errors="ignore")
        else:
            return []
    except Exception:
        return []

    if not content:
        return []
    out = []
    seen = set()
    for directive, hostport in re.findall(r'\b(PROXY|HTTPS|SOCKS5|SOCKS4|SOCKS)\s+([^\s;"\'\)]+:\d{1,5})', content, flags=re.IGNORECASE):
        dir_u = directive.upper()
        if dir_u in ("SOCKS5", "SOCKS"):
            cand = f"socks5://{hostport}"
            pref_s5 = True
        elif dir_u == "SOCKS4":
            cand = f"socks4://{hostport}"
            pref_s5 = False
        elif dir_u == "HTTPS":
            cand = f"https://{hostport}"
            pref_s5 = False
        else:
            cand = f"http://{hostport}"
            pref_s5 = False
        d = _build_proxy_dict(cand)
        if d:
            u = format_proxy_url(d)
            if u and u not in seen:
                seen.add(u)
                out.append((u, pref_s5))
    return out


def _parse_winhttp_settings_blob(raw_bytes):
    """Parse binary WinHttpSettings REG_BINARY blob safely when manual proxy flag (0x02) is set."""
    if not isinstance(raw_bytes, (bytes, bytearray)) or len(raw_bytes) < 16:
        return []
    try:
        _ver, _cnt, flags, proxy_len = struct.unpack_from("<IIII", raw_bytes, 0)
    except struct.error:
        return []
    if not (flags & 0x02) or proxy_len <= 0 or proxy_len > 4096 or 16 + proxy_len > len(raw_bytes):
        return []
    proxy_str = bytes(raw_bytes[16:16 + proxy_len]).decode("ascii", errors="ignore").rstrip("\x00")
    return _parse_windows_proxy_server(proxy_str)


def _read_windows_registry_proxies():
    """Read active and stale-loopback proxy settings across HKCU, logged-in HKEY_USERS SIDs, and WinHTTP."""
    if sys.platform != "win32":
        return [], []
    try:
        import winreg
    except ImportError:
        return [], []

    active = []
    stale_loopback = []

    def _query_val(key, name, default=None):
        try:
            val, _vtype = winreg.QueryValueEx(key, name)
            return val
        except OSError:
            return default

    def _read_internet_settings(root_key, subkey):
        try:
            with winreg.OpenKey(root_key, subkey, 0, winreg.KEY_READ) as key:
                enable = bool(int(_query_val(key, "ProxyEnable", 0) or 0))
                server = str(_query_val(key, "ProxyServer", "") or "").strip()
                pac_url = str(_query_val(key, "AutoConfigURL", "") or "").strip()
        except (OSError, ValueError, TypeError):
            return
        if enable and server:
            active.extend(_parse_windows_proxy_server(server))
        elif not enable and server:
            for u, pref_s5 in _parse_windows_proxy_server(server):
                host = urllib.parse.urlsplit(u).hostname
                if _is_loopback_host(host):
                    stale_loopback.append((u, pref_s5))
        if pac_url:
            active.extend(_read_local_pac_proxies(pac_url))

    inet_subkey = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
    _read_internet_settings(winreg.HKEY_CURRENT_USER, inet_subkey)

    # 开机自启计划任务默认以 SYSTEM (S-1-5-18) 运行，需补充扫描已登录桌面用户的 HKEY_USERS 配置单元
    try:
        with winreg.OpenKey(winreg.HKEY_USERS, "", 0, winreg.KEY_READ) as users_root:
            idx = 0
            while True:
                try:
                    sid = winreg.EnumKey(users_root, idx)
                except OSError:
                    break
                idx += 1
                sid_u = str(sid or "").strip()
                if (
                    not sid_u
                    or sid_u.upper() in (".DEFAULT", "S-1-5-18", "S-1-5-19", "S-1-5-20")
                    or "_CLASSES" in sid_u.upper()
                ):
                    continue
                _read_internet_settings(winreg.HKEY_USERS, f"{sid_u}\\{inet_subkey}")
    except OSError:
        pass

    conn_subkey = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Internet Settings\Connections"
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, conn_subkey, 0, winreg.KEY_READ) as conn_key:
            blob = _query_val(conn_key, "WinHttpSettings")
            if isinstance(blob, (bytes, bytearray)):
                active.extend(_parse_winhttp_settings_blob(blob))
    except OSError:
        pass

    return active, stale_loopback


def _normalize_candidate_urls(raw_url, *, prefer_socks5=False):
    d = _build_proxy_dict(raw_url)
    if not d:
        return []
    url = format_proxy_url(d)
    if not url:
        return []
    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme.lower()
    out = []
    # Windows registry turns `socks=...` into socks4:// on http/https keys; prefer socks5 first on loopback.
    if scheme == "socks4" and prefer_socks5:
        out.append(urllib.parse.urlunsplit(("socks5", parsed.netloc, parsed.path, parsed.query, "")))
        return out
    # Local proxies misconfigured as https:// usually speak plain HTTP CONNECT on loopback.
    if scheme == "https" and _is_loopback_host(parsed.hostname):
        out.append(urllib.parse.urlunsplit(("http", parsed.netloc, parsed.path, parsed.query, "")))
    out.append(url)
    return out


def get_system_proxy_urls(*, use_cache=True):
    """Return ordered, reachable proxy URLs from OS settings and environment variables."""
    env_keys = (
        "HTTPS_PROXY", "https_proxy",
        "HTTP_PROXY", "http_proxy",
        "ALL_PROXY", "all_proxy",
        "SOCKS5_PROXY", "socks5_proxy",
        "SOCKS_PROXY", "socks_proxy",
    )
    raw_candidates = []
    for k in env_keys:
        v = os.environ.get(k, "").strip()
        if v:
            is_socks_env = k.lower().startswith("socks")
            if is_socks_env and "://" not in v:
                v = f"socks5://{v}"
            raw_candidates.append((v, is_socks_env))

    win_active, win_stale = _read_windows_registry_proxies()
    raw_candidates.extend(win_active)

    try:
        proxies = urllib.request.getproxies() or {}
    except Exception:
        proxies = {}

    socks_raw = str(proxies.get("socks") or "").strip()
    socks5_raw = str(proxies.get("socks5") or "").strip()
    all_raw = str(proxies.get("all") or "").strip()
    https_raw = str(proxies.get("https") or "").strip()
    http_raw = str(proxies.get("http") or "").strip()

    for val, from_socks in (
        (https_raw, https_raw.lower().startswith("socks4://") and bool(socks_raw)),
        (http_raw, http_raw.lower().startswith("socks4://") and bool(socks_raw)),
        (all_raw, True),
        (socks5_raw, True),
        (socks_raw, True),
    ):
        if val:
            raw_candidates.append((val, from_socks))

    raw_candidates.extend(win_stale)

    ordered = []
    seen = set()
    for raw_val, pref_s5 in raw_candidates:
        for cand in _normalize_candidate_urls(raw_val, prefer_socks5=pref_s5):
            if cand not in seen and _proxy_is_reachable(cand, timeout=0.8, use_cache=use_cache):
                seen.add(cand)
                ordered.append(cand)
    return ordered


def resolve_proxy(cfg=None, *, respect_direct=True):
    """Resolve Playwright-compatible proxy dict: explicit config -> active OS proxy -> active local port."""
    cfg_dict = cfg if isinstance(cfg, dict) else {}
    explicit = str(cfg_dict.get("web_proxy") or "").strip()
    if explicit.lower() in ("direct", "none"):
        if respect_direct:
            return None
    elif explicit:
        parsed = _build_proxy_dict(explicit)
        return to_playwright_proxy(parsed) if parsed else None

    for sys_url in get_system_proxy_urls():
        parsed = _build_proxy_dict(sys_url)
        if parsed:
            return to_playwright_proxy(parsed)

    host = str(cfg_dict.get("web_proxy_host") or "127.0.0.1").strip() or "127.0.0.1"
    for local_url in _probe_common_ports(host):
        parsed = _build_proxy_dict(local_url)
        if parsed:
            return to_playwright_proxy(parsed)
    return None


def resolve_update_proxy_candidates(cfg=None):
    """Build ordered (proxy_url_or_None, label) list for GitHub updates: active proxies first, direct fallback last."""
    cfg_dict = cfg if isinstance(cfg, dict) else {}
    au = cfg_dict.get("auto_update") if isinstance(cfg_dict.get("auto_update"), dict) else {}
    explicit_upd = str(au.get("proxy") or "").strip()
    if explicit_upd.lower() in ("direct", "none"):
        return [(None, "直连")]
    explicit_web = str(cfg_dict.get("web_proxy") or "").strip()
    web_is_direct = not explicit_upd and explicit_web.lower() in ("direct", "none")

    candidates = []
    seen = set()

    def _add(url):
        if not url:
            return
        scheme = urllib.parse.urlsplit(url).scheme.lower()
        if scheme not in ("http", "https", "socks5", "socks5h", "socks"):
            return
        if url not in seen and _proxy_is_reachable(url):
            seen.add(url)
            candidates.append(url)

    if explicit_upd:
        for u in _normalize_candidate_urls(explicit_upd, prefer_socks5=True):
            _add(u)

    if explicit_web and explicit_web.lower() not in ("direct", "none"):
        for u in _normalize_candidate_urls(explicit_web, prefer_socks5=True):
            _add(u)

    for sys_url in get_system_proxy_urls():
        _add(sys_url)

    host = str(cfg_dict.get("web_proxy_host") or "127.0.0.1").strip() or "127.0.0.1"
    for local_url in _probe_common_ports(host):
        _add(local_url)

    result = [(u, _proxy_label(u)) for u in candidates]
    if web_is_direct:
        return [(None, "直连"), *result]
    result.append((None, "直连"))
    return result


def _proxy_label(proxy_url):
    if not proxy_url:
        return "直连"
    parsed = urllib.parse.urlsplit(proxy_url)
    host = _format_host(parsed.hostname or "")
    port = f":{parsed.port}" if parsed.port else ""
    scheme = (parsed.scheme or "http").upper()
    return f"代理 {scheme} {host}{port}"


def _socks5_connect(proxy_url, dest_host, dest_port, timeout):
    parsed = urllib.parse.urlsplit(proxy_url)
    p_host = (parsed.hostname or "").strip()
    p_port = parsed.port or 1080
    username = urllib.parse.unquote(parsed.username) if parsed.username is not None else None
    password = urllib.parse.unquote(parsed.password) if parsed.password is not None else ""

    sock = socket.create_connection((p_host, p_port), timeout=timeout)
    try:
        if timeout is not None and timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
            sock.settimeout(timeout)
        methods = [0x00]
        if username is not None:
            methods.append(0x02)
        sock.sendall(bytes([0x05, len(methods), *methods]))
        ver_method = _recv_exact(sock, 2)
        if ver_method[0] != 0x05 or ver_method[1] == 0xFF:
            raise OSError("SOCKS5 代理拒绝认证方法")
        if ver_method[1] == 0x02:
            if username is None:
                raise OSError("SOCKS5 代理需要用户名密码认证")
            u_b = username.encode("utf-8")
            p_b = password.encode("utf-8")
            if len(u_b) > 255 or len(p_b) > 255:
                raise OSError("SOCKS5 认证凭据过长")
            sock.sendall(bytes([0x01, len(u_b)]) + u_b + bytes([len(p_b)]) + p_b)
            auth_resp = _recv_exact(sock, 2)
            if auth_resp[1] != 0x00:
                raise OSError("SOCKS5 代理用户名或密码验证失败")
        elif ver_method[1] != 0x00:
            raise OSError(f"不支持的 SOCKS5 认证方式: {ver_method[1]}")

        raw_host = str(dest_host).strip("[]")
        try:
            ip_obj = ipaddress.ip_address(raw_host)
            atyp_byte = 0x01 if ip_obj.version == 4 else 0x04
            addr_payload = bytes([0x05, 0x01, 0x00, atyp_byte]) + ip_obj.packed
        except ValueError:
            host_bytes = raw_host.encode("idna")
            if len(host_bytes) > 255:
                raise OSError("目标主机名过长")
            addr_payload = bytes([0x05, 0x01, 0x00, 0x03, len(host_bytes)]) + host_bytes
        req_pkt = addr_payload + struct.pack(">H", int(dest_port))
        sock.sendall(req_pkt)
        rep = _recv_exact(sock, 4)
        if rep[0] != 0x05 or rep[1] != 0x00:
            raise OSError(f"SOCKS5 代理建连失败（代码 {rep[1]}）")
        atyp = rep[3]
        if atyp == 0x01:
            _recv_exact(sock, 6)
        elif atyp == 0x04:
            _recv_exact(sock, 18)
        elif atyp == 0x03:
            alen = _recv_exact(sock, 1)[0]
            _recv_exact(sock, alen + 2)
        else:
            raise OSError(f"SOCKS5 返回未知地址类型: {atyp}")
        return sock
    except BaseException:
        try:
            sock.close()
        except OSError:
            pass
        raise


def _recv_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise OSError("SOCKS5 代理连接意外关闭")
        buf.extend(chunk)
    return bytes(buf)


def _make_socks5_opener(proxy_url, *, ssl_context=None):
    ctx = ssl_context or build_ssl_context()

    class _SocksHTTPConnection(http.client.HTTPConnection):
        def connect(self):
            self.sock = _socks5_connect(proxy_url, self.host, self.port, self.timeout)

    class _SocksHTTPSConnection(http.client.HTTPSConnection):
        def connect(self):
            raw_sock = _socks5_connect(proxy_url, self.host, self.port, self.timeout)
            use_ctx = getattr(self, "_context", None) or ctx
            try:
                self.sock = use_ctx.wrap_socket(raw_sock, server_hostname=self.host.strip("[]"))
            except BaseException:
                try:
                    raw_sock.close()
                except OSError:
                    pass
                raise

    class _SocksHTTPHandler(urllib.request.HTTPHandler):
        def http_open(self, req):
            return self.do_open(_SocksHTTPConnection, req)

    class _SocksHTTPSHandler(urllib.request.HTTPSHandler):
        def https_open(self, req):
            return self.do_open(_SocksHTTPSConnection, req, context=self._context)

    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _SocksHTTPHandler(),
        _SocksHTTPSHandler(context=ctx),
        urllib.request.HTTPRedirectHandler(),
    )


class _ExplicitProxyHandler(urllib.request.ProxyHandler):
    """Apply an explicit candidate proxy without silently bypassing via env no_proxy."""

    def proxy_open(self, req, proxy, type):
        # 若请求已绑定代理则直接返回 None，避免 https:// 代理自环 CONNECT 递归
        if req.has_proxy():
            return None
        orig_type = req.type
        parsed = urllib.parse.urlsplit(proxy)
        proxy_type = (parsed.scheme or orig_type).lower()
        if not parsed.hostname:
            return None
        host_fmt = _format_host(parsed.hostname)
        hostport = f"{host_fmt}:{parsed.port}" if parsed.port else host_fmt
        if parsed.username is not None:
            user = urllib.parse.unquote(parsed.username)
            pwd = urllib.parse.unquote(parsed.password or "")
            creds = base64.b64encode(f"{user}:{pwd}".encode("utf-8")).decode("ascii")
            req.add_unredirected_header("Proxy-authorization", "Basic " + creds)
        req.set_proxy(hostport, proxy_type)
        if orig_type == proxy_type or orig_type == "https":
            return None
        return self.parent.open(req, timeout=req.timeout)


def _connect_dual_stack(host, port, timeout):
    """Connect trying each IP address family within a split timeout budget to avoid IPv6 blackholes."""
    clean_host = str(host or "").strip("[]")
    is_finite = isinstance(timeout, (int, float)) and timeout > 0
    if not is_finite:
        return socket.create_connection((clean_host, int(port)), timeout=timeout)
    try:
        infos = socket.getaddrinfo(clean_host, int(port), 0, socket.SOCK_STREAM)
    except OSError:
        return socket.create_connection((clean_host, int(port)), timeout=float(timeout))

    buckets = []
    seen_fam = {}
    for info in infos:
        fam = info[0]
        if fam not in seen_fam:
            seen_fam[fam] = []
            buckets.append(seen_fam[fam])
        seen_fam[fam].append(info)

    if not buckets:
        return socket.create_connection((clean_host, int(port)), timeout=float(timeout))

    per_family = float(timeout) if len(buckets) == 1 else min(float(timeout), max(2.0, float(timeout) / len(buckets)))
    deadline = time.monotonic() + float(timeout)
    last_err = None
    for bucket in buckets:
        per_addr = min(per_family, max(1.0, per_family / max(1, min(len(bucket), 3)))) if len(bucket) > 1 else per_family
        for fam, socktype, proto, _canon, sockaddr in bucket[:4]:
            rem_total = deadline - time.monotonic()
            if rem_total <= 0.1:
                break
            sock = None
            try:
                sock = socket.socket(fam, socktype, proto)
                sock.settimeout(min(per_addr, rem_total))
                sock.connect(sockaddr)
                sock.settimeout(float(timeout))
                return sock
            except OSError as err:
                last_err = err
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass
    if last_err is not None:
        raise last_err
    rem_fallback = deadline - time.monotonic()
    if rem_fallback <= 0.1:
        raise TimeoutError(f"连接 {clean_host}:{port} 超时")
    return socket.create_connection((clean_host, int(port)), timeout=rem_fallback)


def _make_direct_opener(*, ssl_context=None):
    ctx = ssl_context or build_ssl_context()

    class _DirectHTTPConnection(http.client.HTTPConnection):
        def connect(self):
            if getattr(self, "_tunnel_host", None) or getattr(self, "source_address", None):
                return super().connect()
            self.sock = _connect_dual_stack(self.host, self.port, self.timeout)

    class _DirectHTTPSConnection(http.client.HTTPSConnection):
        def connect(self):
            if getattr(self, "_tunnel_host", None) or getattr(self, "source_address", None):
                return super().connect()
            raw_sock = _connect_dual_stack(self.host, self.port, self.timeout)
            use_ctx = getattr(self, "_context", None) or ctx
            try:
                self.sock = use_ctx.wrap_socket(raw_sock, server_hostname=self.host.strip("[]"))
            except BaseException:
                try:
                    raw_sock.close()
                except OSError:
                    pass
                raise

    class _DirectHTTPHandler(urllib.request.HTTPHandler):
        def http_open(self, req):
            return self.do_open(_DirectHTTPConnection, req)

    class _DirectHTTPSHandler(urllib.request.HTTPSHandler):
        def https_open(self, req):
            return self.do_open(_DirectHTTPSConnection, req, context=self._context)

    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _DirectHTTPHandler(),
        _DirectHTTPSHandler(context=ctx),
        urllib.request.HTTPRedirectHandler(),
    )


def build_opener_for_proxy(proxy_url, *, ssl_context=None):
    """Build a urllib opener for the given proxy URL (HTTP/HTTPS/SOCKS5/SOCKS5h), or direct opener when None."""
    if not proxy_url:
        return _make_direct_opener(ssl_context=ssl_context)
    parsed = urllib.parse.urlsplit(proxy_url)
    scheme = parsed.scheme.lower()
    if scheme in ("socks5", "socks5h", "socks"):
        return _make_socks5_opener(proxy_url, ssl_context=ssl_context)
    if scheme in ("http", "https"):
        ctx = ssl_context or build_ssl_context()
        return urllib.request.build_opener(
            _ExplicitProxyHandler({"http": proxy_url, "https": proxy_url}),
            urllib.request.HTTPSHandler(context=ctx),
            urllib.request.HTTPRedirectHandler(),
        )
    raise ValueError(f"暂不支持的代理协议：{scheme}")


def _is_github_rate_limit_http(url, http_err):
    if http_err.code == 429:
        return True
    if http_err.code == 403 and "api.github.com" in str(url).lower():
        try:
            rem = http_err.headers.get("X-RateLimit-Remaining") if http_err.headers else None
            if rem is not None and str(rem).strip() == "0":
                return True
        except Exception:
            pass
        return True
    return False


def _sanitize_err_text(err):
    txt = str(err)
    # 兼容密码中包含 `/` 或 `:` 等特殊字符的 URL 凭据脱敏
    def _mask_match(m):
        scheme = m.group(1)
        body = m.group(2)
        if '@' not in body:
            return m.group(0)
        _creds, rest = body.rsplit('@', 1)
        return f'{scheme}***@{rest}'
    return re.sub(r'([a-zA-Z][a-zA-Z0-9+.-]*://)([^\s]+)', _mask_match, txt)


def _redact_proxy_url(raw_url):
    txt = str(raw_url or "").strip()
    if not txt:
        return ""
    try:
        cand = txt if '://' in txt else f'http://{txt}'
        parsed = urllib.parse.urlsplit(cand)
        if parsed.username is not None or parsed.password is not None:
            host = _format_host(parsed.hostname or '')
            port_part = f':{parsed.port}' if parsed.port else ''
            path_part = parsed.path or ''
            if '://' in txt:
                return f'{parsed.scheme}://***@{host}{port_part}{path_part}'
            return f'***@{host}{port_part}{path_part}'
    except ValueError:
        pass
    masked = _sanitize_err_text(txt)
    if "@" in masked and "://" not in masked:
        _c, rest = masked.rsplit("@", 1)
        masked = f"***@{rest}"
    return masked


def _redact_proxy_dict(proxy_dict):
    if not isinstance(proxy_dict, dict):
        return proxy_dict
    out = {}
    for k, v in proxy_dict.items():
        if k in ("username", "password"):
            continue
        out[k] = _redact_proxy_url(v) if k == "server" and isinstance(v, str) else v
    return out


def open_url_with_proxy(url, *, cfg=None, candidates=None, timeout=20, headers=None):
    """Open URL trying candidate proxies in priority order (without masking HTTP errors)."""
    cand_list = list(candidates) if candidates is not None else resolve_update_proxy_candidates(cfg)
    req_headers = dict(headers or {})
    last_err = None
    attempt_errors = []
    for idx, (proxy_url, label) in enumerate(cand_list):
        try:
            opener = build_opener_for_proxy(proxy_url)
        except Exception as err:
            last_err = err
            attempt_errors.append(f"{label}: {_sanitize_err_text(err)}")
            continue
        req = urllib.request.Request(url, headers=req_headers)
        try:
            resp = opener.open(req, timeout=timeout)
            return resp, label, proxy_url
        except urllib.error.HTTPError as http_err:
            if (proxy_url is not None and http_err.code in (407, 502, 503, 504)) or (
                idx + 1 < len(cand_list) and _is_github_rate_limit_http(url, http_err)
            ):
                attempt_errors.append(f"{label}: HTTP {http_err.code}")
                try:
                    http_err.close()
                except Exception:
                    pass
                last_err = http_err
                continue
            raise
        except (urllib.error.URLError, TimeoutError, OSError, ssl.SSLError, http.client.HTTPException) as err:
            last_err = err
            attempt_errors.append(f"{label}: {_sanitize_err_text(err)}")
            continue
    if last_err is not None:
        if isinstance(last_err, urllib.error.HTTPError):
            raise last_err
        safe_last = _sanitize_err_text(last_err)
        if len(attempt_errors) > 1:
            summary = "；".join(attempt_errors)
            raise OSError(f"{safe_last}（已尝试通道：{summary}）") from last_err
        if safe_last != str(last_err):
            raise OSError(safe_last) from last_err
        raise last_err
    raise OSError("没有可用的网络连接通道")


def _collect_auto_proxy_entries(cfg_dict, *, use_cache=False):
    entries = []
    seen = set()

    def _add_auto(url):
        if not url or url in seen:
            return
        p_dict = _build_proxy_dict(url)
        if not p_dict:
            return
        seen.add(url)
        entries.append({
            "url": url,
            "label": _proxy_label(url),
            "proxy": to_playwright_proxy(p_dict),
            "tcp_ok": True,
        })

    for sys_url in get_system_proxy_urls(use_cache=use_cache):
        _add_auto(sys_url)

    host = str(cfg_dict.get("web_proxy_host") or "127.0.0.1").strip() or "127.0.0.1"
    for local_url in _probe_common_ports(host, use_cache=use_cache):
        _add_auto(local_url)
    return entries


def resolve_telegram_proxy_candidates(cfg=None, *, account=None, fresh=True):
    """Resolve ordered Telegram connectivity probe candidates for explicit proxy, explicit direct, or auto mode."""
    cfg_dict = cfg if isinstance(cfg, dict) else {}
    acc_dict = account if isinstance(account, dict) else {}
    acc_raw = str(acc_dict.get("web_proxy") or "").strip()
    global_raw = str(cfg_dict.get("web_proxy") or "").strip()
    explicit = acc_raw if acc_raw else global_raw
    use_cache = not fresh

    if explicit.lower() in ("direct", "none"):
        return "explicit_direct", [{"url": None, "label": "直连", "proxy": None, "tcp_ok": True}]

    if explicit:
        parsed = _build_proxy_dict(explicit)
        if not parsed:
            safe_exp = _redact_proxy_url(explicit)
            return "explicit_proxy", [{
                "url": safe_exp,
                "label": f"代理 {safe_exp}",
                "proxy": None,
                "tcp_ok": False,
                "invalid": True,
            }]
        norm_urls = _normalize_candidate_urls(explicit, prefer_socks5=True)
        if not norm_urls:
            fallback_url = format_proxy_url(parsed)
            norm_urls = [fallback_url] if fallback_url else []
        entries = []
        seen = set()
        for url in norm_urls:
            if not url or url in seen:
                continue
            seen.add(url)
            p_dict = _build_proxy_dict(url)
            if not p_dict:
                continue
            entries.append({
                "url": url,
                "label": _proxy_label(url),
                "proxy": to_playwright_proxy(p_dict),
                "tcp_ok": _proxy_is_reachable(url, timeout=0.8, use_cache=use_cache),
            })
        return "explicit_proxy", entries

    entries = _collect_auto_proxy_entries(cfg_dict, use_cache=use_cache)
    entries.append({"url": None, "label": "直连", "proxy": None, "tcp_ok": True})
    return "auto", entries


def _probe_http_endpoint_with_context(url, proxy_url=None, *, timeout=8.0, ssl_context=None, verify_telegram_body=False):
    t0 = time.monotonic()
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 telegram-checkin-preflight"},
        method="GET",
    )
    try:
        opener = build_opener_for_proxy(proxy_url, ssl_context=ssl_context) if ssl_context is not None else build_opener_for_proxy(proxy_url)
        with opener.open(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200) or 200
            ms = int(round((time.monotonic() - t0) * 1000))
            if verify_telegram_body:
                if status != 200:
                    return False, ms, f"TLS 免验复核状态异常 HTTP {status}"
                final_url = str(getattr(resp, "geturl", lambda: url)() or url)
                try:
                    req_host = (urllib.parse.urlsplit(url).hostname or "").lower()
                    fin_host = (urllib.parse.urlsplit(final_url).hostname or "").lower()
                except ValueError:
                    req_host = fin_host = ""
                if req_host.endswith("telegram.org") and fin_host and not fin_host.endswith("telegram.org"):
                    return False, ms, f"TLS 免验复核域名漂移（{fin_host}）"
                try:
                    snippet = (resp.read(8192) or b"").decode("utf-8", errors="ignore").lower()
                except Exception:
                    snippet = ""
                if req_host.endswith("telegram.org") and snippet and "telegram" not in snippet:
                    return False, ms, "TLS 免验复核页面不含 Telegram 特征（疑似网络拦截或 DNS 污染）"
            return True, ms, f"HTTP {status}"
    except urllib.error.HTTPError as http_err:
        ms = int(round((time.monotonic() - t0) * 1000))
        code = int(getattr(http_err, "code", 0) or 0)
        try:
            http_err.close()
        except Exception:
            pass
        if not verify_telegram_body and 200 <= code < 400:
            return True, ms, f"HTTP {code}"
        return False, ms, f"HTTP {code}"
    except Exception as err:
        ms = int(round((time.monotonic() - t0) * 1000))
        return False, ms, _sanitize_err_text(err)


def _probe_http_endpoint(url, proxy_url=None, *, timeout=8.0):
    return _probe_http_endpoint_with_context(url, proxy_url, timeout=timeout)


def _probe_http_endpoint_unverified(url, proxy_url=None, *, timeout=8.0):
    return _probe_http_endpoint_with_context(
        url,
        proxy_url,
        timeout=timeout,
        ssl_context=build_ssl_context(verify=False),
        verify_telegram_body=True,
    )


def _is_tls_cert_verify_error(detail):
    low = str(detail or "").lower()
    # 域名或 IP 不匹配高度疑似 DNS 污染/流量劫持，禁止放行免验复核
    if any(
        bad in low
        for bad in (
            "hostname mismatch",
            "ip address mismatch",
            "doesn't match",
            "does not match",
            "certificate is not valid for",
        )
    ):
        return False
    return any(
        sig in low
        for sig in (
            "certificate_verify_failed",
            "self-signed certificate",
            "self signed certificate",
            "unable to get local issuer",
            "certificate has expired",
            "sslcertverificationerror",
        )
    )


def _should_retry_loopback_socks5(proxy_url, err_detail):
    if not proxy_url:
        return False
    if _is_tls_cert_verify_error(err_detail):
        return False
    try:
        parsed = urllib.parse.urlsplit(proxy_url)
    except ValueError:
        return False
    if parsed.scheme.lower() != "http" or not _is_loopback_host(parsed.hostname):
        return False
    low = str(err_detail or "").lower()
    if any(sig in low for sig in ("connection refused", "10061", "端口未监听", "timed out", "超时")):
        return False
    return any(sig in low for sig in (
        "badstatusline", "remotedisconnected", "remote end closed", "httpexception",
        "incompleteread", "ssl", "eof", "connection reset", "10054", "wrong_version_number",
        "http 0", "protocol", "status line",
    ))


def _probe_candidate_with_protocol_retry(url, cand, *, timeout):
    lbl = cand["label"]
    cand_url = cand.get("url")
    if cand_url:
        try:
            scheme = urllib.parse.urlsplit(cand_url).scheme.lower()
        except ValueError:
            scheme = ""
        if scheme == "socks4" and cand.get("tcp_ok", True):
            note = "SOCKS4 端口可达（由浏览器校验）"
            return True, 0, note, cand, [f"{lbl}: {note}"], ""

    ok, ms, detail = _probe_http_endpoint(url, cand_url, timeout=timeout)
    if ok:
        return True, ms, detail, cand, [f"{lbl}: {detail} ({ms} ms)"], ""
    records = [f"{lbl}: {detail}"]

    if _is_tls_cert_verify_error(detail):
        ok_unv, ms_unv, detail_unv = _probe_http_endpoint_unverified(url, cand_url, timeout=timeout)
        if ok_unv:
            tls_warn = f"代理通道可达，本机 Python 证书校验存在差异（{detail}），将由 Chromium 内置根证书库独立校验"
            records.append(f"{lbl}: TLS 证书二段复核通过 ({ms_unv} ms)")
            return True, ms_unv, detail_unv, cand, records, tls_warn
        records.append(f"{lbl}: TLS 二段复核仍未通过 ({detail_unv})")
        return False, ms, detail, cand, records, ""

    if _should_retry_loopback_socks5(cand_url, detail):
        parsed = urllib.parse.urlsplit(cand_url)
        s5_url = urllib.parse.urlunsplit(("socks5", parsed.netloc, parsed.path, parsed.query, ""))
        s5_dict = _build_proxy_dict(s5_url)
        if s5_dict:
            s5_cand = {
                "url": s5_url,
                "label": _proxy_label(s5_url),
                "proxy": to_playwright_proxy(s5_dict),
                "tcp_ok": True,
            }
            ok2, ms2, detail2 = _probe_http_endpoint(url, s5_url, timeout=timeout)
            if ok2:
                records.append(f"{s5_cand['label']}: {detail2} ({ms2} ms)")
                return True, ms2, detail2, s5_cand, records, ""
            records.append(f"{s5_cand['label']}: {detail2}")
            if _is_tls_cert_verify_error(detail2):
                ok2_unv, ms2_unv, detail2_unv = _probe_http_endpoint_unverified(url, s5_url, timeout=timeout)
                if ok2_unv:
                    tls_warn = f"代理通道可达，本机 Python 证书校验存在差异（{detail2}），将由 Chromium 内置根证书库独立校验"
                    records.append(f"{s5_cand['label']}: TLS 证书二段复核通过 ({ms2_unv} ms)")
                    return True, ms2_unv, detail2_unv, s5_cand, records, tls_warn
            # 保留原始 HTTP 代理错误与候选项，避免被 SOCKS5 连接失败覆盖根因
            return False, ms, detail, cand, records, ""
    return False, ms, detail, cand, records, ""


def verify_telegram_connectivity(
    cfg=None,
    *,
    account=None,
    timeout=10.0,
    retries=2,
    url="https://web.telegram.org/k/",
):
    """Verify at least one configured/active proxy (or direct path) actually reaches Telegram Web."""
    cfg_dict = cfg if isinstance(cfg, dict) else {}
    mode, candidates = resolve_telegram_proxy_candidates(cfg_dict, account=account, fresh=True)
    if mode == "explicit_proxy":
        if not candidates or candidates[0].get("invalid"):
            bad_lbl = candidates[0]["label"] if candidates else "未配置"
            return {
                "ok": False,
                "mode": mode,
                "fallback_from_direct": False,
                "proxy": None,
                "proxy_url": "",
                "via": bad_lbl,
                "latency_ms": None,
                "tls_warning": "",
                "error": f"网络代理预检未通过：{bad_lbl} 格式无效，请检查 web_proxy 配置（本次未打开浏览器，未发送）",
                "attempts": [],
            }
        if not any(c.get("tcp_ok") for c in candidates):
            lbl = candidates[0]["label"]
            dead_url = candidates[0]["url"] or ""
            active_sys = [u for u in get_system_proxy_urls(use_cache=False) if u != dead_url]
            detected_proxy = _redact_proxy_url(active_sys[0]) if active_sys else ""
            hint = f"；另检测到本机当前活跃系统代理 {detected_proxy}，如已更换端口请修改配置或留空启用自动探测" if detected_proxy else ""
            return {
                "ok": False,
                "mode": mode,
                "fallback_from_direct": False,
                "detected_proxy": detected_proxy,
                "proxy": None,
                "proxy_url": _redact_proxy_url(dead_url),
                "via": lbl,
                "latency_ms": None,
                "tls_warning": "",
                "error": f"网络代理预检未通过：配置的 {lbl} 端口未监听，请先开启 VPN/代理客户端后再试{hint}（本次未打开浏览器，未发送）",
                "attempts": [f"{lbl}: 端口未监听"],
            }

    attempts = []
    last_err = ""
    retry_delays = (0.8, 2.0)
    total_tries = max(1, int(retries) + 1)
    for attempt in range(total_tries):
        if attempt > 0:
            time.sleep(retry_delays[min(attempt - 1, len(retry_delays) - 1)])
        failed_socks5_netlocs = set()
        for cand in candidates:
            lbl = cand["label"]
            if not cand.get("tcp_ok", True):
                attempts.append(f"{lbl}: 端口未监听")
                last_err = "端口未监听"
                continue
            cand_url = cand.get("url") or ""
            try:
                p_cand = urllib.parse.urlsplit(cand_url) if cand_url else None
            except ValueError:
                p_cand = None
            if p_cand and p_cand.scheme.lower() == "socks4" and p_cand.netloc in failed_socks5_netlocs:
                attempts.append(f"{lbl}: 同端口 SOCKS5 实测失败，跳过 SOCKS4 降级")
                continue
            ok, ms, detail, used_cand, recs, tls_warn = _probe_candidate_with_protocol_retry(url, cand, timeout=timeout)
            attempts.extend(recs)
            if ok:
                return {
                    "ok": True,
                    "mode": mode,
                    "fallback_from_direct": False,
                    "proxy": used_cand["proxy"],
                    "proxy_url": used_cand["url"] or "",
                    "via": used_cand["label"],
                    "latency_ms": ms,
                    "tls_warning": tls_warn,
                    "error": "",
                    "attempts": attempts,
                }
            if p_cand and p_cand.scheme.lower() == "socks5":
                failed_socks5_netlocs.add(p_cand.netloc)
            last_err = detail

    # 兼容旧版 --adapt-cloud 遗留的 web_proxy: direct：裸直连失败时检测当前是否已有活跃本地/系统 VPN 代理可通行
    if mode == "explicit_direct":
        fallback_entries = _collect_auto_proxy_entries(cfg_dict, use_cache=False)
        for fb_cand in fallback_entries:
            ok, ms, detail, used_cand, recs, tls_warn = _probe_candidate_with_protocol_retry(url, fb_cand, timeout=timeout)
            attempts.extend(recs)
            if ok:
                return {
                    "ok": True,
                    "mode": "explicit_direct_fallback",
                    "fallback_from_direct": True,
                    "proxy": used_cand["proxy"],
                    "proxy_url": used_cand["url"] or "",
                    "via": f"本地代理自动兜底 {used_cand['label']}（配置原为 direct 但直连不通）",
                    "latency_ms": ms,
                    "tls_warning": tls_warn,
                    "error": "",
                    "attempts": attempts,
                }

    if mode == "explicit_proxy":
        err_msg = (
            f"网络代理预检未通过：经配置的 {candidates[0]['label']} 无法连通 Telegram Web（{last_err}），"
            "请检查 VPN 节点连接或切换可用节点后再试（本次未打开浏览器，未发送）"
        )
    elif mode == "explicit_direct":
        err_msg = (
            f"网络预检未通过：当前配置为直连（direct），且直连及本机可用代理均无法访问 web.telegram.org（{last_err}）；"
            "如需使用 VPN 代理，请先确认代理客户端已连通节点并在设置中清空 web_proxy（自动探测）（本次未打开浏览器，未发送）"
        )
    else:
        has_proxy = any(c["url"] is not None for c in candidates)
        if not has_proxy:
            err_msg = (
                f"网络代理预检未通过：未检测到运行中的系统或本地代理端口，且直连 web.telegram.org 失败（{last_err}）；"
                "请先开启 VPN 代理或配置代理地址后再试（本次未打开浏览器，未发送）"
            )
        else:
            summary = "；".join(dict.fromkeys(attempts[-4:]))
            err_msg = (
                f"网络代理预检未通过：已尝试通道均无法连通 Telegram Web（{summary}），"
                "请检查 VPN 代理节点连接后再试（本次未打开浏览器，未发送）"
            )
    return {
        "ok": False,
        "mode": mode,
        "fallback_from_direct": False,
        "proxy": None,
        "proxy_url": "",
        "via": "",
        "latency_ms": None,
        "tls_warning": "",
        "error": err_msg,
        "attempts": attempts,
    }


def check_network_readiness(cfg=None, *, account=None, include_github=True, timeout=10.0):
    """Run read-only connectivity check against Telegram Web and optionally GitHub."""
    tg = verify_telegram_connectivity(cfg, account=account, timeout=timeout, retries=1)
    gh = None
    if include_github:
        gh_attempts = []
        gh_last_err = ""
        gh_ok = False
        gh_via = ""
        gh_ms = None
        for p_url, p_lbl in resolve_update_proxy_candidates(cfg):
            ok, ms, detail = _probe_http_endpoint("https://github.com/", p_url, timeout=timeout)
            if ok:
                gh_ok = True
                gh_via = p_lbl
                gh_ms = ms
                gh_attempts.append(f"{p_lbl}: {detail} ({ms} ms)")
                break
            gh_last_err = detail
            gh_attempts.append(f"{p_lbl}: {detail}")
        gh = {
            "ok": gh_ok,
            "via": gh_via,
            "latency_ms": gh_ms,
            "error": "" if gh_ok else f"无法访问 GitHub（{gh_last_err or '网络不通'}）",
            "attempts": gh_attempts,
        }
    tg_public = dict(tg)
    if tg_public.get("proxy") is not None:
        tg_public["proxy"] = _redact_proxy_dict(tg_public.get("proxy"))
    if tg_public.get("proxy_url"):
        tg_public["proxy_url"] = _redact_proxy_url(tg_public.get("proxy_url"))
    if tg_public.get("detected_proxy"):
        tg_public["detected_proxy"] = _redact_proxy_url(tg_public.get("detected_proxy"))
    return {
        "ok": bool(tg_public.get("ok")),
        "mode": tg_public.get("mode") or "",
        "fallback_from_direct": bool(tg_public.get("fallback_from_direct")),
        "detected_proxy": tg_public.get("detected_proxy") or "",
        "tls_warning": str(tg_public.get("tls_warning") or ""),
        "error": str(tg_public.get("error") or ""),
        "telegram": tg_public,
        "github": gh,
    }
