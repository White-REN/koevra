# -*- coding: utf-8 -*-
"""Gemini 连接使用的代理选择。

背景：开游戏加速器时，加速器会接管默认路由（虚拟网卡 / RNDIS），Gemini 的
直连流量会被带进加速器导致握手超时、频繁重连；而系统代理开关又常常是关的。
这里给所有 Gemini 连接（Live WebSocket 与整句层 HTTP）统一指定出口：

1. 配置 ``proxy`` 非空：手动指定（如 ``http://127.0.0.1:7890``），``direct`` 强制直连；
2. 环境变量 HTTPS_PROXY / ALL_PROXY / HTTP_PROXY；
3. Windows 系统代理（Internet Settings 的 ProxyEnable / ProxyServer）；
4. 探测本机常见代理端口（Clash Verge 7890/7897、v2rayN 10809/10808/1080 等）；
5. 都不行才直连。

候选代理都会用 HTTP CONNECT 到 generativelanguage.googleapis.com:443 验证，
确认能连通 Google 才会采用；解析结果短时缓存，连接失败时调用 ``invalidate()``
重新探测。``resolve_proxy()`` 返回代理 URL 或 None（直连）。
"""
import base64
import logging
import os
import socket
import threading
import time
from urllib.parse import urlparse

log = logging.getLogger("valo")

GOOGLE_HOST = "generativelanguage.googleapis.com"
GOOGLE_PORT = 443
PROBE_PORTS = (7890, 7897, 10809, 10808, 1080, 2080, 7891, 8889)
CACHE_TTL = 8.0

_lock = threading.Lock()
_cache = {}          # configured -> (proxy_or_none, timestamp)
_bad_until = {}      # 探测失败/超时的代理地址 -> 冷却截止时间（避免重连时反复等死端口）


def normalize_proxy(value):
    """把用户/配置里的代理写法收敛成 http://host:port；无法识别返回 None。"""
    v = str(value or "").strip()
    if not v:
        return None
    if v.lower() in ("direct", "none", "off", "直连", "不走代理"):
        return "direct"
    if "://" not in v:
        v = "http://" + v
    try:
        u = urlparse(v)
    except Exception:
        return None
    if u.scheme.lower() not in ("http", "https") or not u.hostname or not u.port:
        return None
    return v


def _env_proxies():
    out = []
    for name in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy",
                 "HTTP_PROXY", "http_proxy"):
        p = normalize_proxy(os.environ.get(name))
        if p and p != "direct" and p not in out:
            out.append(p)
    return out


def _system_proxy():
    """读 Windows Internet Settings；ProxyServer 可能是单个或 http=...;https=... 形式。"""
    if os.name != "nt":
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as k:
            try:
                enabled = int(winreg.QueryValueEx(k, "ProxyEnable")[0])
            except OSError:
                enabled = 0
            try:
                server = str(winreg.QueryValueEx(k, "ProxyServer")[0] or "")
            except OSError:
                server = ""
        if not enabled or not server.strip():
            return None
        s = server.strip()
        if "=" in s:
            parts = {}
            for item in s.split(";"):
                if "=" in item:
                    key, _, val = item.partition("=")
                    parts[key.strip().lower()] = val.strip()
            s = parts.get("https") or parts.get("http") or ""
        p = normalize_proxy(s)
        return p if p and p != "direct" else None
    except Exception:
        return None


def _local_candidates():
    return [f"http://127.0.0.1:{port}" for port in PROBE_PORTS]


def check_proxy(proxy, host=GOOGLE_HOST, port=GOOGLE_PORT, timeout=0.8):
    """用 HTTP CONNECT 验证代理是否真的能连到 Google（Clash 等本地代理可用）。"""
    try:
        u = urlparse(proxy)
        if u.hostname is None:
            return False
        s = socket.create_connection((u.hostname, u.port or 80), timeout=min(0.45, timeout))
        try:
            s.settimeout(timeout)
            lines = [f"CONNECT {host}:{port} HTTP/1.1", f"Host: {host}:{port}"]
            if u.username:
                cred = f"{u.username}:{u.password or ''}".encode("utf-8")
                lines.append("Proxy-Authorization: Basic " + base64.b64encode(cred).decode("ascii"))
            s.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
            data = b""
            while b"\r\n" not in data and len(data) < 512:
                chunk = s.recv(256)
                if not chunk:
                    break
                data += chunk
            first = data.split(b"\r\n", 1)[0]
            parts = first.split()
            return len(parts) >= 2 and parts[1] == b"200"
        finally:
            try:
                s.close()
            except Exception:
                pass
    except Exception:
        return False


def _discover(configured):
    """按优先级返回可用的代理 URL 列表（已去掉连不通的），可能为空。"""
    raw = str(configured or "").strip()
    if raw.lower() in ("direct", "none", "off", "直连", "不走代理"):
        return []
    manual = normalize_proxy(raw)
    if manual and manual != "direct":
        # 手动指定就始终走它（代理临时重启时直接报错快重试，不会误切到被加速器接管的直连）
        return [manual]
    cands = []
    for p in _env_proxies():
        if p not in cands:
            cands.append(p)
    sysp = _system_proxy()
    if sysp and sysp not in cands:
        cands.append(sysp)
    for p in _local_candidates():
        if p not in cands:
            cands.append(p)
    good = []
    now = time.time()
    with _lock:
        cands = [p for p in cands if _bad_until.get(p, 0.0) <= now]
    for p in cands:
        if check_proxy(p):
            good.append(p)
            break        # 按优先级取第一个能连通 Google 的代理即可
        with _lock:
            _bad_until[p] = time.time() + 10.0
    return good


def resolve_proxy(configured=""):
    """返回本次连接应使用的代理 URL；None = 直连。"""
    key = (configured or "").strip()
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[1] < CACHE_TTL:
            return hit[0]
    good = _discover(key)
    proxy = good[0] if good else None
    with _lock:
        _cache[key] = (proxy, time.time())
    return proxy


def invalidate(key=None):
    """连接失败时调用：清掉缓存，下次重新探测代理（Clash 重启/换端口也能跟上）。"""
    with _lock:
        if key is None:
            _cache.clear()
        else:
            _cache.pop((key or "").strip(), None)


def label(proxy):
    return proxy or "direct"
