"""
ARIA — Zero-Exposure Mobile Companion Security, ISO QR Pairing & Persistent Sessions
Enforces:
  - Strict direct-loopback detection (rejecting unauthenticated Tailscale/proxy-forwarded traffic)
  - ISO/IEC 18004 standards-compliant QR code encoding (segno, pure #000000 on #FFFFFF, >=4 module quiet zone)
  - Smart reachable URL selection (Tailscale Serve HTTPS primary -> active LAN IPv4 fallback, never 127.0.0.1)
  - Expiring single-use pairing codes -> persistent HMAC-signed + DPAPI-backed SQLite device sessions
  - Zero IP binding on paired sessions (survives Wi-Fi/5G switches & server restarts until explicit logout/revoke)
  - Per-IP sliding-window brute-force rate limiting + audit logging + on-demand RAM-only screen peek
"""
from __future__ import annotations

import hashlib
import hmac
import io
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
from collections import OrderedDict
from typing import Any, Optional
from urllib.parse import urlparse

import segno

from memory.logger import logger
from safety.secrets import register_runtime_secret, unregister_runtime_secret

SESSION_COOKIE_NAME = "aria_companion_token"
SESSION_MAX_AGE_SECONDS = 365 * 86400  # 1 year rolling persistence until explicit logout/revoke

_PROXY_HEADER_NAMES = (
    "X-Forwarded-For",
    "X-Forwarded-Host",
    "X-Forwarded-Proto",
    "X-Original-Host",
    "X-Real-Ip",
    "True-Client-Ip",
    "Via",
    "X-Cluster-Client-Ip",
    "Forwarded",
    "Tailscale-User-Login",
    "Tailscale-User-Name",
    "Cf-Connecting-Ip",
)

_TAILSCALE_CGNAT = ipaddress.ip_network("100.64.0.0/10")


def _hash_token(token: str) -> str:
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()


def _normalize_ip(addr: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    clean = str(addr or "").strip().strip("[]")
    if not clean:
        return None
    try:
        ip = ipaddress.ip_address(clean)
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            return ip.ipv4_mapped
        return ip
    except ValueError:
        return None


def _is_loopback_addr(addr: str) -> bool:
    clean = str(addr or "").strip().strip("[]")
    if not clean:
        return False
    if clean.lower() == "localhost":
        return True
    ip = _normalize_ip(clean)
    return bool(ip is not None and ip.is_loopback)


def _is_tailscale_cgnat_addr(addr: str) -> bool:
    ip = _normalize_ip(addr)
    return bool(isinstance(ip, ipaddress.IPv4Address) and ip in _TAILSCALE_CGNAT)


def _has_proxy_header(hdrs: Any) -> bool:
    if hdrs is None:
        return False
    proxy_low = {h.lower() for h in _PROXY_HEADER_NAMES}
    if hasattr(hdrs, "items"):
        for k, v in hdrs.items():
            if str(k).lower() in proxy_low and str(v or "").strip():
                return True
        return False
    for h in _PROXY_HEADER_NAMES:
        if hdrs.get(h):
            return True
    return False


def is_direct_loopback_request(req: Any) -> bool:
    """
    True ONLY when caller connected directly via local 127.0.0.1 / ::1 with ZERO reverse-proxy
    or Tailscale Serve headers. Proxied HTTPS traffic arrives on 127.0.0.1 with forwarded headers
    and MUST authenticate with a paired device session.
    """
    raw_ip = str(getattr(req, "remote_addr", "") or "").strip()
    if raw_ip.lower() != "localhost":
        ip = _normalize_ip(raw_ip)
        if ip is None or str(ip) not in ("127.0.0.1", "::1"):
            return False
    hdrs = getattr(req, "headers", None)
    if _has_proxy_header(hdrs):
        return False
    return True


def is_https_request(req: Any) -> bool:
    """Detect direct TLS or reverse-proxied Tailscale Serve HTTPS cleanly (trust proxy headers ONLY from loopback or Tailscale CGNAT)."""
    if bool(getattr(req, "is_secure", False)):
        return True
    client_ip = str(getattr(req, "remote_addr", "") or "").strip()
    if not (_is_loopback_addr(client_ip) or _is_tailscale_cgnat_addr(client_ip)):
        return False
    hdrs = getattr(req, "headers", None) or {}
    if str(hdrs.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower() == "https":
        return True
    if hdrs.get("Tailscale-User-Login"):
        return True
    return False


def get_effective_client_ip(req: Any) -> str:
    """Extract client IP for failed-attempt rate limiting (trust rightmost non-loopback XFF hop ONLY from loopback proxy)."""
    client_ip = str(getattr(req, "remote_addr", "") or "").strip()
    if _is_loopback_addr(client_ip):
        hdrs = getattr(req, "headers", None) or {}
        xff_raw = str(hdrs.get("X-Forwarded-For") or "").strip()
        if xff_raw:
            hops = [h.strip() for h in xff_raw.split(",") if h.strip()]
            for hop in reversed(hops):
                ip = _normalize_ip(hop)
                if ip is not None and not ip.is_loopback:
                    return str(ip)
            if hops:
                return hops[-1]
        ts_user = str(hdrs.get("Tailscale-User-Login") or "").strip()
        if ts_user:
            return f"ts:{ts_user}"
    return client_ip or "unknown"


def _parse_host_header(raw_host: str) -> tuple[str, int | None] | None:
    s = str(raw_host or "").strip()
    if not s or any(ch in s for ch in ("/", "\\", "@", " ", "\r", "\n", "\t")):
        return None
    try:
        parsed = urlparse(f"http://{s}")
        if not parsed.hostname or parsed.path or parsed.query or parsed.fragment:
            return None
        port = parsed.port
        if port is not None and not (1 <= int(port) <= 65535):
            return None
        return parsed.hostname.lower(), port
    except ValueError:
        return None


def is_valid_loopback_host(req: Any) -> bool:
    """DNS-rebinding guard: validate Host header resolves strictly to loopback (127.0.0.1, localhost, [::1])."""
    hdrs = getattr(req, "headers", None) or {}
    raw_host = str(hdrs.get("Host") or getattr(req, "host", "") or "").strip()
    parsed = _parse_host_header(raw_host)
    if parsed is None:
        return False
    hostname, _ = parsed
    if hostname == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def is_same_origin_request(req: Any) -> bool:
    """CSRF guard checking Origin/Referer matches request Host (returns True when neither header is sent)."""
    hdrs = getattr(req, "headers", None) or {}
    raw_origin = str(hdrs.get("Origin") or "").strip()
    raw_ref = str(hdrs.get("Referer") or "").strip()
    source = raw_origin or raw_ref
    if not source:
        return True
    if source.lower() == "null":
        return False
    try:
        sp = urlparse(source)
        if sp.scheme.lower() not in ("http", "https") or not sp.hostname:
            return False
        s_host = sp.hostname.lower()
        s_port = sp.port or (443 if sp.scheme.lower() == "https" else 80)
    except ValueError:
        return False
    req_host_raw = str(hdrs.get("Host") or getattr(req, "host", "") or "").strip()
    hp = _parse_host_header(req_host_raw)
    if hp is None:
        return False
    r_host, r_port = hp
    eff_r_port = r_port or (443 if is_https_request(req) else 80)
    if s_host == r_host and s_port == eff_r_port:
        return True
    return False


def _is_loopback_url(url: str) -> bool:
    raw = str(url or "").strip()
    if not raw:
        return False
    try:
        parsed = urlparse(raw if "://" in raw else f"http://{raw}")
        host = (parsed.hostname or "").strip().lower()
    except ValueError:
        return False
    if not host:
        return False
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_loopback or ip.is_unspecified
    except ValueError:
        return False


def detect_lan_ipv4() -> str:
    """Detect the active non-loopback LAN IPv4 address without transmitting packets."""
    candidates: list[str] = []
    for probe in (("10.255.255.255", 1), ("8.8.8.8", 80)):
        sock: Optional[socket.socket] = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.settimeout(0.3)
            sock.connect(probe)
            ip = str(sock.getsockname()[0] or "").strip()
            if ip and not ip.startswith(("127.", "169.254.", "0.")):
                candidates.append(ip)
        except OSError:
            pass
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
    if candidates:
        return candidates[0]

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = str(info[4][0] or "").strip()
            if ip and not ip.startswith(("127.", "169.254.", "0.")):
                candidates.append(ip)
    except OSError:
        pass

    # Prefer common home Wi-Fi RFC1918 subnets over link-local/virtual interfaces
    for prefix in ("192.168.", "10.", "172."):
        for ip in candidates:
            if ip.startswith(prefix):
                return ip
    return candidates[0] if candidates else ""


def generate_pairing_qr_svg(url: str) -> str:
    """
    Generate an ISO/IEC 18004 standard QR code SVG using segno:
      - Standard QR only (micro=False), error correction Q
      - Solid pure white background (#FFFFFF) with >=4-module quiet zone on all 4 sides
      - Pure black modules (#000000), crispEdges rendering, responsive viewBox
    """
    qr = segno.make(str(url or ""), error="q", micro=False)
    svg = qr.svg_inline(
        scale=8,
        border=4,
        dark="#000000",
        light="#FFFFFF",
        omitsize=True,
        svgclass="aria-pairing-qr",
        title="ARIA Mobile Pairing QR",
    )
    svg = re.sub(r'fill="#fff(?:fff)?"', 'fill="#FFFFFF"', svg, flags=re.IGNORECASE)
    svg = re.sub(r'stroke="#000(?:000)?"', 'stroke="#000000"', svg, flags=re.IGNORECASE)
    svg = svg.replace(
        "<svg ",
        '<svg width="240" height="240" shape-rendering="crispEdges" role="img" aria-label="ARIA Mobile Pairing QR" ',
        1,
    )
    return svg


def generate_pairing_qr_png(url: str) -> bytes:
    """Generate ISO/IEC 18004 standard QR PNG bytes (#000000 on #FFFFFF, 4-module quiet zone)."""
    qr = segno.make(str(url or ""), error="q", micro=False)
    buf = io.BytesIO()
    qr.save(buf, kind="png", scale=8, border=4, dark="#000000", light="#FFFFFF")
    return buf.getvalue()


def _qr_placeholder_svg(text: str) -> str:
    """Backward-compatible wrapper returning real ISO/IEC 18004 QR SVG."""
    return generate_pairing_qr_svg(text)


def detect_tailscale_companion_info(port: int = 5050) -> dict[str, Any]:
    """Detect Tailscale status AND whether `tailscale serve` is actively proxying `port`."""
    exe = shutil.which("tailscale") or ""
    info: dict[str, Any] = {
        "installed": bool(exe),
        "online": False,
        "serve_active": False,
        "dns_name": "",
        "https_url": "",
        "serve_command": f"tailscale serve --bg {port}",
        "note": "Tailscale Serve proxies private HTTPS over your tailnet while keeping Flask strictly bound to 127.0.0.1.",
    }
    if not exe:
        return info
    try:
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        r = subprocess.run(
            [exe, "status", "--json"],
            capture_output=True,
            text=True,
            timeout=1.5,
            creationflags=flags,
        )
        if r.returncode == 0 and r.stdout.strip():
            st = json.loads(r.stdout)
            info["online"] = str(st.get("BackendState") or "").lower() == "running"
            self_node = st.get("Self") or {}
            dns_name = str(self_node.get("DNSName") or "").rstrip(".")
            info["dns_name"] = dns_name
            if dns_name and info["online"]:
                info["https_url"] = f"https://{dns_name}"
        if info["online"]:
            rs = subprocess.run(
                [exe, "serve", "status", "--json"],
                capture_output=True,
                text=True,
                timeout=1.2,
                creationflags=flags,
            )
            txt = rs.stdout.strip() if rs.returncode == 0 else ""
            if not txt:
                rs2 = subprocess.run(
                    [exe, "serve", "status"],
                    capture_output=True,
                    text=True,
                    timeout=1.2,
                    creationflags=flags,
                )
                txt = rs2.stdout.strip() if rs2.returncode == 0 else ""
            if txt and re.search(rf"(?:^|[\s:/\"']){int(port)}(?:$|[\s/\"',}}\]])", txt):
                info["serve_active"] = True
    except Exception:
        pass
    return info


def resolve_companion_endpoints(
    port: int = 5050,
    preferred_mode: str = "",
    same_network: bool = True,
) -> dict[str, Any]:
    """
    Resolve reachable pairing base URLs:
      1. Active Tailscale Serve HTTPS URL (`https://<node>.ts.net` when Serve is active) — works anywhere
      2. Active Phone Hotspot / Home Wi-Fi IPv4 (`http://<lan_ip>:<port>`) when same_network is enabled
    Never silently encode 127.0.0.1 when Tailscale Serve or Hotspot/Wi-Fi LAN is available.
    """
    ts = detect_tailscale_companion_info(port)
    lan_ip = detect_lan_ipv4()
    lan_url = f"http://{lan_ip}:{port}" if lan_ip else ""
    ts_url = str(ts.get("https_url") or "").strip().rstrip("/")
    serve_active = bool(ts.get("online") and ts.get("serve_active") and ts_url)
    mode = str(preferred_mode or "").strip().lower()

    if serve_active and mode != "lan":
        preferred_url = ts_url
        active_transport = "tailscale"
        network_note = (
            f"Tailscale Serve is active ({ts_url}) — one permanent link works across "
            "Phone Hotspot, Home Wi-Fi, and away-from-laptop 4G/5G."
        )
    elif same_network and lan_url:
        preferred_url = lan_url
        active_transport = "lan"
        network_note = (
            f"Phone Hotspot or Home Wi-Fi ({lan_url}) — unencrypted HTTP on local LAN; prefer Tailscale Serve HTTPS for sensitive sessions. "
            f"Both phone and laptop must be on the same network; if your hotspot IP changes later, scan once again — or run `{ts['serve_command']}` for one permanent anywhere URL."
        )
    elif ts.get("online") and not serve_active:
        preferred_url = ""
        active_transport = "tailscale_pending"
        network_note = (
            f"Tailscale is online, but `{ts['serve_command']}` is not active yet. "
            "Run that command for anywhere access, or turn on Same-Network Access for Phone Hotspot / Home Wi-Fi."
        )
    elif not same_network:
        preferred_url = ""
        active_transport = "disabled_local"
        network_note = (
            "Same-Network Access is off and Tailscale Serve is not active. "
            f"Enable Same-Network Access for Phone Hotspot / Home Wi-Fi, or run `{ts['serve_command']}`."
        )
    else:
        preferred_url = ""
        active_transport = "offline"
        network_note = "No active Phone Hotspot, Wi-Fi LAN IP, or Tailscale Serve detected. Connect laptop to Hotspot/Wi-Fi or Tailscale."

    return {
        "tailscale": ts,
        "lan_ip": lan_ip,
        "lan_url": lan_url,
        "tailscale_url": ts_url,
        "preferred_base_url": preferred_url,
        "active_transport": active_transport,
        "is_plaintext_lan": bool(preferred_url.lower().startswith("http://")),
        "network_note": network_note,
    }


def _parse_windows_profile_firewall(profile_output: str) -> tuple[str, bool, bool]:
    """Parse `netsh advfirewall show currentprofile` -> (profile_name, fw_on, block_inbound)."""
    text = str(profile_output or "")
    prof = "Unknown"
    m = re.search(r"^\s*(Public|Private|Domain)\s+Profile", text, re.IGNORECASE | re.MULTILINE)
    if m:
        prof = m.group(1).capitalize()
    fw_on = bool(re.search(r"State\s+ON", text, re.IGNORECASE))
    block_in = bool(re.search(r"BlockInbound", text, re.IGNORECASE))
    return prof, fw_on, block_in


def _localport_matches(localport_spec: str, target_port: int) -> bool:
    spec = str(localport_spec or "").strip().lower()
    if not spec:
        return False
    for token in (t.strip() for t in spec.split(",") if t.strip()):
        if token == "any":
            return True
        if "-" in token:
            parts = token.split("-", 1)
            try:
                lo, hi = int(parts[0].strip()), int(parts[1].strip())
                if lo <= target_port <= hi:
                    return True
            except ValueError:
                continue
        else:
            try:
                if int(token) == target_port:
                    return True
            except ValueError:
                continue
    return False


def _rules_allow_port_or_python(rules_output: str, port: int, profile: str, exe_path: str = "") -> bool:
    """Inspect `netsh advfirewall firewall show rule name=all dir=in` output for Block overrides and exact Allow rules."""
    target_port = int(port)
    prof_low = profile.lower()
    exe_low = str(exe_path or "").lower()
    matched_allow = False
    for block in re.split(r"(?:\r?\n){2,}", str(rules_output or "")):
        if "Rule Name:" not in block:
            continue
        low = block.lower()
        if not re.search(r"enabled:\s*yes", low):
            continue
        if not re.search(r"direction:\s*in", low):
            continue
        pm = re.search(r"profiles:\s*([^\r\n]+)", low)
        if pm and prof_low != "unknown":
            pvals = pm.group(1)
            if "any" not in pvals and prof_low not in pvals:
                continue
        proto_m = re.search(r"protocol:\s*([^\r\n]+)", low)
        if proto_m and not any(x in proto_m.group(1) for x in ("tcp", "any")):
            continue
        port_m = re.search(r"localport:\s*([^\r\n]+)", low)
        prog_m = re.search(r"program:\s*([^\r\n]+)", low)
        matches_port = bool(port_m and _localport_matches(port_m.group(1), target_port))
        matches_prog = bool(exe_low and prog_m and exe_low == prog_m.group(1).strip())
        if not (matches_port or matches_prog):
            continue
        if re.search(r"action:\s*block", low):
            return False
        if re.search(r"action:\s*allow", low):
            matched_allow = True
    return matched_allow


_FW_LOCK = threading.Lock()
_FW_CACHE: dict[str, Any] = {"ts": 0.0, "port": 0, "data": None}


def check_companion_firewall_and_binding(
    *,
    port: int = 5050,
    listener_host: str = "127.0.0.1",
    expected_host: str = "127.0.0.1",
    same_network: bool = True,
    remote_enabled: bool = False,
    tailscale_serve_active: bool = False,
    force_refresh: bool = False,
    netsh_runner: Any = None,
) -> dict[str, Any]:
    """
    Verify listener host & Windows Firewall inbound allowance on `port`.
    Phone hotspots default Windows to the 'Public' network profile, which drops inbound port 5050
    unless an Allow rule exists or the hotspot Wi-Fi profile is switched to Private.
    """
    import sys

    fix_cmd = (
        f'netsh advfirewall firewall add rule name="ARIA Mobile Companion {int(port)}" '
        f'dir=in action=allow protocol=TCP localport={int(port)} profile=private,public remoteip=localsubnet'
    )
    listener_matches = str(listener_host) == str(expected_host)

    if not remote_enabled:
        return {
            "status": "disabled",
            "listener_host": listener_host,
            "expected_host": expected_host,
            "listener_matches": listener_matches,
            "network_profile": "Unknown",
            "firewall_active": False,
            "port_allowed": True,
            "summary": "Remote Companion mode is off (Flask bound safely to 127.0.0.1).",
            "fix_command": fix_cmd,
        }

    if tailscale_serve_active and not same_network:
        status = "ok" if listener_matches else "listener_mismatch"
        return {
            "status": status,
            "listener_host": listener_host,
            "expected_host": expected_host,
            "listener_matches": listener_matches,
            "network_profile": "Tailscale",
            "firewall_active": False,
            "port_allowed": True,
            "summary": (
                f"Tailscale-only mode active: Flask is bound strictly to 127.0.0.1:{int(port)}."
                if listener_matches
                else f"Listener is on {listener_host}:{int(port)}, expected 127.0.0.1:{int(port)}."
            ),
            "fix_command": fix_cmd,
        }

    prof = "Unknown"
    fw_on = False
    block_in = False
    port_allowed = False
    check_failed = False

    if os.name == "nt" or netsh_runner is not None:
        now = time.time()
        cached = None
        if not force_refresh and netsh_runner is None:
            with _FW_LOCK:
                if _FW_CACHE.get("port") == int(port) and (now - float(_FW_CACHE.get("ts", 0.0))) < 5.0:
                    cached = _FW_CACHE.get("data")
        if cached is not None:
            prof, fw_on, block_in, port_allowed = cached
        else:
            try:
                def _default_run(args: list[str]) -> str:
                    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
                    r = subprocess.run(args, capture_output=True, text=True, timeout=2.5, creationflags=flags)
                    if r.returncode != 0:
                        raise RuntimeError(f"netsh exited with code {r.returncode}")
                    return r.stdout or ""

                runner = netsh_runner or _default_run
                prof_out = runner(["netsh", "advfirewall", "show", "currentprofile"])
                if not str(prof_out or "").strip():
                    raise RuntimeError("Empty netsh profile output")
                prof, fw_on, block_in = _parse_windows_profile_firewall(prof_out)
                if prof == "Unknown" and "state" not in str(prof_out).lower():
                    raise RuntimeError("Unrecognized netsh profile output")
                if fw_on and block_in:
                    rules_out = runner(["netsh", "advfirewall", "firewall", "show", "rule", "name=all", "dir=in"])
                    port_allowed = _rules_allow_port_or_python(rules_out, int(port), prof, sys.executable)
                else:
                    port_allowed = True
                if netsh_runner is None:
                    with _FW_LOCK:
                        _FW_CACHE.update({"ts": now, "port": int(port), "data": (prof, fw_on, block_in, port_allowed)})
            except Exception:
                check_failed = True
                port_allowed = False
    else:
        port_allowed = True

    if not listener_matches:
        return {
            "status": "listener_mismatch",
            "listener_host": listener_host,
            "expected_host": expected_host,
            "listener_matches": False,
            "network_profile": prof,
            "firewall_active": fw_on,
            "port_allowed": port_allowed,
            "summary": f"Server listener is on {listener_host}:{int(port)} instead of {expected_host}:{int(port)}. Rebinding...",
            "fix_command": fix_cmd,
        }

    if check_failed:
        return {
            "status": "unknown",
            "listener_host": listener_host,
            "expected_host": expected_host,
            "listener_matches": True,
            "network_profile": prof,
            "firewall_active": fw_on,
            "port_allowed": False,
            "summary": f"Unable to verify Windows Firewall rules for TCP port {int(port)} (failing closed).",
            "fix_command": fix_cmd,
        }

    if fw_on and block_in and not port_allowed:
        return {
            "status": "firewall_blocked",
            "listener_host": listener_host,
            "expected_host": expected_host,
            "listener_matches": True,
            "network_profile": prof,
            "firewall_active": True,
            "port_allowed": False,
            "summary": (
                f"Windows Firewall ({prof} network — typical for Phone Hotspots) appears to block inbound TCP port {int(port)}. "
                f"Allow port {int(port)} in an Admin terminal or switch this Wi-Fi/Hotspot profile to Private in Windows Settings."
            ),
            "fix_command": fix_cmd,
        }

    return {
        "status": "ok",
        "listener_host": listener_host,
        "expected_host": expected_host,
        "listener_matches": True,
        "network_profile": prof,
        "firewall_active": fw_on,
        "port_allowed": True,
        "summary": (
            f"Ready — listening on {listener_host}:{int(port)} "
            f"(Windows {prof} profile permits port {int(port)})."
        ),
        "fix_command": fix_cmd,
    }


class CompanionAuthManager:
    """Manages single-use pairing codes and persistent DPAPI+HMAC paired device sessions."""

    _MAX_FAILURE_KEYS = 4096

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._challenges: dict[str, dict[str, Any]] = {}
        self._failures: OrderedDict[str, list[float]] = OrderedDict()

    def _prune_failures_locked(self, now: float, window_s: float) -> None:
        for k in list(self._failures.keys()):
            hist = [ts for ts in self._failures[k] if (now - ts) < window_s]
            if hist:
                self._failures[k] = hist
            else:
                self._failures.pop(k, None)
        while len(self._failures) > self._MAX_FAILURE_KEYS:
            self._failures.popitem(last=False)

    def _check_rate_limit(self, client_key: str, *, limit: int = 12, window_s: float = 60.0) -> bool:
        now = time.time()
        with self._lock:
            if len(self._failures) >= self._MAX_FAILURE_KEYS // 2:
                self._prune_failures_locked(now, window_s)
            hist = [ts for ts in self._failures.get(client_key, []) if (now - ts) < window_s]
            if hist:
                self._failures[client_key] = hist
                self._failures.move_to_end(client_key)
            else:
                self._failures.pop(client_key, None)
            return len(hist) < limit

    def _record_failure(self, client_key: str) -> None:
        now = time.time()
        with self._lock:
            hist = [ts for ts in self._failures.get(client_key, []) if (now - ts) < 60.0]
            hist.append(now)
            self._failures[client_key] = hist
            self._failures.move_to_end(client_key)
            if len(self._failures) > self._MAX_FAILURE_KEYS:
                self._prune_failures_locked(now, 60.0)

    @staticmethod
    def get_signing_key(db_obj: Any) -> str:
        """Load or create persistent 256-bit companion HMAC signing secret backed by SQLite + DPAPI."""
        return db_obj.get_or_create_secret("companion_signing_key", lambda: secrets.token_hex(32))

    def sign_session_value(self, device_id: str, raw_token: str, db_obj: Any) -> str:
        key = self.get_signing_key(db_obj)
        mac = hmac.new(
            key.encode("utf-8"),
            f"{device_id}:{raw_token}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()[:32]
        return f"{raw_token}.{mac}"

    def _verify_cookie_signature(self, device_id: str, raw_token: str, sig: str, db_obj: Any) -> bool:
        key = self.get_signing_key(db_obj)
        expected = hmac.new(
            key.encode("utf-8"),
            f"{device_id}:{raw_token}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()[:32]
        return hmac.compare_digest(sig, expected)

    def create_pairing_challenge(
        self,
        base_url: str,
        *,
        device_label: str = "Mobile Companion",
        ttl_s: int = 300,
        port: int | None = None,
    ) -> dict[str, Any]:
        """Generate a short single-use pairing code and scannable one-tap `/pair?code=` QR URL."""
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        code = "".join(secrets.choice(alphabet) for _ in range(8))
        now = time.time()
        clean_base = re.sub(r"[\x00-\x1f]+", "", str(base_url or "")).strip().rstrip("/")
        if clean_base:
            low_base = clean_base.lower()
            if "://" in clean_base:
                parsed_base = urlparse(clean_base)
                if parsed_base.scheme.lower() not in ("http", "https") or not parsed_base.hostname:
                    raise ValueError(f"Unsupported pairing base_url scheme: {parsed_base.scheme!r}")
                if parsed_base.username or parsed_base.password:
                    raise ValueError("Pairing base_url must not contain embedded credentials.")
            elif any(low_base.startswith(bad) for bad in ("javascript:", "data:", "vbscript:", "file:", "ftp:", "smb:", "blob:", "ms-msdt:", "search-ms:")):
                raise ValueError(f"Blocked unsafe pairing base_url scheme: '{clean_base[:64]}'")
            elif re.match(r"^[a-z][a-z0-9+.\-]*:(?!\d+(?:$|/))", low_base):
                raise ValueError(f"Unsupported pairing base_url scheme in '{clean_base[:64]}'")
            else:
                clean_base = f"http://{clean_base}"
        eff_port = int(port or 0)
        if not eff_port and clean_base:
            try:
                eff_port = int(urlparse(clean_base).port or 0)
            except Exception:
                eff_port = 0
        if not eff_port:
            try:
                from config import SERVER_PORT
                eff_port = int(SERVER_PORT or 5050)
            except Exception:
                eff_port = 5050
        if not clean_base or _is_loopback_url(clean_base):
            lan_ip = detect_lan_ipv4()
            if lan_ip:
                clean_base = f"http://{lan_ip}:{eff_port}"
            elif not clean_base:
                clean_base = f"http://127.0.0.1:{eff_port}"

        pair_url = f"{clean_base}/pair?code={code}"
        rec = {
            "code": code,
            "device_label": str(device_label or "Mobile Companion")[:60],
            "created_at": now,
            "expires_at": now + max(60, min(int(ttl_s), 900)),
            "used": False,
            "base_url": clean_base,
            "is_plaintext_lan": bool(clean_base.lower().startswith("http://")),
            "reachable": not _is_loopback_url(clean_base),
            "pair_url": pair_url,
            "qr_svg": generate_pairing_qr_svg(pair_url),
        }
        with self._lock:
            for k in list(self._challenges.keys()):
                if self._challenges[k]["expires_at"] < now or self._challenges[k]["used"]:
                    self._challenges.pop(k, None)
            self._challenges[code] = rec
        return dict(rec)

    def exchange_pairing_code(
        self,
        code: str,
        *,
        client_ip: str,
        user_agent: str,
        device_name: str,
        db_obj: Any,
    ) -> tuple[bool, dict[str, Any], int]:
        """Validate single-use pairing code (rate-limited) and mint persistent DPAPI-backed device session."""
        ip_key = f"pair:{client_ip or 'unknown'}"
        if not self._check_rate_limit(ip_key, limit=10, window_s=60.0):
            try:
                db_obj.log_audit("SECURITY", "companion_pair", "high", "RATE_LIMITED", f"Exceeded pairing attempts from {client_ip}")
            except Exception:
                pass
            return False, {"error": "Too many pairing attempts. Wait 60 seconds and retry."}, 429

        clean_code = re_clean_code(code)
        now = time.time()
        matched_rec: Optional[dict[str, Any]] = None
        was_used = False
        with self._lock:
            for k, ch in list(self._challenges.items()):
                if hmac.compare_digest(k, clean_code):
                    matched_rec = ch
                    was_used = bool(ch.get("used"))
                    if not was_used and ch["expires_at"] >= now:
                        ch["used"] = True
                    break

        if not matched_rec or was_used or matched_rec["expires_at"] < now:
            self._record_failure(ip_key)
            try:
                db_obj.log_audit("SECURITY", "companion_pair", "medium", "DENIED", f"Invalid or expired pairing code from {client_ip}")
            except Exception:
                pass
            return False, {"error": "Invalid or expired pairing code."}, 401

        raw_token = f"aria_mob_{secrets.token_urlsafe(28)}"
        dev_name = (device_name or _friendly_device_name(user_agent) or matched_rec.get("device_label") or "Mobile Phone").strip()[:64]
        dev_id = db_obj.register_paired_device(
            device_name=dev_name,
            user_agent=str(user_agent or "")[:200],
            token_hash=_hash_token(raw_token),
            raw_token=raw_token,
            pairing_method="qr_code",
        )
        register_runtime_secret(raw_token)
        cookie_token = self.sign_session_value(dev_id, raw_token, db_obj)
        try:
            db_obj.log_audit("SECURITY", "companion_pair", "low", "APPROVED", f"Paired mobile device '{dev_name}' ({dev_id}) from {client_ip}")
        except Exception:
            pass
        return True, {
            "device_id": dev_id,
            "device_name": dev_name,
            "token": raw_token,
            "cookie_token": cookie_token,
        }, 200

    @staticmethod
    def _is_device_expired(dev: dict[str, Any]) -> bool:
        now = time.time()
        exp = float(dev.get("expires_at") or 0.0)
        if exp > 0.0:
            return now > exp
        created = float(dev.get("created_at") or 0.0)
        if created > 0.0:
            return now > (created + SESSION_MAX_AGE_SECONDS)
        return False

    def _verify_credential(self, candidate: str, db_obj: Any, *, require_signature: bool = False) -> dict[str, Any] | None:
        """
        Verify signed cookie (`<raw_token>.<mac>`) or Bearer/legacy token without IP binding.
        Session cookies MUST carry an HMAC signature (`require_signature=True`).
        """
        val = str(candidate or "").strip()
        if not val:
            return None

        if "." in val:
            raw_token, sig = val.rsplit(".", 1)
            if not raw_token or not sig:
                return None
            dev = db_obj.verify_paired_device_token(_hash_token(raw_token))
            if (
                dev is not None
                and not self._is_device_expired(dev)
                and self._verify_cookie_signature(dev["id"], raw_token, sig, db_obj)
            ):
                return {
                    "auth": "paired_device",
                    "device": dev,
                    "signed_cookie": val,
                }
            return None

        if require_signature:
            return None

        dev = db_obj.verify_paired_device_token(_hash_token(val))
        if dev is not None and not self._is_device_expired(dev):
            return {
                "auth": "paired_device",
                "device": dev,
                "signed_cookie": self.sign_session_value(dev["id"], val, db_obj),
            }

        legacy_tok = db_obj.get_secret("remote_token", "")
        if legacy_tok and hmac.compare_digest(val, legacy_tok):
            return {"auth": "legacy_token", "device": None, "signed_cookie": ""}
        return None

    def authorize_remote_request(
        self,
        req: Any,
        db_obj: Any,
        *,
        record_failure: bool = True,
    ) -> tuple[bool, dict[str, Any], int]:
        """Validate non-loopback or proxy-forwarded HTTP calls against persistent device sessions."""
        client_ip = get_effective_client_ip(req)
        ip_key = f"auth:{client_ip}"
        if not self._check_rate_limit(ip_key, limit=25, window_s=60.0):
            return False, {"error": "Too many failed authorization attempts."}, 429

        prefs = db_obj.get_all_prefs()
        if not prefs.get("remote_access_enabled", False):
            return False, {"error": "Remote companion access is disabled on this laptop."}, 403

        hdrs = getattr(req, "headers", None) or {}
        cookies = getattr(req, "cookies", None) or {}

        auth_hdr = str(hdrs.get("Authorization") or "")
        bearer_tok = auth_hdr[7:].strip() if auth_hdr[:7].lower() == "bearer " else ""
        cookie_tok = str(cookies.get(SESSION_COOKIE_NAME) or "").strip()

        # Check cookie & Bearer header safely without letting stale client localStorage block a valid HttpOnly cookie.
        # Query-string ?token= auth is intentionally disallowed to prevent leakage in logs/Referers.
        candidates: list[tuple[str, str]] = []
        if cookie_tok:
            candidates.append(("cookie", cookie_tok))
        if bearer_tok:
            candidates.append(("bearer", bearer_tok))

        if not candidates:
            if record_failure:
                self._record_failure(ip_key)
            return False, {"error": "Unauthorized: paired device session required."}, 401

        for via, cand in candidates:
            verified = self._verify_credential(cand, db_obj, require_signature=(via == "cookie"))
            if verified is not None:
                return True, {**verified, "via": via}, 200

        if record_failure:
            self._record_failure(ip_key)
        try:
            db_obj.log_audit("SECURITY", "remote_auth", "medium", "DENIED", f"Rejected invalid session from {client_ip}")
        except Exception:
            pass
        return False, {"error": "Unauthorized: invalid or revoked device session."}, 401

    @staticmethod
    def revoke_legacy_token(db_obj: Any) -> bool:
        try:
            old = db_obj.get_secret("remote_token", "")
            deleted = bool(db_obj.delete_secret("remote_token"))
            if old:
                unregister_runtime_secret(old)
            return deleted
        except Exception:
            return False

    @staticmethod
    def revoke_device(device_id: str, db_obj: Any) -> bool:
        tok = db_obj.revoke_paired_device(device_id)
        if tok:
            unregister_runtime_secret(tok)
        return tok is not None

    @staticmethod
    def revoke_all_devices(db_obj: Any) -> int:
        tokens = db_obj.revoke_all_paired_devices()
        for tok in tokens:
            unregister_runtime_secret(tok)
        CompanionAuthManager.revoke_legacy_token(db_obj)
        return len(tokens)


def re_clean_code(raw: str) -> str:
    return "".join(ch for ch in str(raw or "").upper() if ch.isalnum())


def _friendly_device_name(user_agent: str) -> str:
    ua = str(user_agent or "").lower()
    if "iphone" in ua:
        return "iPhone"
    if "ipad" in ua:
        return "iPad"
    if "android" in ua:
        m = re.search(r";\s*([^;)]+)\s*(?:build|wv|\))", user_agent, re.IGNORECASE)
        if m:
            model = m.group(1).strip()
            if model and "linux" not in model.lower() and len(model) <= 32:
                return f"Android ({model})"
        return "Android Phone"
    if "mobile" in ua:
        return "Mobile Browser"
    return ""


def capture_remote_screen_peek_jpeg(max_width: int = 960, quality: int = 72) -> bytes:
    """
    On-demand single screen peek capture encoded straight to compressed JPEG bytes in RAM.
    Zero background loop and zero persistent screenshot files created on disk.
    """
    from PIL import Image, ImageGrab

    raw_img = None
    resized_img = None
    rgb_img = None
    try:
        raw_img = ImageGrab.grab(all_screens=False)
        img = raw_img
        w, h = img.size
        if w > max_width and max_width > 120:
            nh = max(1, int(h * (max_width / float(w))))
            resized_img = img.resize((max_width, nh), Image.Resampling.LANCZOS)
            img = resized_img
        rgb_img = img.convert("RGB")
        buf = io.BytesIO()
        rgb_img.save(buf, format="JPEG", quality=quality, optimize=True)
        return buf.getvalue()
    except OSError as e:
        logger.warning(f"Remote screen peek capture failed: {e}", "COMPANION")
        raise RuntimeError(f"Screen capture unavailable: {e}") from e
    finally:
        for obj in (rgb_img, resized_img, raw_img):
            if obj is not None:
                try:
                    obj.close()
                except Exception:
                    pass


companion_auth = CompanionAuthManager()
