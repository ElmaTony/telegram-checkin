"""Unified proxy resolution, system proxy probing, and HTTP/SOCKS5 urllib transport."""
import base64
from concurrent.futures import ThreadPoolExecutor
import http.client
import ipaddress
import os
import socket
import ssl
import struct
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
]

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]", "0.0.0.0"}
_PROBE_CACHE_LOCK = threading.Lock()
_PROBE_CACHE = {}  # (host, port) -> (ts, ok)
_PROBE_TTL_SECONDS = 5.0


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


def _probe_common_ports(host="127.0.0.1", *, timeout=0.25):
    clean_host = str(host or "127.0.0.1").strip() or "127.0.0.1"
    unique_ports = []
    seen_ports = set()
    for _scheme, port in COMMON_PROXY_PORTS:
        if port not in seen_ports:
            seen_ports.add(port)
            unique_ports.append(port)

    results = {}
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(unique_ports)))) as pool:
        futs = {port: pool.submit(_tcp_listening, clean_host, port, timeout) for port in unique_ports}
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
    value = str(raw or "").strip()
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
    server = urllib.parse.urlunsplit((scheme, netloc, parsed.path or "", parsed.query or "", ""))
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


def _proxy_is_reachable(proxy_url, *, timeout=0.25):
    parsed = urllib.parse.urlsplit(proxy_url)
    host = parsed.hostname
    if not host:
        return False
    port = parsed.port
    if port is None:
        scheme = (parsed.scheme or "http").lower()
        port = 1080 if scheme.startswith("socks") else (443 if scheme == "https" else 80)
    if _is_loopback_host(host):
        return _tcp_listening(host, port, timeout=timeout)
    return True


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
    # Local proxies misconfigured as https:// usually speak plain HTTP CONNECT on loopback.
    if scheme == "https" and _is_loopback_host(parsed.hostname):
        out.append(urllib.parse.urlunsplit(("http", parsed.netloc, parsed.path, parsed.query, "")))
    out.append(url)
    return out


def get_system_proxy_urls():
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
            raw_candidates.append((v, False))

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

    ordered = []
    seen = set()
    for raw_val, pref_s5 in raw_candidates:
        for cand in _normalize_candidate_urls(raw_val, prefer_socks5=pref_s5):
            if cand not in seen and _proxy_is_reachable(cand):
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
    if not explicit_upd and explicit_web.lower() in ("direct", "none"):
        return [(None, "直连")]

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


def _make_socks5_opener(proxy_url):
    class _SocksHTTPConnection(http.client.HTTPConnection):
        def connect(self):
            self.sock = _socks5_connect(proxy_url, self.host, self.port, self.timeout)

    class _SocksHTTPSConnection(http.client.HTTPSConnection):
        def connect(self):
            raw_sock = _socks5_connect(proxy_url, self.host, self.port, self.timeout)
            ctx = getattr(self, "_context", None) or ssl.create_default_context()
            try:
                self.sock = ctx.wrap_socket(raw_sock, server_hostname=self.host.strip("[]"))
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
        _SocksHTTPSHandler(),
        urllib.request.HTTPRedirectHandler(),
    )


class _ExplicitProxyHandler(urllib.request.ProxyHandler):
    """Apply an explicit candidate proxy without silently bypassing via env no_proxy."""

    def proxy_open(self, req, proxy, type):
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
            req.add_header("Proxy-authorization", "Basic " + creds)
        req.set_proxy(hostport, proxy_type)
        if orig_type == proxy_type or orig_type == "https":
            return None
        return self.parent.open(req, timeout=req.timeout)


def build_opener_for_proxy(proxy_url):
    """Build a urllib opener for the given proxy URL (HTTP/HTTPS/SOCKS5/SOCKS5h), or direct opener when None."""
    if not proxy_url:
        return urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPRedirectHandler())
    parsed = urllib.parse.urlsplit(proxy_url)
    scheme = parsed.scheme.lower()
    if scheme in ("socks5", "socks5h", "socks"):
        return _make_socks5_opener(proxy_url)
    if scheme in ("http", "https"):
        return urllib.request.build_opener(
            _ExplicitProxyHandler({"http": proxy_url, "https": proxy_url}),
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
    return txt.replace("@", "[at]") if "://" in txt and "@" in txt else txt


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
        if len(attempt_errors) > 1 and not isinstance(last_err, urllib.error.HTTPError):
            summary = "；".join(attempt_errors)
            raise OSError(f"{last_err}（已尝试通道：{summary}）") from last_err
        raise last_err
    raise OSError("没有可用的网络连接通道")
