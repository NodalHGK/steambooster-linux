#!/usr/bin/env python3
"""SteamBooster Linux host — CDP injector compatible with open booster-framework.

Injects:
  - SharedJSContext  → framework with contextKind=shared (relay only)
  - Steam / SP Desktop → framework + checkout/rateaccount/addfunds/skins/viral (main)
  - store/community/help → framework + addfunds/skins (contextKind=web)
  - steambalance.cc → window.SteamBooster bridge (catalogue / front SPA)

Native bridge via Runtime.addBinding('__sb_native') → Python ops → __sb_resolve.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import requests
import websockets
from websockets.asyncio.client import connect as ws_connect

BASE = Path(__file__).resolve().parent
DATA = BASE / "data"
CONFIG_DIR = DATA / "configs"
SETUP_ID_FILE = DATA / "setup_id"
STEAM_ROOT = Path.home() / ".local/share/Steam"
STEAM_LINK = Path.home() / ".steam" / "steam"
CDP_HTTP = "http://127.0.0.1:8080"
CDP_JSON = f"{CDP_HTTP}/json"

FRAMEWORK = (BASE / "booster-framework-1.0.9.js").read_text("utf-8")
# Upstream still routes the popup «ТЕЛЕГРАМ» button through steambalance.cc/c/0eb9,
# which redirects to the old channel. Point it at the current one.
TELEGRAM_URL = "https://t.me/steambalance_cc"
_TG_OLD = "telegram:`${E}/c/0eb9`"
_checkout_src = (BASE / "booster-checkout-1.0.16.js").read_text("utf-8")
if _checkout_src.count(_TG_OLD) == 1:
    _checkout_src = _checkout_src.replace(_TG_OLD, f"telegram:`{TELEGRAM_URL}`")
else:
    print("! checkout: telegram url pattern not found — upstream link left as is")
CHECKOUT = _checkout_src
ADDFUNDS = (BASE / "booster-addfunds-1.0.12.js").read_text("utf-8")
RATEACCOUNT = (BASE / "booster-rateaccount-1.0.8.js").read_text("utf-8")
SKINS = (BASE / "booster-skins-0.1.13.js").read_text("utf-8")
VIRAL = (BASE / "booster-viral-1.0.0.js").read_text("utf-8")

HTTP = requests.Session()
HTTP.trust_env = False

ALLOWED_NET_HOSTS = {
    "steambalance.cc",
    "www.steambalance.cc",
    "jivo.chat",
    "www.jivo.chat",
}

INJECTOR_VERSION = "1.0.9-linux-host.21"
RELAY_SECRET = "linux-relay-sb"
KEYS_PURCHASE = "__sb_linux_keys_purchase"
TOPUP_OPEN = "__sb_linux_topup_open"
RATE_ACCOUNT_DATA = "__sb_linux_rate_account_data"
FRIENDS_DATA = "__sb_linux_friends_data"
TRADE_AUTO_ACCEPT = "__sb_linux_trade_auto_accept"

# Native trade ops (Capability.Trades): booster-checkout on the main shell only.
# Steam cookies / JWT never leave this process and only go to these two hosts.
TRADE_OPS = ("trades_accept", "trades_find", "trades_notify")
STEAM_COMMUNITY = "https://steamcommunity.com"
STEAM_API = "https://api.steampowered.com"
STEAMID64_BASE = 76561197960265728
TRADE_HTTP_TIMEOUT = 8.0
TRADE_AUTO_ACCEPT_FILE = "booster-checkout__trade_auto_accept.json"
TRADE_NOTIFY_TEXT = {
    "accepted": "Трейд принят автоматически: {item}",
    "needs_confirmation": "Трейд принят: {item}. Подтвердите его в Steam",
    "not_accepted": "Трейд не принят автоматически: {item}. Проверьте его в Steam",
}
TRADE_NOTIFY_MIN_INTERVAL = 2.0

# Best-effort Steam identity for steambalance.cc (catalogue) bridge
_IDENTITY: dict[str, Any] = {"steamId": None, "country": None, "accountName": None}


def ensure_dirs() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)


def setup_id() -> str:
    ensure_dirs()
    if SETUP_ID_FILE.exists():
        return SETUP_ID_FILE.read_text("utf-8").strip() or str(uuid.uuid4())
    sid = str(uuid.uuid4())
    SETUP_ID_FILE.write_text(sid, "utf-8")
    return sid


def enable_cef() -> None:
    for root in (STEAM_ROOT, STEAM_LINK):
        try:
            root.mkdir(parents=True, exist_ok=True)
            (root / ".cef-enable-remote-debugging").touch(exist_ok=True)
        except OSError as e:
            print(f"! CEF marker {root}: {e}")


def cdp_up() -> bool:
    try:
        r = HTTP.get(CDP_JSON, timeout=1)
        return r.ok and r.text.lstrip().startswith("[")
    except Exception:
        return False


def steam_running() -> bool:
    return subprocess.run(["pgrep", "-x", "steam"], stdout=subprocess.DEVNULL).returncode == 0


def stop_steam() -> None:
    subprocess.run(
        ["killall", "-9", "steam", "steamwebhelper"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    time.sleep(1.5)


def start_steam() -> None:
    subprocess.Popen(
        ["steam", "-cef-enable-debugging"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def ensure_steam() -> None:
    enable_cef()
    if cdp_up():
        print(f"✔ CDP {CDP_HTTP}")
        return
    if steam_running():
        print("-> Steam без CDP — перезапуск…")
        stop_steam()
    else:
        print("-> Старт Steam с CEF debugging…")
    start_steam()
    for i in range(90):
        time.sleep(1)
        if cdp_up():
            print(f"✔ CDP за {i + 1}с")
            return
        if i in (15, 35, 60):
            print(f"   …ждём ({i + 1}с)")
    raise RuntimeError("CDP :8080 не поднялся")


def list_targets() -> list[dict]:
    r = HTTP.get(CDP_JSON, timeout=2)
    r.raise_for_status()
    return r.json()


def classify(t: dict, prev_role: str | None = None) -> str | None:
    url = (t.get("url") or "").lower()
    title = t.get("title") or ""
    ttype = t.get("type") or ""
    if ttype not in ("page", "iframe", ""):
        return None
    if "devtools://" in url or title.startswith("DevTools"):
        return None
    if title == "SharedJSContext":
        return "shared"
    # Catalogue / front SPA needs window.SteamBooster, not store page-mods.
    blob = f"{url} {title}".lower()
    if "steambalance.cc" in blob or "steambalance.gg" in blob:
        return "front"
    # Keep front only while URL is still blank/data during SPA boot. Do NOT key
    # off the lagged CDP title — it can stay «Пополнение…» after navigating to
    # steamcommunity and would wrongly keep role=front on market pages.
    if prev_role == "front" and (
        url.startswith("about:blank")
        or url.startswith("data:text/html")
        or url == ""
    ):
        return "front"
    if any(
        h in url
        for h in (
            "store.steampowered.com",
            "steamcommunity.com",
            "help.steampowered.com",
        )
    ):
        return "web"
    if title == "Steam" or title.startswith("SP Desktop") or title.startswith("SP Steam"):
        return "main"
    if "steamloopback.host" in url and title not in ("",):
        # other steamloopback pages — skip menus
        if "Supernav" in title or "Menu" in title or "Root Menu" in title:
            return None
    return None


def plugins_for(kind: str) -> list[dict]:
    checkout = {
        "id": "booster-checkout",
        "version": "1.0.16",
        "apiVersion": 1,
        "contextKinds": ["main"],
        "required": True,
        "grantedCapabilities": ["ui", "steam", "configs", "bus", "keys", "net", "trades"],
        "allowedHosts": ["steambalance.cc", "www.steambalance.cc", "jivo.chat"],
        "subscribeTopics": [
            "booster-addfunds.topup-requested",
            "booster-addfunds.user.snapshot.request",
            "booster-addfunds.keys.request",
            "booster-addfunds.keys.purchase",
            "booster-addfunds.keys.config.request",
            "booster-skins.order.created",
            "booster-skins.our-trades.request",
        ],
    }
    rate = {
        "id": "booster-rateaccount",
        "version": "1.0.8",
        "apiVersion": 1,
        "contextKinds": ["main"],
        "required": True,
        "grantedCapabilities": ["ui", "steam"],
    }
    addfunds = {
        "id": "booster-addfunds",
        "version": "1.0.12",
        "apiVersion": 1,
        "contextKinds": ["web", "main"],
        "urlPatterns": [r"^https://store\.steampowered\.com(/.*)?$"],
        "required": True,
        "grantedCapabilities": ["ui", "steam", "configs", "bus", "pages", "net"],
        "allowedHosts": ["steambalance.cc", "www.steambalance.cc"],
        "subscribeTopics": [
            "booster-checkout.keys.response",
            "booster-checkout.keys.email-required",
            "booster-checkout.keys.purchase-result",
            "booster-checkout.keys.ready",
            "booster-checkout.user.snapshot",
            "booster-checkout.keys.config",
        ],
    }
    skins = {
        "id": "booster-skins",
        "version": "0.1.13",
        "apiVersion": 1,
        "contextKinds": ["web", "main"],
        "urlPatterns": [r"^https://steamcommunity\.com(/.*)?$"],
        "required": True,
        "grantedCapabilities": ["ui", "steam", "configs", "pages", "net", "bus"],
        "allowedHosts": ["steambalance.cc", "www.steambalance.cc"],
        "subscribeTopics": ["booster-checkout.our-trades.result"],
    }
    viral = {
        "id": "booster-viral",
        "version": "1.0.0",
        "apiVersion": 1,
        "contextKinds": ["main"],
        "required": True,
        "grantedCapabilities": ["ui", "steam"],
    }
    if kind == "shared":
        return [checkout, rate, addfunds, skins, viral]  # listed but not drained in shared
    if kind == "main":
        # addfunds Main install registers store-nav menu item via relay
        return [checkout, rate, addfunds, skins, viral]
    if kind == "web":
        return [addfunds, skins]
    if kind == "front":
        return []
    return []


def manifest_js(kind: str) -> str:
    # Map inject role → framework contextKind
    ctx = {"shared": "shared", "main": "main", "web": "web", "front": "tabbedBrowser"}[kind]
    sec: dict[str, str] = {
        "frameworkToken": "linux-fw",
        "relaySecret": RELAY_SECRET,
    }
    if kind == "main":
        # Lets host.purchase_key / open_topup / rate / friends call into framework.
        sec["keysPurchase"] = KEYS_PURCHASE
        sec["topupOpen"] = TOPUP_OPEN
        sec["rateAccountData"] = RATE_ACCOUNT_DATA
        sec["friendsData"] = FRIENDS_DATA
        sec["tradeAutoAccept"] = TRADE_AUTO_ACCEPT
    manifest = {
        "injectorVersion": INJECTOR_VERSION,
        "contextKind": ctx,
        "userDisabledPlugins": [],
        "tabbedShellHints": [],
        "plugins": plugins_for(kind),
        "_sec": sec,
    }
    return json.dumps(manifest, ensure_ascii=False)


def update_identity(**kwargs: Any) -> None:
    for k, v in kwargs.items():
        if k in _IDENTITY and v:
            _IDENTITY[k] = v
    # Persist country beside set_store_country cache when we learn it
    if kwargs.get("country") or kwargs.get("steamId"):
        path = DATA / "store_country.json"
        try:
            cur: dict[str, Any] = {}
            if path.exists():
                cur = json.loads(path.read_text("utf-8"))
            if kwargs.get("country"):
                cur["country"] = kwargs["country"]
            if kwargs.get("steamId"):
                cur["steamId"] = kwargs["steamId"]
            DATA.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(cur), "utf-8")
        except Exception:
            pass


def load_identity_from_disk() -> None:
    path = DATA / "store_country.json"
    if not path.exists():
        return
    try:
        cur = json.loads(path.read_text("utf-8"))
        if cur.get("country"):
            _IDENTITY["country"] = cur["country"]
        if cur.get("steamId"):
            _IDENTITY["steamId"] = str(cur["steamId"])
    except Exception:
        pass


WEB_HOSTS = ("store.steampowered.com", "steamcommunity.com", "help.steampowered.com")


def is_front_host(host: str) -> bool:
    return any(host == h or host.endswith("." + h) for h in ("steambalance.cc", "steambalance.gg"))


def front_bridge_ondoc_js() -> str:
    """front_bridge_js for addScriptToEvaluateOnNewDocument: steambalance.cc documents only."""
    return (
        "if (/(^|\\.)steambalance\\.(cc|gg)$/i.test(location.hostname)) {\n"
        + front_bridge_js()
        + "\n}"
    )


def front_bridge_js() -> str:
    """window.SteamBooster for steambalance.cc catalogue / contest SPA."""
    sid = json.dumps(setup_id())
    return f"""
(() => {{
  if (window.__sb_linux_front_v11) return;
  window.__sb_linux_front_v11 = true;
  window.__SB_BOOSTER_UUID__ = {sid};
  const pending = new Map();
  let rid = 1;
  const prevResolve = window.__sb_resolve;
  window.__sb_resolve = (id, resp) => {{
    const p = pending.get(id);
    if (p) {{
      pending.delete(id);
      if (resp && resp.ok) p.resolve(resp.result);
      else p.reject(new Error((resp && resp.error) || 'bridge error'));
      return;
    }}
    if (typeof prevResolve === 'function') try {{ prevResolve(id, resp); }} catch (_) {{}}
  }};
  function call(op, args) {{
    return new Promise((resolve, reject) => {{
      const requestId = rid++;
      // Rate/friends collection can take ~35s + CDP transfer of a large payload.
      const waitMs = (op === 'get_rate_account_data' || op === 'get_friends' || op === 'get_friend_data')
        ? 90000 : 30000;
      const t = setTimeout(() => {{
        if (pending.has(requestId)) {{
          pending.delete(requestId);
          reject(new Error('sb: мост молчит'));
        }}
      }}, waitMs);
      pending.set(requestId, {{
        resolve: (v) => {{ clearTimeout(t); resolve(v); }},
        reject: (e) => {{ clearTimeout(t); reject(e); }},
      }});
      try {{
        if (typeof window.__sb_native !== 'function') {{
          pending.delete(requestId);
          clearTimeout(t);
          reject(new Error('__sb_native missing'));
          return;
        }}
        window.__sb_native(JSON.stringify({{
          op, args: args || {{}}, requestId, kind: 'request', pluginId: 'linux-front'
        }}));
      }} catch (e) {{
        pending.delete(requestId);
        clearTimeout(t);
        reject(e);
      }}
    }});
  }}
  window.SteamBooster = {{
    isSteamBooster: true,
    getSteamId: async () => {{
      const r = await call('get_steam_identity', {{}});
      return {{ steamId: (r && r.steamId) || null }};
    }},
    getStoreCountry: async (steamId) => {{
      const r = await call('get_steam_identity', {{ steamId }});
      const c = (r && r.country) || 'RU';
      return {{ country: String(c).toUpperCase() }};
    }},
    purchaseKey: async (itemId, opts) => {{
      const gameName = opts && typeof opts.gameName === 'string' ? opts.gameName : undefined;
      try {{
        return await call('purchase_key', {{ itemId, gameName }});
      }} catch (e) {{
        return {{ ok: false, error: 'order-failed', message: String(e && e.message || e) }};
      }}
    }},
    openTopup: async (amount) => {{
      try {{
        const args = (typeof amount === 'number' && Number.isFinite(amount)) ? {{ amount }} : {{}};
        return await call('open_topup', args);
      }} catch (e) {{
        return {{ ok: false, error: 'failed', message: String(e && e.message || e) }};
      }}
    }},
    getRateAccountData: async () => {{
      return await call('get_rate_account_data', {{}});
    }},
    getFriends: async () => {{
      return await call('get_friends', {{}});
    }},
    getFriendData: async (steamId) => {{
      return await call('get_friend_data', {{ steamId }});
    }},
    openFriendChat: async (steamId, message) => {{
      try {{
        return await call('open_friend_chat', {{
          steamId,
          message: (typeof message === 'string' ? message : undefined),
        }});
      }} catch (e) {{
        return {{ ok: false, error: String(e && e.message || e) }};
      }}
    }},
    getTradeAutoAccept: async () => {{
      const r = await call('get_trade_auto_accept', {{}});
      return !!(r && r.enabled === true);
    }},
    setTradeAutoAccept: async (enabled) => {{
      if (typeof enabled !== 'boolean') throw new Error('bad-args');
      await call('set_trade_auto_accept', {{ enabled }});
    }},
  }};
}})();
"""


# Steam's store top-nav row has a fixed width with overflow:hidden, so the wide
# «Каталог игр» pill pushed the last tab («Особые разделы») under the search box.
# The pill is now icon-only; on hover the label slides out smoothly OVER the
# neighbouring tab (negative margin keeps the row layout unchanged).
STORENAV_FIT_JS = r"""
(() => {
  if (window.__sb_linux_storenav_fit) return;
  const CSS_ID = '__sb_linux_storenav_fit_css';
  if (!document.getElementById(CSS_ID)) {
    const st = document.createElement('style');
    st.id = CSS_ID;
    st.textContent = `
[data-booster-storenav-btn]{
  position:relative; z-index:1; flex:none !important; overflow:hidden; gap:0 !important;
  transition:margin-right .28s cubic-bezier(.4,0,.2,1), background-color .12s ease, box-shadow .28s ease !important;
}
[data-booster-storenav-btn] .booster-storenav-icon{ order:-1; flex:none; }
[data-booster-storenav-btn] .booster-storenav-label{
  display:inline-block; max-width:0; margin-left:0; opacity:0; overflow:hidden;
  transition:max-width .28s cubic-bezier(.4,0,.2,1), margin-left .28s cubic-bezier(.4,0,.2,1), opacity .2s ease;
}
[data-booster-storenav-btn]:hover{
  z-index:50; margin-right:calc(-1 * var(--sb-lw, 120px)) !important;
  box-shadow:0 2px 10px rgba(0,0,0,.35);
}
[data-booster-storenav-btn]:hover .booster-storenav-label{
  max-width:var(--sb-lw, 120px); margin-left:8px; opacity:1;
}`;
    (document.head || document.documentElement).appendChild(st);
  }
  // Natural label width (scrollWidth ignores max-width:0) drives both the
  // expand width and the compensating negative margin.
  const measure = (e) => {
    const b = e.target && e.target.closest && e.target.closest('[data-booster-storenav-btn]');
    if (!b) return;
    const l = b.querySelector('.booster-storenav-label');
    if (l && l.scrollWidth) b.style.setProperty('--sb-lw', l.scrollWidth + 'px');
  };
  document.addEventListener('mouseover', measure, true);
  window.__sb_linux_storenav_fit = {
    stop() {
      document.removeEventListener('mouseover', measure, true);
      document.getElementById(CSS_ID)?.remove();
    },
  };
})();
"""


class _TradeFail(Exception):
    """Trade op failure with a contract reason (http_<code>, bad_response)."""


def read_trade_auto_accept() -> bool:
    try:
        raw = json.loads((CONFIG_DIR / TRADE_AUTO_ACCEPT_FILE).read_text("utf-8"))
    except Exception:
        return False
    return isinstance(raw, dict) and raw.get("enabled") is True


def write_trade_auto_accept(enabled: bool) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
    (CONFIG_DIR / TRADE_AUTO_ACCEPT_FILE).write_text(
        json.dumps({"enabled": enabled, "changed_at": stamp}), "utf-8"
    )


def handle_bridge(op: str, args: dict, plugin_id: str | None) -> Any:
    if op in ("log", "logUserData"):
        level = (args or {}).get("level", "info")
        msg = (args or {}).get("msg", "")
        if level in ("error", "warn"):
            print(f"[sb:{level}] {plugin_id or '-'} {msg}")
        return True

    if op == "get_setup_id":
        return {"setupId": setup_id()}

    if op == "config_read":
        name = str((args or {}).get("name") or "")
        ns = plugin_id or "global"
        path = CONFIG_DIR / f"{ns}__{name}.json"
        if not path.exists():
            return {"data": None}
        try:
            return {"data": json.loads(path.read_text("utf-8"))}
        except Exception:
            return {"data": None}

    if op == "config_write":
        name = str((args or {}).get("name") or "")
        ns = plugin_id or "global"
        path = CONFIG_DIR / f"{ns}__{name}.json"
        path.write_text(json.dumps((args or {}).get("data"), ensure_ascii=False), "utf-8")
        return True

    if op == "bus.publish":
        return True

    if op == "get_store_country":
        load_identity_from_disk()
        path = DATA / "store_country.json"
        if path.exists():
            try:
                return json.loads(path.read_text("utf-8"))
            except Exception:
                pass
        if _IDENTITY.get("country"):
            return {"country": _IDENTITY["country"], "steamId": _IDENTITY.get("steamId")}
        return {}

    if op == "set_store_country":
        DATA.mkdir(parents=True, exist_ok=True)
        country = (args or {}).get("country")
        steam_id = (args or {}).get("steamId")
        (DATA / "store_country.json").write_text(
            json.dumps({"country": country, "steamId": steam_id}),
            "utf-8",
        )
        update_identity(country=country, steamId=steam_id)
        return True

    if op == "get_steam_identity":
        load_identity_from_disk()
        return {
            "steamId": _IDENTITY.get("steamId"),
            "country": _IDENTITY.get("country") or "RU",
            "accountName": _IDENTITY.get("accountName"),
        }

    if op == "net_fetch":
        return do_net_fetch(args or {})

    # Best-effort stubs for ops we don't fully implement yet
    if op in (
        "listPageTargetIds",
        "injectTabTitleOverride",
        "setNativeWindowTitle",
    ):
        return True

    print(f"[sb] unhandled op={op!r} plugin={plugin_id}")
    return True


def do_net_fetch(args: dict) -> dict:
    url = str(args.get("url") or "")
    method = str(args.get("method") or "GET").upper()
    headers = dict(args.get("headers") or {})
    body = args.get("body")
    timeout_ms = args.get("timeoutMs")
    timeout = min(9.0, (float(timeout_ms) / 1000.0) if timeout_ms else 9.0)

    try:
        parsed = urlparse(url)
    except Exception:
        raise RuntimeError("invalid url")
    if parsed.scheme != "https":
        raise RuntimeError("only https allowed")
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_NET_HOSTS:
        raise RuntimeError(f"host not allowed: {host}")

    # Drop identity headers from caller; we set our own
    for k in list(headers):
        lk = k.lower()
        if lk.startswith("x-booster") or lk in ("host", "user-agent"):
            headers.pop(k, None)
    headers.setdefault("User-Agent", f"SteamBoosterLinux/{INJECTOR_VERSION}")
    headers.setdefault("x-booster", "true")
    headers.setdefault("x-booster-injector", INJECTOR_VERSION)

    if method not in ("GET", "POST"):
        raise RuntimeError("method not allowed")

    r = HTTP.request(
        method,
        url,
        headers=headers,
        data=body if isinstance(body, str) else None,
        timeout=timeout,
        allow_redirects=False,
    )
    out_headers = {k: v for k, v in r.headers.items()}
    # Cap body size ~2MB
    text = r.text
    if len(text.encode("utf-8", errors="replace")) > 2_000_000:
        raise RuntimeError("response too large")
    return {
        "ok": 200 <= r.status_code < 300,
        "status": r.status_code,
        "headers": out_headers,
        "body": text,
    }


class TargetSession:
    def __init__(self, target: dict, role: str):
        self.id = target["id"]
        self.role = role
        self.title = target.get("title") or ""
        self.ws_url = target["webSocketDebuggerUrl"]
        self.ws: Any = None
        self._msg_id = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._injected = False
        self._task: asyncio.Task | None = None
        self._nav_reinject_task: asyncio.Task | None = None
        self._last_nav_at = 0.0

    def inject_guard_key(self) -> str:
        return f"__sb_linux_injected_{self.role}_v{INJECTOR_VERSION}"

    def _next_id(self) -> int:
        self._msg_id += 1
        return self._msg_id

    async def connect(self) -> None:
        self.ws = await ws_connect(
            self.ws_url,
            max_size=40_000_000,
            compression=None,
            open_timeout=10,
            close_timeout=3,
            ping_interval=None,
        )
        self._task = asyncio.create_task(self._reader(), name=f"cdp-{self.id[:8]}")
        await self.call("Runtime.enable")
        await self.call("Page.enable")
        # Binding must exist before framework runs
        await self.call("Runtime.addBinding", {"name": "__sb_native"})
        # Persist host mark on every document. Full SteamBooster bridge only on
        # front (steambalance.cc) — injecting it into store/community made the SPA
        # call getRateAccountData from a web session and race the main CDP pipe.
        ondoc = "window.__sb_linux_host=true;"
        if self.role in ("front", "web"):
            # A store tab can navigate to steambalance.cc (store-nav «Каталог игр»);
            # the SPA checks window.SteamBooster on first paint, before sync_targets
            # reclassifies the tab, so the hostname-gated bridge must already be here.
            ondoc += "\n" + front_bridge_ondoc_js()
        await self.call(
            "Page.addScriptToEvaluateOnNewDocument",
            {"source": ondoc},
        )

    async def close(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        if self.ws:
            try:
                await self.ws.close()
            except Exception:
                pass
        self.ws = None

    async def _reader(self) -> None:
        assert self.ws is not None
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                if "id" in msg and msg["id"] in self._pending:
                    fut = self._pending.pop(msg["id"])
                    if not fut.done():
                        fut.set_result(msg)
                    continue
                method = msg.get("method")
                if method == "Runtime.bindingCalled":
                    asyncio.create_task(self._on_binding(msg.get("params") or {}))
                elif method == "Page.frameNavigated":
                    frame = (msg.get("params") or {}).get("frame") or {}
                    # Subframes don't wipe the page world; only top-level nav does.
                    if not frame.get("parentId"):
                        self._schedule_reinject_after_nav(frame.get("url") or "")
                elif method == "Inspector.detached":
                    break
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print(f"! CDP reader {self.title}: {type(e).__name__}: {e}")

    def _schedule_reinject_after_nav(self, url: str) -> None:
        """Store/search SPA full navigations clear JS; same CDP target keeps _injected=True."""
        if self.role in ("web", "front") and url:
            host = (urlparse(url).hostname or "").lower()
            new_role = self.role
            if is_front_host(host):
                new_role = "front"
            elif host in WEB_HOSTS:
                new_role = "web"
            if new_role != self.role:
                print(f"↻ nav role {self.role}→{new_role}")
                self.role = new_role
        self._injected = False
        self._last_nav_at = time.time()
        if self._nav_reinject_task and not self._nav_reinject_task.done():
            self._nav_reinject_task.cancel()

        async def _run() -> None:
            # Let the document parse far enough for evaluate/guard to stick.
            await asyncio.sleep(0.45)
            if self.ws is None:
                return
            try:
                await self.inject()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                print(f"! reinject after nav ({self.role}/{self.title}): {e}")

        self._nav_reinject_task = asyncio.create_task(_run(), name=f"reinject-{self.id[:8]}")
        if url:
            short = url if len(url) < 100 else url[:97] + "…"
            print(f"↻ nav {self.role}: {short}")

    async def call(self, method: str, params: dict | None = None, timeout: float = 15.0) -> dict:
        assert self.ws is not None
        mid = self._next_id()
        fut: asyncio.Future = asyncio.get_event_loop().create_future()
        self._pending[mid] = fut
        await self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        try:
            msg = await asyncio.wait_for(fut, timeout=timeout)
        except Exception:
            self._pending.pop(mid, None)
            raise
        if "error" in msg:
            raise RuntimeError(f"{method}: {msg['error']}")
        return msg.get("result") or {}

    async def evaluate(self, expression: str, await_promise: bool = False, timeout: float = 30.0) -> Any:
        result = await self.call(
            "Runtime.evaluate",
            {
                "expression": expression,
                "awaitPromise": await_promise,
                "returnByValue": True,
            },
            timeout=timeout,
        )
        if result.get("exceptionDetails"):
            exc = result["exceptionDetails"]
            text = exc.get("text") or ""
            desc = ((exc.get("exception") or {}).get("description")) or ""
            raise RuntimeError(f"JS: {text} {desc}".strip())
        return (result.get("result") or {}).get("value")

    async def _on_binding(self, params: dict) -> None:
        if params.get("name") != "__sb_native":
            return
        payload = params.get("payload") or ""
        ctx_id = params.get("executionContextId")
        try:
            req = json.loads(payload)
        except Exception:
            print(f"! bad binding payload on {self.title}: {payload[:120]!r}")
            return
        op = req.get("op") or ""
        args = req.get("args") or {}
        request_id = req.get("requestId")
        plugin_id = req.get("pluginId")
        kind = req.get("kind")
        if op not in ("log",):
            print(f"[bridge] {self.role}/{self.title}: op={op} kind={kind} rid={request_id}")

        # notify — no response
        if kind == "notify" or request_id is None:
            try:
                handle_bridge(op, args, plugin_id)
            except Exception as e:
                print(f"! notify {op}: {e}")
            return

        ok = True
        result: Any = None
        error = None
        try:
            if op == "purchase_key" and _HOST is not None:
                result = await _HOST.purchase_key(args or {})
            elif op == "open_topup" and _HOST is not None:
                result = await _HOST.open_topup(args or {})
            elif op == "get_rate_account_data" and _HOST is not None:
                result = await _HOST.get_rate_account_data()
            elif op == "get_friends" and _HOST is not None:
                result = await _HOST.get_friends()
            elif op == "get_friend_data" and _HOST is not None:
                result = await _HOST.get_friend_data(args or {})
            elif op == "open_friend_chat" and _HOST is not None:
                result = await _HOST.open_friend_chat(args or {})
            elif op in TRADE_OPS and _HOST is not None:
                if self.role != "main" or plugin_id != "booster-checkout":
                    raise RuntimeError(f"{op}: forbidden")
                result = await _HOST.trades_op(op, args or {})
            elif op in ("get_trade_auto_accept", "set_trade_auto_accept") and _HOST is not None:
                if self.role not in ("front", "main"):
                    raise RuntimeError(f"{op}: forbidden")
                result = await _HOST.trade_auto_accept(op, args or {})
            elif op == "get_steam_identity" and _HOST is not None:
                await _HOST.refresh_identity()
                result = handle_bridge(op, args, plugin_id)
            else:
                result = handle_bridge(op, args, plugin_id)
        except Exception as e:
            ok = False
            error = str(e)

        if ok and op == "bus.publish" and _HOST is not None:
            try:
                await _HOST.bus_fanout(
                    (args or {}).get("topic"),
                    (args or {}).get("data"),
                    exclude_id=self.id,
                )
            except Exception as e:
                print(f"! bus.publish fanout: {e}")

        resp = {"ok": ok, "result": result}
        if not ok:
            resp = {"ok": False, "error": error or "bridge error"}
        # Resolve in page via callFunctionOn so large rate/friends payloads are
        # CDP-arguments (not a 400KB source string). Old 5s evaluate timeout →
        # SPA «мост молчит» / «только в SteamBooster».
        resolve_timeout = 60.0 if op in (
            "get_rate_account_data", "get_friends", "get_friend_data",
        ) else 5.0
        try:
            fn_expr = "window.__sb_resolve"
            params_fn: dict[str, Any] = {"expression": fn_expr, "returnByValue": False}
            if ctx_id is not None:
                params_fn["contextId"] = ctx_id
            fn_res = await self.call("Runtime.evaluate", params_fn, timeout=5.0)
            object_id = ((fn_res.get("result") or {}).get("objectId"))
            if not object_id:
                # Fallback: tiny error-only responses can still use evaluate.
                expr = f"window.__sb_resolve && window.__sb_resolve({json.dumps(request_id)}, {json.dumps(resp)});"
                params_eval: dict[str, Any] = {"expression": expr, "returnByValue": True}
                if ctx_id is not None:
                    params_eval["contextId"] = ctx_id
                await self.call("Runtime.evaluate", params_eval, timeout=resolve_timeout)
            else:
                await self.call(
                    "Runtime.callFunctionOn",
                    {
                        "objectId": object_id,
                        "functionDeclaration": "function (id, resp) { this(id, resp); }",
                        "arguments": [{"value": request_id}, {"value": resp}],
                        "returnByValue": True,
                    },
                    timeout=resolve_timeout,
                )
            if op in ("get_rate_account_data", "get_friends", "get_friend_data"):
                print(f"[bridge] resolved {op} ok={ok}")
        except Exception as e:
            print(f"! resolve {op}: {e}")

    async def inject(self) -> None:
        if self._injected:
            return
        kind = self.role
        prefix = f"window.__SB_PLUGINS_MANIFEST__ = {manifest_js(kind)};\n"
        # Versioned guard so framework/plugin upgrades re-inject on next host start
        guard_key = f"__sb_linux_injected_{kind}_v{INJECTOR_VERSION}"
        guard = f"""
        (() => {{
          const k = {json.dumps(guard_key)};
          if (window[k]) return "already";
          // drop older host marks so plugins can re-bootstrap
          for (const key of Object.keys(window)) {{
            if (key.startsWith("__sb_linux_injected_")) try {{ delete window[key]; }} catch (_) {{}}
          }}
          window[k] = true;
          return "go";
        }})()
        """
        state = await self.evaluate(guard)
        if state == "already":
            self._injected = True
            return

        print(f"→ inject {kind} title={self.title!r}")

        if kind == "front":
            # Catalogue SPA: only the native SteamBooster bridge (no store page-mods).
            await self.evaluate(front_bridge_js())
            has_sb = False
            try:
                has_sb = bool(
                    await self.evaluate(
                        "!!(window.SteamBooster && window.SteamBooster.isSteamBooster)"
                    )
                )
            except Exception:
                pass
            # If bridge wasn't ready before first paint, one reload lets addScript
            # run before the SPA. Skip reload when already present (avoids nav loops).
            if not has_sb:
                try:
                    await self.call("Page.reload", {"ignoreCache": False}, timeout=10.0)
                except Exception as e:
                    print(f"! front reload: {e}")
                for _ in range(20):
                    await asyncio.sleep(0.25)
                    try:
                        ready = await self.evaluate(
                            "document.readyState === 'complete' || document.readyState === 'interactive'"
                        )
                        if ready:
                            break
                    except Exception:
                        pass
                await self.evaluate(front_bridge_js())
                # Re-stamp versioned guard wiped by reload
                await self.evaluate(
                    f"window[{json.dumps(self.inject_guard_key())}] = true;"
                )
            self._injected = True
            print(f"✔ injected {kind} SteamBooster bridge ({self.title})")
            return

        await self.evaluate(prefix + FRAMEWORK)

        if kind == "shared":
            # Linux Steam: RegisterForCurrentUserChanges often returns falsy.
            # Push a best-effort user-snapshot so SuperNav / checkout get the login.
            # accountName = App.m_CurrentUser.strAccountName (login), NOT m_strPersonaName.
            await self.evaluate(
                f"""
                (() => {{
                  const snapKey = {json.dumps(f"__sb_linux_user_snap_v{INJECTOR_VERSION}")};
                  if (window[snapKey]) return;
                  window[snapKey] = true;
                  const secret = {json.dumps(RELAY_SECRET)};
                  const steamId64 = (sid) => {{
                    if (sid == null) return undefined;
                    if (typeof sid === 'string' || typeof sid === 'number') return String(sid);
                    try {{
                      if (typeof sid.ConvertTo64BitString === 'function') return sid.ConvertTo64BitString();
                      if (sid.m_ulSteamID != null) return String(sid.m_ulSteamID);
                    }} catch (_) {{}}
                    return undefined;
                  }};
                  const readIdentity = () => {{
                    const cu = window.App && App.m_CurrentUser;
                    const cm = window.App && App.m_cm;
                    const accountName = cu && typeof cu.strAccountName === 'string'
                      ? cu.strAccountName.trim() : '';
                    const personaName = cm && typeof cm.m_strPersonaName === 'string'
                      ? cm.m_strPersonaName.trim() : '';
                    const steamId = (cu && typeof cu.strSteamID === 'string' && cu.strSteamID.trim())
                      || steamId64(cm && cm.m_steamid)
                      || undefined;
                    return {{ accountName, personaName, steamId }};
                  }};
                  const post = () => {{
                    try {{
                      const {{ accountName, personaName, steamId }} = readIdentity();
                      // Need login for checkout; fall back to persona only if login missing.
                      const login = accountName || personaName;
                      if (!login) return false;
                      const bc = new BroadcastChannel('sb_cmd');
                      bc.postMessage({{
                        kind: 'user-snapshot',
                        snapshot: {{
                          accountName: login,
                          personaName: personaName || login,
                          steamId,
                        }},
                        __sbsec: secret,
                      }});
                      window.__sb_linux_identity = {{ accountName: login, personaName, steamId }};
                      return true;
                    }} catch (_) {{ return false; }}
                  }};
                  // Re-post for a while: main plugins subscribe after shared inject.
                  let n = 0;
                  post();
                  const id = setInterval(() => {{
                    post();
                    if (++n > 40) clearInterval(id);
                  }}, 500);
                }})();
                """
            )

        if kind == "main":
            await self.evaluate(CHECKOUT)
            await self.evaluate(RATEACCOUNT)
            await self.evaluate(ADDFUNDS)
            await self.evaluate(SKINS)
            await self.evaluate(VIRAL)
        elif kind == "web":
            await self.evaluate(ADDFUNDS)
            await self.evaluate(SKINS)
            await self.evaluate(STORENAV_FIT_JS)

        self._injected = True
        print(f"✔ injected {kind} ({self.title})")


# Set by Host.run so binding handlers can fan-out bus.publish
_HOST: "Host | None" = None


class Host:
    def __init__(self) -> None:
        self.sessions: dict[str, TargetSession] = {}
        self._trade_lock = asyncio.Lock()
        self._last_trade_notify = 0.0
        load_identity_from_disk()

    async def bus_fanout(self, topic: Any, data: Any, exclude_id: str | None = None) -> None:
        if not isinstance(topic, str) or not topic:
            return
        expr = (
            "window.__sb_bus_dispatch && window.__sb_bus_dispatch("
            f"{json.dumps(topic)}, {json.dumps(data, ensure_ascii=False)});"
        )
        for sess in list(self.sessions.values()):
            if exclude_id and sess.id == exclude_id:
                continue
            if sess.ws is None or not sess._injected:
                continue
            try:
                await sess.evaluate(expr)
            except Exception as e:
                print(f"! bus fanout → {sess.title}: {e}")

    async def refresh_identity(self) -> None:
        """Pull steamId/account login from SharedJSContext into host cache."""
        load_identity_from_disk()
        for sess in list(self.sessions.values()):
            if sess.role != "shared" or sess.ws is None:
                continue
            try:
                info = await sess.evaluate(
                    """(() => {
                      const cu = window.App && App.m_CurrentUser;
                      const cm = window.App && App.m_cm;
                      let steamId = null;
                      if (cu && typeof cu.strSteamID === 'string' && cu.strSteamID.trim()) {
                        steamId = cu.strSteamID.trim();
                      } else if (cm && cm.m_steamid != null) {
                        const sid = cm.m_steamid;
                        if (typeof sid === 'string' || typeof sid === 'number') steamId = String(sid);
                        else if (typeof sid.ConvertTo64BitString === 'function') steamId = sid.ConvertTo64BitString();
                        else if (sid.m_ulSteamID != null) steamId = String(sid.m_ulSteamID);
                      }
                      const accountName = cu && typeof cu.strAccountName === 'string'
                        ? cu.strAccountName.trim() : '';
                      const personaName = cm && typeof cm.m_strPersonaName === 'string'
                        ? cm.m_strPersonaName.trim() : '';
                      return {
                        steamId,
                        accountName: accountName || personaName || null,
                        personaName: personaName || null,
                      };
                    })()"""
                )
                if isinstance(info, dict) and info.get("steamId"):
                    update_identity(
                        steamId=info.get("steamId"),
                        accountName=info.get("accountName"),
                    )
            except Exception as e:
                print(f"! refresh_identity: {e}")
            break

    async def purchase_key(self, args: dict) -> dict:
        item_id = args.get("itemId")
        game_name = args.get("gameName")
        if not isinstance(item_id, int) or item_id <= 0:
            return {"ok": False, "error": "bad-args"}
        main = next((s for s in self.sessions.values() if s.role == "main" and s.ws and s._injected), None)
        if main is None:
            return {"ok": False, "error": "order-failed", "message": "main shell not ready"}
        gn_js = json.dumps(game_name) if isinstance(game_name, str) and game_name else "undefined"
        expr = (
            f"(async () => {{ const fn = window[{json.dumps(KEYS_PURCHASE)}]; "
            f"if (typeof fn !== 'function') return {{ ok: false, error: 'order-failed', message: 'keysPurchase missing' }}; "
            f"return await fn({int(item_id)}, {gn_js}); }})()"
        )
        try:
            result = await main.evaluate(expr, await_promise=True)
            if isinstance(result, dict):
                return result
            return {"ok": False, "error": "order-failed"}
        except Exception as e:
            return {"ok": False, "error": "order-failed", "message": str(e)}

    async def open_topup(self, args: dict) -> dict:
        amount = (args or {}).get("amount")
        if amount is not None and (not isinstance(amount, (int, float)) or not (amount >= 1)):
            return {"ok": False, "error": "bad-args"}
        main = next((s for s in self.sessions.values() if s.role == "main" and s.ws and s._injected), None)
        if main is None:
            return {"ok": False, "error": "failed", "message": "main shell not ready"}
        amt_js = "undefined" if amount is None else json.dumps(float(amount))
        expr = (
            f"(async () => {{ const fn = window[{json.dumps(TOPUP_OPEN)}]; "
            f"if (typeof fn !== 'function') return {{ ok: false, error: 'failed', message: 'topupOpen missing' }}; "
            f"return await fn({amt_js}); }})()"
        )
        try:
            result = await main.evaluate(expr, await_promise=True)
            if isinstance(result, dict):
                return result
            return {"ok": False, "error": "failed"}
        except Exception as e:
            return {"ok": False, "error": "failed", "message": str(e)}

    def _main_session(self) -> "TargetSession | None":
        return next((s for s in self.sessions.values() if s.role == "main" and s.ws and s._injected), None)

    def _shared_session(self) -> "TargetSession | None":
        return next((s for s in self.sessions.values() if s.role == "shared" and s.ws and s._injected), None)

    async def get_rate_account_data(self) -> Any:
        main = self._main_session()
        if main is None:
            raise RuntimeError("main shell not ready")
        # Collect into a window cache first (avoids one giant awaitPromise+transfer),
        # then pull the object in a second round-trip.
        collect = (
            f"(async () => {{ const fn = window[{json.dumps(RATE_ACCOUNT_DATA)}]; "
            f"if (typeof fn !== 'function') throw new Error('rateAccountData missing — reinject host'); "
            f"const p = await fn(); window.__sb_linux_rate_cache = p; "
            f"return {{ ok: true, bytes: JSON.stringify(p).length }}; }})()"
        )
        print("[rate] collecting…")
        meta = await main.evaluate(collect, await_promise=True, timeout=90.0)
        print(f"[rate] collected meta={meta!r}")
        payload = await main.evaluate("window.__sb_linux_rate_cache", await_promise=False, timeout=30.0)
        try:
            await main.evaluate("try { delete window.__sb_linux_rate_cache; } catch (_) {}", timeout=5.0)
        except Exception:
            pass
        if not isinstance(payload, dict):
            raise RuntimeError("rate payload missing after collect")
        return payload

    async def get_friends(self) -> Any:
        main = self._main_session()
        if main is None:
            raise RuntimeError("main shell not ready")
        expr = (
            f"(async () => {{ const fn = window[{json.dumps(FRIENDS_DATA)}]; "
            f"if (typeof fn !== 'function') throw new Error('friendsData missing — reinject host'); "
            f"return await fn({{ op: 'list' }}); }})()"
        )
        print("[friends] collecting…")
        result = await main.evaluate(expr, await_promise=True, timeout=90.0)
        print(f"[friends] done ready={isinstance(result, dict) and result.get('ready')}")
        return result

    async def get_friend_data(self, args: dict) -> Any:
        steam_id = (args or {}).get("steamId")
        if not isinstance(steam_id, str) or not steam_id.strip():
            raise RuntimeError("bad-args: steamId required")
        main = self._main_session()
        if main is None:
            raise RuntimeError("main shell not ready")
        expr = (
            f"(async () => {{ const fn = window[{json.dumps(FRIENDS_DATA)}]; "
            f"if (typeof fn !== 'function') throw new Error('friendsData missing — reinject host'); "
            f"return await fn({{ op: 'friend', steamId: {json.dumps(steam_id.strip())} }}); }})()"
        )
        return await main.evaluate(expr, await_promise=True, timeout=90.0)

    async def open_friend_chat(self, args: dict) -> dict:
        steam_id = (args or {}).get("steamId")
        message = (args or {}).get("message")
        if not isinstance(steam_id, str) or not steam_id.strip():
            return {"ok": False, "error": "bad-args"}
        sid = steam_id.strip()
        shared = self._shared_session()
        main = self._main_session()
        target = shared or main
        if target is None:
            return {"ok": False, "error": "steam-not-ready"}
        msg_js = json.dumps(message) if isinstance(message, str) else "null"
        expr = f"""
        (async () => {{
          const steamId = {json.dumps(sid)};
          const message = {msg_js};
          try {{
            if (message && navigator.clipboard && navigator.clipboard.writeText) {{
              try {{ await navigator.clipboard.writeText(message); }} catch (_) {{}}
            }}
          }} catch (_) {{}}
          try {{
            const fn = window.SteamClient && SteamClient.WebChat && SteamClient.WebChat.ShowFriendChatDialog;
            if (typeof fn === 'function') {{
              fn(steamId);
              return {{ ok: true }};
            }}
          }} catch (e) {{
            return {{ ok: false, error: String(e && e.message || e) }};
          }}
          return {{ ok: false, error: 'ShowFriendChatDialog missing' }};
        }})()
        """
        try:
            result = await target.evaluate(expr, await_promise=True, timeout=10.0)
            if isinstance(result, dict):
                return result
            return {"ok": False, "error": "failed"}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ---- trades (auto-accept of SteamBalance skin offers) -------------------

    async def _steam_web_session(self) -> tuple[str, str, str] | None:
        """(access_token, sessionid, raw steamLoginSecure) of steamcommunity.com, or None."""
        cookies: list[dict] = []
        main = self._main_session()
        if main is not None:
            try:
                res = await main.call(
                    "Network.getCookies", {"urls": [STEAM_COMMUNITY + "/"]}, timeout=5.0
                )
                cookies = res.get("cookies") or []
            except Exception:
                cookies = []
        if not cookies:
            try:
                info = await asyncio.to_thread(
                    lambda: HTTP.get(f"{CDP_HTTP}/json/version", timeout=2).json()
                )
                async with ws_connect(
                    info["webSocketDebuggerUrl"], max_size=40_000_000, open_timeout=5
                ) as ws:
                    await ws.send(json.dumps({"id": 1, "method": "Storage.getCookies"}))
                    async with asyncio.timeout(5.0):
                        while True:
                            msg = json.loads(await ws.recv())
                            if msg.get("id") == 1:
                                cookies = (msg.get("result") or {}).get("cookies") or []
                                break
            except Exception:
                cookies = []
        jar: dict[str, str] = {}
        for c in cookies:
            if (c.get("domain") or "").lstrip(".") != "steamcommunity.com":
                continue
            if c.get("name") in ("steamLoginSecure", "sessionid"):
                jar[c["name"]] = c.get("value") or ""
        raw_login = jar.get("steamLoginSecure") or ""
        login = unquote(raw_login)
        sessionid = jar.get("sessionid") or ""
        token = login.split("||", 1)[1] if "||" in login else ""
        if not token or not sessionid:
            return None
        return token, sessionid, raw_login

    @staticmethod
    def _offer_items(offer: dict, descriptions: list) -> list[dict]:
        names = {
            (str(d.get("classid")), str(d.get("instanceid") or "0")): d.get("market_hash_name")
            for d in descriptions or []
            if isinstance(d, dict)
        }
        out = []
        for it in offer.get("items_to_receive") or []:
            key = (str(it.get("classid")), str(it.get("instanceid") or "0"))
            out.append({
                "appid": int(it.get("appid") or 0),
                "assetid": str(it.get("assetid") or ""),
                "market_hash_name": names.get(key),
            })
        return out

    def _evaluate_offer(self, offer: dict, descriptions: list, expected: dict, strict: bool) -> str | None:
        """None if the offer may be accepted, else the skipped reason."""
        state = offer.get("trade_offer_state")
        if state == 3:
            return "already_accepted"
        if state != 2:
            return "not_active"
        if offer.get("is_our_offer"):
            return "our_offer"
        if offer.get("items_to_give"):
            return "gives_items"
        items = self._offer_items(offer, descriptions)
        if len(items) != 1:
            return "item_count"
        it = items[0]
        if it["appid"] != expected["appid"]:
            return "item_mismatch"
        name_ok = it["market_hash_name"] == expected["market_hash_name"]
        asset_ok = bool(expected["assetid"]) and it["assetid"] == expected["assetid"]
        if (name_ok and asset_ok) if strict else (name_ok or asset_ok):
            return None
        if not strict:
            print(
                f"[trades] item_mismatch offer={offer.get('tradeofferid')} "
                f"name={it['market_hash_name']!r}/{expected['market_hash_name']!r} "
                f"asset={it['assetid']}/{expected['assetid']}"
            )
        return "item_mismatch"

    @staticmethod
    def _parse_expected(raw: Any, need_assetid: bool) -> dict | None:
        if not isinstance(raw, dict):
            return None
        appid = raw.get("appid")
        name = raw.get("market_hash_name")
        assetid = raw.get("assetid")
        if not isinstance(appid, int) or isinstance(appid, bool) or appid <= 0:
            return None
        if not isinstance(name, str) or not name:
            return None
        if assetid is None and not need_assetid:
            assetid = ""
        if not isinstance(assetid, str) or (assetid and not assetid.isdigit()) or (need_assetid and not assetid):
            return None
        return {"appid": appid, "market_hash_name": name, "assetid": assetid}

    def _steam_get(self, path: str, params: dict) -> Any:
        r = HTTP.get(f"{STEAM_API}{path}", params=params, timeout=TRADE_HTTP_TIMEOUT)
        if r.status_code != 200:
            raise _TradeFail(f"http_{r.status_code}")
        try:
            return r.json()
        except ValueError:
            raise _TradeFail("bad_response")

    async def trades_op(self, op: str, args: dict) -> Any:
        if op == "trades_notify":
            return self._trades_notify(args)
        if self._trade_lock.locked():
            return {"status": "failed", "reason": "busy"}
        async with self._trade_lock:
            try:
                if op == "trades_accept":
                    return await self._trades_accept(args)
                return await self._trades_find(args)
            except _TradeFail as e:
                return {"status": "failed", "reason": str(e)}
            except requests.RequestException:
                return {"status": "failed", "reason": "network"}

    async def _trades_find(self, args: dict) -> dict:
        expected = self._parse_expected(args.get("expected"), need_assetid=True)
        if expected is None:
            raise RuntimeError("trades_find: bad-args")
        sess = await self._steam_web_session()
        if sess is None:
            return {"status": "failed", "reason": "no_session"}
        token = sess[0]
        data = await asyncio.to_thread(self._steam_get, "/IEconService/GetTradeOffers/v1/", {
            "access_token": token,
            "get_received_offers": 1,
            "active_only": 1,
            "get_descriptions": 1,
        })
        resp = data.get("response") if isinstance(data, dict) else None
        if not isinstance(resp, dict):
            return {"status": "failed", "reason": "bad_response"}
        descriptions = resp.get("descriptions") or []
        found = [
            str(o.get("tradeofferid"))
            for o in resp.get("trade_offers_received") or []
            if isinstance(o, dict) and self._evaluate_offer(o, descriptions, expected, strict=True) is None
        ]
        if not found:
            return {"status": "none"}
        if len(found) > 1:
            return {"status": "ambiguous"}
        print(f"[trades] find → {found[0]}")
        return {"status": "found", "tradeofferid": found[0]}

    async def _trades_accept(self, args: dict) -> dict:
        offer_id = args.get("tradeofferid")
        expected = self._parse_expected(args.get("expected"), need_assetid=False)
        if not isinstance(offer_id, str) or not offer_id.isdigit() or len(offer_id) > 20 or expected is None:
            raise RuntimeError("trades_accept: bad-args")
        sess = await self._steam_web_session()
        if sess is None:
            return {"status": "failed", "reason": "no_session"}
        token, sessionid, raw_login = sess
        data = await asyncio.to_thread(self._steam_get, "/IEconService/GetTradeOffer/v1/", {
            "access_token": token,
            "tradeofferid": offer_id,
            "get_descriptions": 1,
        })
        resp = data.get("response") if isinstance(data, dict) else None
        if not isinstance(resp, dict):
            return {"status": "failed", "reason": "bad_response"}
        offer = resp.get("offer")
        if not isinstance(offer, dict):
            return {"status": "skipped", "reason": "not_found"}
        reason = self._evaluate_offer(offer, resp.get("descriptions") or [], expected, strict=False)
        if reason is not None:
            print(f"[trades] accept {offer_id} → skipped:{reason}")
            return {"status": "skipped", "reason": reason}
        partner = str(STEAMID64_BASE + int(offer.get("accountid_other") or 0))

        def _post() -> requests.Response:
            return HTTP.post(
                f"{STEAM_COMMUNITY}/tradeoffer/{offer_id}/accept",
                data={
                    "sessionid": sessionid,
                    "serverid": "1",
                    "tradeofferid": offer_id,
                    "partner": partner,
                    "captcha": "",
                },
                headers={
                    "Referer": f"{STEAM_COMMUNITY}/tradeoffer/{offer_id}/",
                    "Origin": STEAM_COMMUNITY,
                    "Cookie": f"steamLoginSecure={raw_login}; sessionid={sessionid}",
                },
                timeout=TRADE_HTTP_TIMEOUT,
                allow_redirects=False,
            )

        r = await asyncio.to_thread(_post)
        try:
            body = r.json()
        except ValueError:
            body = None
        if r.status_code != 200:
            if isinstance(body, dict) and body.get("strError"):
                print(f"[trades] accept {offer_id} → steam_error http={r.status_code}")
                return {"status": "failed", "reason": "steam_error"}
            print(f"[trades] accept {offer_id} → http_{r.status_code}")
            return {"status": "failed", "reason": f"http_{r.status_code}"}
        if not isinstance(body, dict):
            return {"status": "failed", "reason": "bad_response"}
        if body.get("strError"):
            return {"status": "failed", "reason": "steam_error"}
        needs = bool(body.get("needs_mobile_confirmation") or body.get("needs_email_confirmation"))
        print(f"[trades] accept {offer_id} → accepted needs_confirmation={needs}")
        out: dict[str, Any] = {"status": "accepted"}
        if needs:
            out["needs_confirmation"] = True
        return out

    def _trades_notify(self, args: dict) -> None:
        kind = args.get("kind")
        item = args.get("item")
        if kind not in TRADE_NOTIFY_TEXT or not isinstance(item, str):
            raise RuntimeError("trades_notify: bad-args")
        item = " ".join("".join(ch for ch in item if ch.isprintable()).split())[:80]
        if not item:
            raise RuntimeError("trades_notify: bad-args")
        now = time.monotonic()
        if now - self._last_trade_notify < TRADE_NOTIFY_MIN_INTERVAL:
            raise RuntimeError("trades_notify: rate_limited")
        self._last_trade_notify = now
        text = TRADE_NOTIFY_TEXT[kind].format(item=item)
        icon = next(
            (i for i in (BASE / "icons" / "steambooster.png", BASE / "packaging" / "icons" / "steambooster.png") if i.exists()),
            None,
        )
        cmd = ["notify-send", "-a", "SteamBooster"]
        if icon is not None:
            cmd += ["-i", str(icon)]
        try:
            subprocess.Popen(cmd + ["SteamBooster", text], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            print(f"! trades_notify: {e}")
        print(f"[trades] notify {kind}")
        return None

    async def trade_auto_accept(self, op: str, args: dict) -> dict:
        if op == "get_trade_auto_accept":
            req: dict[str, Any] = {"op": "get"}
        else:
            enabled = args.get("enabled")
            if not isinstance(enabled, bool):
                raise RuntimeError("bad-args")
            req = {"op": "set", "enabled": enabled}
        main = self._main_session()
        if main is not None:
            expr = (
                f"(async () => {{ const fn = window[{json.dumps(TRADE_AUTO_ACCEPT)}]; "
                f"if (typeof fn !== 'function') return null; "
                f"return await fn({json.dumps(req)}); }})()"
            )
            res = await main.evaluate(expr, await_promise=True, timeout=15.0)
            if isinstance(res, dict) and isinstance(res.get("enabled"), bool):
                return {"enabled": res["enabled"]}
        # Main shell not up yet: same stored setting booster-checkout reads every tick.
        if req["op"] == "set":
            write_trade_auto_accept(req["enabled"])
        return {"enabled": read_trade_auto_accept()}

    async def sync_targets(self) -> None:
        targets = list_targets()
        live_ids = set()
        # Collect first, inject Shared before Main/Web so relay is up for attachPopup
        pending: list[tuple[dict, str]] = []
        for t in targets:
            tid = t["id"]
            prev = self.sessions[tid].role if tid in self.sessions else None
            role = classify(t, prev_role=prev)
            if not role or not t.get("webSocketDebuggerUrl"):
                continue
            live_ids.add(tid)
            if tid in self.sessions:
                sess = self.sessions[tid]
                if sess.ws is None:
                    pending.append((t, role))
                    self.sessions.pop(tid, None)
                    continue
                # Tab navigated store↔catalogue: reclassify and reinject
                if sess.role != role:
                    print(f"↻ role {sess.role}→{role} title={t.get('title')!r}")
                    await sess.close()
                    self.sessions.pop(tid, None)
                    pending.append((t, role))
                    continue
                sess.title = t.get("title") or sess.title
                # Re-claim CDP binding (other DevTools sessions can steal it)
                try:
                    await sess.call("Runtime.addBinding", {"name": "__sb_native"}, timeout=3.0)
                except Exception:
                    pass
                # Full document navigations (Steam search → /app/) wipe JS while the
                # CDP target id stays the same — detect missing/broken inject and repair.
                # Guard alone is not enough: dual-host races can teardown the framework
                # while leaving __sb_linux_injected_* set (no Пополнить after Steam restart).
                # Do NOT key off window.sb.ui — this build keeps the public surface on the
                # plugin scope; global sb often only exposes plugins.register.
                try:
                    if role == "front":
                        healthy = await sess.evaluate(
                            "!!(window.SteamBooster && window.SteamBooster.isSteamBooster)"
                        )
                    elif role == "shared":
                        healthy = await sess.evaluate(
                            f"!!window[{json.dumps(sess.inject_guard_key())}] && !!window.__sb_relay_started"
                        )
                    elif role == "main":
                        healthy = await sess.evaluate(
                            f"!!window[{json.dumps(sess.inject_guard_key())}] && "
                            "!!document.querySelector('[data-booster-btn], .sb-btn-deposit')"
                        )
                    else:
                        healthy = await sess.evaluate(
                            f"!!window[{json.dumps(sess.inject_guard_key())}]"
                        )
                    if not healthy:
                        print(f"↻ missing/broken inject on {role} title={sess.title!r} — reinject")
                        sess._injected = False
                        try:
                            await sess.evaluate(
                                f"""
                                (() => {{
                                  try {{ window.__sb_internal && window.__sb_internal.teardown && window.__sb_internal.teardown(); }} catch (_) {{}}
                                  try {{ delete window[{json.dumps(sess.inject_guard_key())}]; }} catch (_) {{}}
                                  for (const key of Object.keys(window)) {{
                                    if (key.startsWith("__sb_linux_injected_")) try {{ delete window[key]; }} catch (_) {{}}
                                  }}
                                }})()
                                """
                            )
                        except Exception:
                            pass
                        await sess.inject()
                except Exception as e:
                    print(f"! inject check {role}: {e}")
                continue
            pending.append((t, role))

        role_order = {"shared": 0, "main": 1, "web": 2, "front": 2}
        pending.sort(key=lambda x: role_order.get(x[1], 9))

        for t, role in pending:
            tid = t["id"]
            if tid in self.sessions and self.sessions[tid].ws is not None:
                continue
            sess = TargetSession(t, role)
            self.sessions[tid] = sess
            try:
                await sess.connect()
                await sess.inject()
                # Give Shared relay a beat to subscribe on sb_cmd before Main attachPopup
                if role == "shared":
                    await asyncio.sleep(0.4)
            except Exception as e:
                print(f"! open {t.get('title')}: {e}")
                await sess.close()
                self.sessions.pop(tid, None)

        # Drop dead
        for tid in list(self.sessions):
            if tid not in live_ids:
                await self.sessions[tid].close()
                self.sessions.pop(tid, None)

    async def run(self) -> None:
        global _HOST
        _HOST = self
        ensure_dirs()
        ensure_steam()
        print("[SteamBooster Linux Host]")
        print("SharedJSContext = relay; Steam UI = plugins; Store = addfunds.")
        print("Оставь процесс запущенным. Ctrl+C — стоп.")
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            loop.add_signal_handler(sig, stop.set)
        while not stop.is_set():
            try:
                if not cdp_up():
                    print("! CDP down — ждём Steam…")
                    for s in list(self.sessions.values()):
                        await s.close()
                    self.sessions.clear()
                    await asyncio.sleep(2)
                    if cdp_up():
                        print("✔ CDP снова up")
                    continue
                await self.sync_targets()
            except Exception as e:
                print(f"! loop: {type(e).__name__}: {e}")
            try:
                await asyncio.wait_for(stop.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                pass
        await self.shutdown()

    async def shutdown(self) -> None:
        """Roll back framework + plugins in every Steam page before exit (tray «Выйти»)."""
        print("■ stop: откат инжекта…")
        teardown = """
        (() => {
          try { window.__sb_internal && window.__sb_internal.rollbackAll && window.__sb_internal.rollbackAll(); } catch (_) {}
          try { window.__sb_internal && window.__sb_internal.teardown && window.__sb_internal.teardown(); } catch (_) {}
          try { window.__sb_relay_teardown && window.__sb_relay_teardown(); } catch (_) {}
          try { window.__sb_linux_storenav_fit && window.__sb_linux_storenav_fit.stop(); } catch (_) {}
          const sel = '[data-booster-btn],[data-booster-storenav-btn],[data-sb],[id^="__sb_"],[id^="booster-"],'
            + '.booster-tooltip,style[id^="__sb_"],style[id^="sb-mi-style-"],style[id^="booster-"]';
          for (const el of document.querySelectorAll(sel)) {
            try { el.remove(); } catch (_) {}
          }
          for (const key of Object.getOwnPropertyNames(window)) {
            if (/^(__sb|__SB|SteamBooster$|sb$)/.test(key)) try { delete window[key]; } catch (_) {}
          }
          return true;
        })()
        """

        async def _one(sess: "TargetSession") -> None:
            if sess.ws is None:
                return
            try:
                await sess.evaluate(teardown, timeout=3.0)
                await sess.call("Runtime.removeBinding", {"name": "__sb_native"}, timeout=2.0)
            except Exception as e:
                print(f"! stop {sess.role}/{sess.title}: {e}")
            await sess.close()

        known = set(self.sessions)
        await asyncio.gather(*(_one(s) for s in list(self.sessions.values())))
        self.sessions.clear()

        # Menus / popups the host never attached to (relay menu items, checkout popup).
        async def _untracked(t: dict) -> None:
            try:
                async with ws_connect(t["webSocketDebuggerUrl"], max_size=40_000_000, open_timeout=3) as ws:
                    await ws.send(json.dumps({
                        "id": 1, "method": "Runtime.evaluate",
                        "params": {"expression": teardown, "returnByValue": True},
                    }))
                    async with asyncio.timeout(3.0):
                        while json.loads(await ws.recv()).get("id") != 1:
                            pass
            except Exception:
                pass

        try:
            extra = [
                t for t in await asyncio.to_thread(list_targets)
                if t.get("type") == "page" and t.get("webSocketDebuggerUrl") and t["id"] not in known
            ]
            await asyncio.gather(*(_untracked(t) for t in extra))
        except Exception as e:
            print(f"! stop untracked: {e}")
        print("■ stop: готово")


def main() -> None:
    asyncio.run(Host().run())
    print("Остановлено.")


if __name__ == "__main__":
    main()
