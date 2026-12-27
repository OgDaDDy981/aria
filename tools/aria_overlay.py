"""
ARIA — Elegant Minimal In-Browser Virtual Cursor, Control Capsule & In-Page Approval Sheet.
Uses an isolated Shadow DOM host (`#aria-overlay-host`) with `pointer-events: none` so page
styles never clash and user browsing is never blocked. Deliberately silent (no sound beeps)
and free of garish full-screen borders — matte frosted obsidian glass inspired by Arc/Linear.
"""

from __future__ import annotations

import json
import secrets
from typing import Any

# Per-process cryptographic nonce & non-enumerable controller slot so untrusted page JS
# cannot spoof or spy on overlay state/control actions.
_OVERLAY_NONCE = secrets.token_hex(16)
_CTRL_KEY = f"__aria_{secrets.token_hex(8)}"


def get_overlay_nonce() -> str:
    """Return the per-process overlay nonce for host-side bridge verification."""
    return _OVERLAY_NONCE


_OVERLAY_BOOTSTRAP_TEMPLATE = r"""
(() => {
  const _ctrlKey = __ARIA_CTRL_KEY__;
  const _nonce = __ARIA_OVERLAY_NONCE__;
  if (window[_ctrlKey]) {
    if (!document.getElementById('aria-overlay-host')) {
      try { window[_ctrlKey].remount(_nonce); } catch (_) {}
    }
    return true;
  }
  const existing = document.getElementById('aria-overlay-host');
  if (existing) existing.remove();

  const host = document.createElement('div');
  host.id = 'aria-overlay-host';
  host.setAttribute('aria-hidden', 'false');
  host.style.cssText = 'position:fixed;inset:0;z-index:2147483646;pointer-events:none;background:transparent;border:none;margin:0;padding:0;';
  const shadow = host.attachShadow({ mode: 'closed' });

  const style = document.createElement('style');
  style.textContent = `
    :host { all: initial; }
    * { box-sizing: border-box; font-family: "Segoe UI", Inter, -apple-system, BlinkMacSystemFont, sans-serif; }

    .aria-vcursor {
      position: fixed;
      top: 0; left: 0;
      width: 24px; height: 24px;
      transform: translate3d(-60px, -60px, 0);
      transition: transform 0.24s cubic-bezier(0.22, 1, 0.36, 1), opacity 0.28s ease;
      pointer-events: none;
      opacity: 0;
      will-change: transform, opacity;
      z-index: 4;
    }
    .aria-vcursor.visible { opacity: 1; }
    .aria-vcursor svg {
      width: 20px; height: 20px;
      display: block;
      filter: drop-shadow(0 3px 8px rgba(0, 0, 0, 0.36));
    }
    .aria-cursor-tag {
      position: absolute;
      left: 18px; top: 15px;
      white-space: nowrap;
      max-width: 190px;
      overflow: hidden;
      text-overflow: ellipsis;
      padding: 3px 8px;
      border-radius: 999px;
      font-size: 11px;
      font-weight: 500;
      letter-spacing: -0.01em;
      color: rgba(244, 245, 248, 0.94);
      background: rgba(15, 17, 23, 0.82);
      backdrop-filter: blur(12px) saturate(140%);
      -webkit-backdrop-filter: blur(12px) saturate(140%);
      border: 1px solid rgba(255, 255, 255, 0.12);
      box-shadow: 0 4px 14px rgba(0, 0, 0, 0.24);
      opacity: 0;
      transition: opacity 0.18s ease;
    }
    .aria-cursor-tag.visible { opacity: 1; }

    .aria-ripple {
      position: fixed;
      width: 26px; height: 26px;
      margin-left: -13px; margin-top: -13px;
      border-radius: 50%;
      border: 1.5px solid rgba(255, 255, 255, 0.72);
      box-shadow: 0 0 0 1px rgba(15, 17, 23, 0.22);
      pointer-events: none;
      opacity: 0;
      transform: scale(0.35);
      z-index: 3;
    }
    .aria-ripple.pulse {
      animation: ariaRippleOut 0.42s cubic-bezier(0.22, 1, 0.36, 1) forwards;
    }
    @keyframes ariaRippleOut {
      0% { opacity: 0.9; transform: scale(0.35); }
      100% { opacity: 0; transform: scale(1.95); }
    }

    .aria-reticle {
      position: fixed;
      pointer-events: none;
      border-radius: 7px;
      border: 1px solid rgba(255, 255, 255, 0.42);
      background: rgba(255, 255, 255, 0.04);
      box-shadow: 0 0 0 3px rgba(148, 163, 184, 0.16);
      opacity: 0;
      transition: opacity 0.2s ease, transform 0.2s ease, width 0.18s ease, height 0.18s ease, left 0.18s ease, top 0.18s ease;
      z-index: 2;
    }
    .aria-reticle.visible { opacity: 1; }

    .aria-dock {
      position: fixed;
      left: 50%;
      bottom: 18px;
      transform: translateX(-50%);
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: 10px;
      pointer-events: none;
      z-index: 5;
    }

    .aria-capsule {
      display: inline-flex;
      align-items: center;
      gap: 10px;
      padding: 7px 9px 7px 13px;
      border-radius: 999px;
      background: rgba(15, 17, 23, 0.80);
      backdrop-filter: blur(20px) saturate(145%);
      -webkit-backdrop-filter: blur(20px) saturate(145%);
      border: 1px solid rgba(255, 255, 255, 0.12);
      box-shadow: 0 10px 30px rgba(0, 0, 0, 0.30);
      color: rgba(244, 245, 248, 0.94);
      font-size: 12px;
      letter-spacing: -0.01em;
      pointer-events: auto;
      opacity: 0;
      transform: translateY(10px);
      transition: opacity 0.22s ease, transform 0.24s cubic-bezier(0.22, 1, 0.36, 1);
    }
    .aria-capsule.visible { opacity: 1; transform: translateY(0); }
    .aria-dot {
      width: 6px; height: 6px; border-radius: 50%;
      background: #93c5fd;
      box-shadow: 0 0 8px rgba(147, 197, 253, 0.55);
      animation: ariaBreathe 2.2s ease-in-out infinite;
    }
    .aria-dot.paused { background: #fcd34d; box-shadow: none; animation: none; }
    .aria-dot.awaiting { background: #e2e8f0; box-shadow: 0 0 8px rgba(226, 232, 240, 0.45); }
    @keyframes ariaBreathe {
      0%, 100% { opacity: 0.45; transform: scale(0.92); }
      50% { opacity: 1; transform: scale(1.1); }
    }
    .aria-status-txt {
      max-width: 280px;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
      font-weight: 500;
    }
    .aria-cap-sep { width: 1px; height: 14px; background: rgba(255, 255, 255, 0.12); }
    .aria-cap-btn {
      border: none;
      background: transparent;
      color: rgba(226, 232, 240, 0.80);
      font-size: 11px;
      font-weight: 500;
      padding: 4px 8px;
      border-radius: 999px;
      cursor: pointer;
      transition: background 0.15s ease, color 0.15s ease;
    }
    .aria-cap-btn:hover { background: rgba(255, 255, 255, 0.10); color: #fff; }
    .aria-cap-btn.stop:hover { background: rgba(244, 63, 94, 0.22); color: #fda4af; }

    .aria-perm-card {
      width: min(390px, calc(100vw - 28px));
      padding: 16px 18px 14px;
      border-radius: 16px;
      background: rgba(15, 17, 23, 0.88);
      backdrop-filter: blur(24px) saturate(150%);
      -webkit-backdrop-filter: blur(24px) saturate(150%);
      border: 1px solid rgba(255, 255, 255, 0.14);
      box-shadow: 0 18px 48px rgba(0, 0, 0, 0.42);
      color: #f4f5f8;
      pointer-events: auto;
      opacity: 0;
      transform: translateY(14px) scale(0.98);
      transition: opacity 0.22s ease, transform 0.26s cubic-bezier(0.22, 1, 0.36, 1);
      display: none;
    }
    .aria-perm-card.visible {
      display: block;
      opacity: 1;
      transform: translateY(0) scale(1);
    }
    .aria-perm-eyebrow {
      display: flex; align-items: center; justify-content: space-between;
      font-size: 10px; font-weight: 600; letter-spacing: 0.08em; text-transform: uppercase;
      color: rgba(148, 163, 184, 0.92);
      margin-bottom: 6px;
    }
    .aria-risk-pill {
      padding: 2px 7px; border-radius: 999px;
      background: rgba(255, 255, 255, 0.08);
      color: rgba(226, 232, 240, 0.9);
      font-size: 10px; font-weight: 600;
    }
    .aria-risk-pill.high { background: rgba(244, 63, 94, 0.20); color: #fda4af; }
    .aria-perm-title { font-size: 14px; font-weight: 600; margin: 0 0 5px; letter-spacing: -0.01em; color: #f8fafc; }
    .aria-perm-msg { font-size: 12px; line-height: 1.48; color: rgba(203, 213, 225, 0.9); margin: 0 0 14px; word-break: break-word; }
    .aria-perm-actions { display: flex; align-items: center; justify-content: flex-end; gap: 8px; }
    .aria-btn {
      padding: 6px 14px; border-radius: 9px; font-size: 12px; font-weight: 600; cursor: pointer;
      border: 1px solid rgba(255, 255, 255, 0.14);
      transition: background 0.15s ease, transform 0.12s ease, border-color 0.15s ease;
    }
    .aria-btn-deny { background: transparent; color: rgba(226, 232, 240, 0.85); }
    .aria-btn-deny:hover { background: rgba(255, 255, 255, 0.08); color: #fff; }
    .aria-btn-allow { background: #f8fafc; color: #0f172a; border-color: #f8fafc; }
    .aria-btn-allow:hover { background: #e2e8f0; }
  `;
  shadow.appendChild(style);

  const reticle = document.createElement('div');
  reticle.className = 'aria-reticle';
  shadow.appendChild(reticle);

  const ripple = document.createElement('div');
  ripple.className = 'aria-ripple';
  shadow.appendChild(ripple);

  const cursor = document.createElement('div');
  cursor.className = 'aria-vcursor';
  cursor.innerHTML = `
    <svg viewBox="0 0 24 24" fill="none">
      <path d="M5.2 3.2L19.2 12.1L12.6 13.5L9.4 19.6L5.2 3.2Z" fill="#f8fafc" stroke="#0f172a" stroke-width="1.5" stroke-linejoin="round"/>
    </svg>
    <div class="aria-cursor-tag"></div>
  `;
  shadow.appendChild(cursor);

  const dock = document.createElement('div');
  dock.className = 'aria-dock';
  dock.innerHTML = `
    <div class="aria-perm-card" role="dialog" aria-label="ARIA Permission Request">
      <div class="aria-perm-eyebrow">
        <span>ARIA Approval</span>
        <span class="aria-risk-pill"></span>
      </div>
      <div class="aria-perm-title"></div>
      <div class="aria-perm-msg"></div>
      <div class="aria-perm-actions">
        <span style="font-size:11px;color:rgba(203,213,225,0.88);font-weight:500;">Approve in ARIA window</span>
      </div>
    </div>
    <div class="aria-capsule" role="status" aria-live="polite">
      <span class="aria-dot"></span>
      <span class="aria-status-txt">ARIA · Ready</span>
      <span class="aria-cap-sep"></span>
      <button type="button" class="aria-cap-btn pause">Pause</button>
      <button type="button" class="aria-cap-btn stop">Stop</button>
    </div>
  `;
  shadow.appendChild(dock);

  const tagEl = cursor.querySelector('.aria-cursor-tag');
  const capsuleEl = dock.querySelector('.aria-capsule');
  const dotEl = dock.querySelector('.aria-dot');
  const statusEl = dock.querySelector('.aria-status-txt');
  const permCard = dock.querySelector('.aria-perm-card');
  const permRisk = dock.querySelector('.aria-risk-pill');
  const permTitle = dock.querySelector('.aria-perm-title');
  const permMsg = dock.querySelector('.aria-perm-msg');

  const _push = (typeof window.ariaOverlayPush === 'function') ? window.ariaOverlayPush.bind(window) : null;
  let controlAction = '';
  let activePermId = '';
  let reticleTimer = null;
  let tagTimer = null;

  dock.querySelector('.aria-cap-btn.pause').addEventListener('click', (e) => {
    e.stopPropagation();
    if (!e.isTrusted) return;
    controlAction = 'pause';
    dotEl.className = 'aria-dot paused';
    statusEl.textContent = 'ARIA · Pause requested';
    try { if (_push) _push({ type: 'control', action: 'pause', nonce: _nonce }); } catch (_) {}
  });
  dock.querySelector('.aria-cap-btn.stop').addEventListener('click', (e) => {
    e.stopPropagation();
    if (!e.isTrusted) return;
    controlAction = 'stop';
    dotEl.className = 'aria-dot paused';
    statusEl.textContent = 'ARIA · Stopping…';
    try { if (_push) _push({ type: 'control', action: 'stop', nonce: _nonce }); } catch (_) {}
  });

  const controller = Object.freeze({
    remount(n) {
      if (n !== _nonce) return false;
      if (!document.getElementById('aria-overlay-host')) {
        (document.body || document.documentElement).appendChild(host);
      }
      return true;
    },
    setStatus(n, text, mode) {
      if (n !== _nonce) return false;
      statusEl.textContent = String(text || 'ARIA · Working');
      dotEl.className = 'aria-dot' + (mode === 'paused' ? ' paused' : (mode === 'awaiting' ? ' awaiting' : ''));
      capsuleEl.classList.add('visible');
      return true;
    },
    hide(n) {
      if (n !== _nonce) return false;
      capsuleEl.classList.remove('visible');
      cursor.classList.remove('visible');
      reticle.classList.remove('visible');
      permCard.classList.remove('visible');
      activePermId = '';
      return true;
    },
    moveAndPulse(n, x, y, label, bbox, doPulse) {
      if (n !== _nonce) return false;
      const tx = Math.max(4, Math.min((window.innerWidth || 1280) - 8, Number(x) || 0));
      const ty = Math.max(4, Math.min((window.innerHeight || 720) - 8, Number(y) || 0));
      cursor.classList.add('visible');
      cursor.style.transform = `translate3d(${tx}px, ${ty}px, 0)`;
      if (label) {
        tagEl.textContent = String(label).slice(0, 32);
        tagEl.classList.add('visible');
        clearTimeout(tagTimer);
        tagTimer = setTimeout(() => tagEl.classList.remove('visible'), 1600);
      }
      if (Array.isArray(bbox) && bbox.length === 4) {
        const bw = Math.max(8, Number(bbox[2]) - Number(bbox[0]));
        const bh = Math.max(8, Number(bbox[3]) - Number(bbox[1]));
        reticle.style.left = `${Number(bbox[0]) - 2}px`;
        reticle.style.top = `${Number(bbox[1]) - 2}px`;
        reticle.style.width = `${bw + 4}px`;
        reticle.style.height = `${bh + 4}px`;
        reticle.classList.add('visible');
        clearTimeout(reticleTimer);
        reticleTimer = setTimeout(() => reticle.classList.remove('visible'), 520);
      }
      if (doPulse) {
        ripple.style.left = `${tx}px`;
        ripple.style.top = `${ty}px`;
        ripple.classList.remove('pulse');
        void ripple.offsetWidth;
        ripple.classList.add('pulse');
      }
      capsuleEl.classList.add('visible');
      if (label) {
        statusEl.textContent = `ARIA · ${String(label).slice(0, 44)}`;
        dotEl.className = 'aria-dot';
      }
      return true;
    },
    showPermission(n, id, title, msg, risk) {
      if (n !== _nonce) return false;
      activePermId = String(id || '');
      permTitle.textContent = String(title || 'Confirm action');
      permMsg.textContent = String(msg || '');
      const rl = String(risk || 'medium').toLowerCase();
      permRisk.textContent = rl === 'high' ? 'High Risk' : 'Confirm';
      permRisk.className = 'aria-risk-pill' + (rl === 'high' ? ' high' : '');
      permCard.classList.add('visible');
      capsuleEl.classList.add('visible');
      dotEl.className = 'aria-dot awaiting';
      statusEl.textContent = 'ARIA · Approve in ARIA window';
      return true;
    },
    dismissPermission(n, id) {
      if (n !== _nonce) return false;
      if (!id || activePermId === String(id)) {
        permCard.classList.remove('visible');
        activePermId = '';
        dotEl.className = 'aria-dot';
      }
      return true;
    },
    peekControl(n) {
      if (n !== _nonce) return '';
      return controlAction;
    },
    pollControl(n) {
      if (n !== _nonce) return '';
      const a = controlAction;
      controlAction = '';
      return a;
    },
  });

  Object.defineProperty(window, _ctrlKey, {
    value: controller,
    enumerable: false,
    writable: false,
    configurable: false,
  });

  (document.body || document.documentElement).appendChild(host);
  return true;
})();
"""

OVERLAY_BOOTSTRAP_JS = (
    _OVERLAY_BOOTSTRAP_TEMPLATE
    .replace("__ARIA_CTRL_KEY__", json.dumps(_CTRL_KEY))
    .replace("__ARIA_OVERLAY_NONCE__", json.dumps(_OVERLAY_NONCE))
)


def build_init_overlay_js() -> str:
    """Return safe persistent init script for Playwright `context.add_init_script` across navigations."""
    return (
        "(() => {"
        " const mount = () => { try { " + OVERLAY_BOOTSTRAP_JS + " } catch (_) {} };"
        " if (document.documentElement) mount();"
        " else document.addEventListener('DOMContentLoaded', mount, { once: true });"
        "})();"
    )


def build_move_and_pulse_js(
    x: float,
    y: float,
    *,
    label: str = "",
    bbox: list[int] | list[float] | None = None,
    pulse: bool = True,
) -> str:
    """Return JS expression that ensures overlay exists and animates virtual cursor smoothly."""
    ck = json.dumps(_CTRL_KEY)
    nk = json.dumps(_OVERLAY_NONCE)
    args = json.dumps([float(x), float(y), str(label or "")[:44], bbox or None, bool(pulse)])
    return f"(() => {{ {OVERLAY_BOOTSTRAP_JS}; const c=window[{ck}]; const a={args}; if(c) c.moveAndPulse({nk},a[0],a[1],a[2],a[3],a[4]); return JSON.stringify({{ok:true}}); }})()"


def build_status_js(text: str, mode: str = "active") -> str:
    ck = json.dumps(_CTRL_KEY)
    nk = json.dumps(_OVERLAY_NONCE)
    args = json.dumps([str(text or "")[:64], str(mode or "active")])
    return f"(() => {{ {OVERLAY_BOOTSTRAP_JS}; const c=window[{ck}]; const a={args}; if(c) c.setStatus({nk},a[0],a[1]); return JSON.stringify({{ok:true}}); }})()"


def build_hide_js() -> str:
    ck = json.dumps(_CTRL_KEY)
    nk = json.dumps(_OVERLAY_NONCE)
    return f"(() => {{ const c=window[{ck}]; if(c) c.hide({nk}); return JSON.stringify({{ok:true}}); }})()"


def build_show_permission_js(req_id: str, title: str, message: str, risk_level: str = "medium") -> str:
    # Keep message concise — strip noisy raw JSON parameter dump for clean visual presentation
    ck = json.dumps(_CTRL_KEY)
    nk = json.dumps(_OVERLAY_NONCE)
    clean_msg = str(message or "").split("\n\nParameters:")[0].strip()[:220]
    args = json.dumps([str(req_id), str(title or "Approval Required")[:80], clean_msg, str(risk_level or "medium")])
    return f"(() => {{ {OVERLAY_BOOTSTRAP_JS}; const c=window[{ck}]; const a={args}; if(c) c.showPermission({nk},a[0],a[1],a[2],a[3]); return JSON.stringify({{ok:true}}); }})()"


def build_poll_permission_js(req_id: str) -> str:
    # Informational-only page overlay: untrusted page JS must NEVER resolve/approve permissions.
    _ = str(req_id)
    ck = json.dumps(_CTRL_KEY)
    nk = json.dumps(_OVERLAY_NONCE)
    return (
        "(() => {"
        f" const c=window[{ck}];"
        f" const act=(c&&typeof c.peekControl==='function')?c.peekControl({nk}):'';"
        " if(act==='stop') return JSON.stringify({resolved:true,approved:false,control:'stop'});"
        " return JSON.stringify({resolved:false,control:act});"
        "})()"
    )


def build_dismiss_permission_js(req_id: str) -> str:
    ck = json.dumps(_CTRL_KEY)
    nk = json.dumps(_OVERLAY_NONCE)
    rid = json.dumps(str(req_id))
    return f"(() => {{ const c=window[{ck}]; if(c) c.dismissPermission({nk},{rid}); return JSON.stringify({{ok:true}}); }})()"


def build_poll_control_js() -> str:
    ck = json.dumps(_CTRL_KEY)
    nk = json.dumps(_OVERLAY_NONCE)
    return (
        "(() => {"
        f" const c=window[{ck}];"
        f" const a=(c&&typeof c.pollControl==='function')?c.pollControl({nk}):'';"
        " return JSON.stringify({action:a});"
        "})()"
    )


def clean_permission_summary(message: str) -> str:
    """Format permission message cleanly without raw JSON blocks."""
    return str(message or "").split("\n\nParameters:")[0].strip()[:240]
