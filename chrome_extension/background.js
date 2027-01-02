"use strict";

const BRIDGE_URL = "ws://127.0.0.1:17373";
const KEEPALIVE_ALARM = "mivi-bridge-keepalive";
const HEARTBEAT_MS = 20000;
const SECRET_STORAGE_KEY = "mivi_bridge_secret";
const MAX_RETRY_MS = 15000;

let socket = null;
let activeSocketId = 0;
let authenticated = false;
let retryDelayMs = 1500;
let reconnectTimer = null;
let heartbeatTimer = null;

function stopHeartbeat() {
  if (heartbeatTimer !== null) {
    clearInterval(heartbeatTimer);
    heartbeatTimer = null;
  }
}

function startHeartbeat(ws, myId) {
  stopHeartbeat();
  heartbeatTimer = setInterval(() => {
    if (myId !== activeSocketId || !authenticated || !ws || ws.readyState !== WebSocket.OPEN) {
      stopHeartbeat();
      return;
    }
    sendJson(ws, { type: "ping" });
  }, HEARTBEAT_MS);
}

function bytesToHex(buffer) {
  return Array.from(new Uint8Array(buffer))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

function randomHex(byteCount) {
  const bytes = new Uint8Array(byteCount);
  crypto.getRandomValues(bytes);
  return bytesToHex(bytes);
}

function timingSafeEqualHex(a, b) {
  const left = String(a || "").toLowerCase();
  const right = String(b || "").toLowerCase();
  if (!left || left.length !== right.length) {
    return false;
  }
  let diff = 0;
  for (let i = 0; i < left.length; i += 1) {
    diff |= left.charCodeAt(i) ^ right.charCodeAt(i);
  }
  return diff === 0;
}

async function hmacSha256Hex(secret, message) {
  const enc = new TextEncoder();
  const key = await crypto.subtle.importKey(
    "raw",
    enc.encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"]
  );
  const sig = await crypto.subtle.sign("HMAC", key, enc.encode(message));
  return bytesToHex(sig);
}

function loadStoredSecret() {
  return new Promise((resolve) => {
    if (!chrome.storage || !chrome.storage.local) {
      resolve("");
      return;
    }
    chrome.storage.local.get([SECRET_STORAGE_KEY], (items) => {
      resolve(String((items && items[SECRET_STORAGE_KEY]) || "").trim());
    });
  });
}

function isHttpUrl(url) {
  try {
    const parsed = new URL(url);
    return parsed.protocol === "http:" || parsed.protocol === "https:";
  } catch {
    return false;
  }
}

function sendJson(ws, payload) {
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify(payload));
  }
}

function ensureAlarm() {
  chrome.alarms.get(KEEPALIVE_ALARM, (existing) => {
    if (!existing) {
      chrome.alarms.create(KEEPALIVE_ALARM, { periodInMinutes: 0.5 });
    }
  });
}

function scheduleReconnect() {
  if (reconnectTimer !== null) {
    return;
  }
  const delay = retryDelayMs;
  retryDelayMs = Math.min(MAX_RETRY_MS, Math.round(retryDelayMs * 1.5));
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    connect();
  }, delay);
}

async function connect(forceReconnect = false) {
  if (
    !forceReconnect &&
    socket &&
    (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)
  ) {
    return;
  }
  const secret = await loadStoredSecret();
  if (!secret || secret.length < 32) {
    return;
  }
  if (forceReconnect && socket) {
    const stale = socket;
    activeSocketId += 1;
    socket = null;
    authenticated = false;
    stopHeartbeat();
    try {
      stale.close();
    } catch {
      // Ignore close errors.
    }
  }

  let ws;
  try {
    ws = new WebSocket(BRIDGE_URL);
  } catch {
    scheduleReconnect();
    return;
  }
  const myId = (activeSocketId += 1);
  let myAuth = false;
  let pendingClientNonce = "";
  let pendingServerNonce = "";
  socket = ws;
  authenticated = false;

  ws.onopen = () => {
    if (myId !== activeSocketId) {
      return;
    }
    retryDelayMs = 1500;
  };

  ws.onmessage = async (event) => {
    if (myId !== activeSocketId) {
      return;
    }
    let msg;
    try {
      msg = JSON.parse(event.data);
    } catch {
      return;
    }
    if (!msg || typeof msg !== "object") {
      return;
    }
    if (!myAuth) {
      if (msg.type === "auth_challenge" && msg.server_nonce) {
        pendingServerNonce = String(msg.server_nonce);
        pendingClientNonce = randomHex(16);
        try {
          const clientProof = await hmacSha256Hex(
            secret,
            `client:${pendingServerNonce}:${pendingClientNonce}`
          );
          if (myId !== activeSocketId) {
            return;
          }
          sendJson(ws, {
            type: "auth_response",
            client_nonce: pendingClientNonce,
            client_proof: clientProof,
          });
        } catch {
          try {
            ws.close();
          } catch {
            // Ignore.
          }
        }
        return;
      }
      if (msg.type === "auth_ok" && msg.server_proof && pendingClientNonce && pendingServerNonce) {
        try {
          const expectedServerProof = await hmacSha256Hex(
            secret,
            `server:${pendingClientNonce}:${pendingServerNonce}`
          );
          if (myId !== activeSocketId) {
            return;
          }
          if (!timingSafeEqualHex(expectedServerProof, msg.server_proof)) {
            ws.close();
            return;
          }
          myAuth = true;
          authenticated = true;
          startHeartbeat(ws, myId);
        } catch {
          try {
            ws.close();
          } catch {
            // Ignore.
          }
        }
        return;
      }
      if (msg.type === "auth_failed") {
        try {
          ws.close();
        } catch {
          // Ignore.
        }
      }
      return;
    }
    if (msg.type === "ping") {
      sendJson(ws, { type: "pong" });
      return;
    }
    if (msg.type === "pong") {
      return;
    }
    if (typeof msg.id === "undefined" || !msg.method) {
      return;
    }
    try {
      const result = await handleRpc(msg.method, msg.params || {});
      if (myId === activeSocketId) {
        sendJson(ws, { id: msg.id, ok: true, result });
      }
    } catch (err) {
      if (myId === activeSocketId) {
        sendJson(ws, {
          id: msg.id,
          ok: false,
          error: err && err.message ? err.message : String(err),
        });
      }
    }
  };

  ws.onclose = () => {
    if (myId !== activeSocketId) {
      return;
    }
    stopHeartbeat();
    socket = null;
    authenticated = false;
    scheduleReconnect();
  };

  ws.onerror = () => {
    if (myId !== activeSocketId) {
      return;
    }
    try {
      ws.close();
    } catch {
      // Ignore close errors.
    }
  };
}

async function listTabs() {
  const tabs = await chrome.tabs.query({});
  return tabs.map((tab) => ({
    id: tab.id,
    title: tab.title || "",
    url: tab.url || "",
    active: Boolean(tab.active),
    windowId: tab.windowId,
  }));
}

async function resolveTab(params) {
  const tabs = await listTabs();
  if (typeof params.id === "number") {
    const exact = tabs.find((t) => t.id === params.id);
    if (!exact) {
      return { ok: false, reason: `Tab id ${params.id} not found.` };
    }
    return { ok: true, tab: exact };
  }
  const needle = String(params.target || params.title || "").trim().toLowerCase();
  if (!needle) {
    return { ok: false, reason: "Missing tab id or title/URL target." };
  }
  const matches = tabs.filter(
    (t) =>
      (t.title && t.title.toLowerCase().includes(needle)) ||
      (t.url && t.url.toLowerCase().includes(needle))
  );
  if (matches.length === 1) {
    return { ok: true, tab: matches[0] };
  }
  if (matches.length === 0) {
    return { ok: false, reason: `No Chrome tab matching '${needle}'.` };
  }
  const listed = matches
    .slice(0, 5)
    .map((t) => t.title || t.url || `tab ${t.id}`)
    .join(", ");
  return {
    ok: false,
    reason: `Multiple Chrome tabs match '${needle}': ${listed}`,
    matches: matches.slice(0, 5).map((t) => ({ id: t.id, title: t.title, url: t.url })),
  };
}

async function sendToTab(tabId, message) {
  try {
    return await chrome.tabs.sendMessage(tabId, message);
  } catch (err) {
    const errMsg = String((err && err.message) || err || "");
    const missingReceiver =
      errMsg.includes("Receiving end does not exist") ||
      errMsg.includes("Could not establish connection");
    if (!missingReceiver) {
      throw err;
    }
    await chrome.scripting.executeScript({
      target: { tabId },
      files: ["content.js"],
    });
    return await chrome.tabs.sendMessage(tabId, message);
  }
}

function normalizeWindowTitle(title) {
  return String(title || "")
    .trim()
    .toLowerCase()
    .replace(/\s*[-–—]\s*(google chrome|microsoft edge)\s*$/i, "")
    .trim();
}

async function getActiveTab(foregroundTitle = "") {
  const windowTypes = ["normal", "app", "popup"];
  const needle = normalizeWindowTitle(foregroundTitle);

  if (needle && chrome.windows && typeof chrome.windows.getAll === "function") {
    try {
      const wins = await chrome.windows.getAll({ populate: true, windowTypes });
      const allTabs = [];
      for (const w of wins || []) {
        for (const t of (w && w.tabs) || []) {
          if (t && typeof t.id === "number") {
            allTabs.push(t);
          }
        }
      }
      const activeFirst = [
        ...allTabs.filter((t) => t.active),
        ...allTabs.filter((t) => !t.active),
      ];
      const exact = activeFirst.find((t) => normalizeWindowTitle(t.title) === needle);
      if (exact) return exact;
      const partial = activeFirst.find((t) => {
        const tn = normalizeWindowTitle(t.title);
        return tn && (tn.includes(needle) || needle.includes(tn));
      });
      if (partial) return partial;
    } catch {
      // Fall through to getLastFocused.
    }
  }

  if (chrome.windows && typeof chrome.windows.getLastFocused === "function") {
    try {
      const win = await chrome.windows.getLastFocused({ populate: true, windowTypes });
      const winTabs = (win && win.tabs) || [];
      const activeTab = winTabs.find((t) => t && t.active && typeof t.id === "number");
      if (activeTab) return activeTab;
      const firstTab = winTabs.find((t) => t && typeof t.id === "number");
      if (firstTab) return firstTab;
    } catch {
      // Fall through to tabs.query.
    }
  }

  const tabs = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  if (!tabs.length || typeof tabs[0].id !== "number") {
    throw new Error("No active Chrome tab found.");
  }
  return tabs[0];
}

async function handleRpc(method, params) {
  if (method === "list_tabs") {
    return await listTabs();
  }
  if (method === "switch_tab") {
    const resolved = await resolveTab(params);
    if (!resolved.ok) {
      return resolved;
    }
    const tab = resolved.tab;
    await chrome.tabs.update(tab.id, { active: true });
    if (typeof tab.windowId === "number") {
      await chrome.windows.update(tab.windowId, { focused: true });
    }
    const after = await chrome.tabs.get(tab.id);
    if (!after || !after.active) {
      return { ok: false, reason: `Could not verify tab switch to '${tab.title}'.` };
    }
    return { id: after.id, title: after.title || tab.title, url: after.url || tab.url, verified: true };
  }
  if (method === "close_all_tabs") {
    let winTabs = [];
    if (chrome.windows && typeof chrome.windows.getLastFocused === "function") {
      try {
        const win = await chrome.windows.getLastFocused({
          populate: true,
          windowTypes: ["normal", "app", "popup"],
        });
        winTabs = (win && win.tabs) || [];
      } catch {
        winTabs = [];
      }
    }
    if (!winTabs.length) {
      const active = await getActiveTab(params.foreground_title || "");
      const all = await chrome.tabs.query({ windowId: active.windowId });
      winTabs = all || [];
    }
    const ids = winTabs.map((t) => t && t.id).filter((id) => typeof id === "number");
    if (!ids.length) {
      return { ok: false, reason: "No open tabs found in active Chrome window." };
    }
    await chrome.tabs.remove(ids);
    return { ok: true, closed: ids.length, verified: true };
  }
  if (method === "close_tab") {
    let tab;
    if (params.current === true) {
      tab = await getActiveTab(params.foreground_title || "");
    } else {
      const resolved = await resolveTab(params);
      if (!resolved.ok) {
        return resolved;
      }
      tab = resolved.tab;
    }
    await chrome.tabs.remove(tab.id);
    const remaining = await chrome.tabs.query({});
    if (remaining.some((t) => t.id === tab.id)) {
      return { ok: false, reason: `Tab '${tab.title}' remained open after close request.` };
    }
    return { ok: true, id: tab.id, title: tab.title, url: tab.url, verified: true };
  }
  if (method === "new_tab") {
    const rawUrl = String(params.url || "").trim();
    const createProps = {};
    if (rawUrl) {
      if (!isHttpUrl(rawUrl)) {
        throw new Error("Only http:// and https:// URLs are allowed.");
      }
      createProps.url = rawUrl;
    }
    const created = await chrome.tabs.create(createProps);
    const after = typeof created.id === "number" ? await chrome.tabs.get(created.id) : created;
    const actualUrl = String((after && (after.url || after.pendingUrl)) || rawUrl);
    if (!after || typeof after.id !== "number") {
      throw new Error("Chrome did not confirm creation of the new tab.");
    }
    return { id: after.id, title: after.title || "", url: actualUrl, verified: true };
  }
  if (method === "list_profiles") {
    const wins = await chrome.windows.getAll({ populate: false });
    return {
      ok: true,
      verified: true,
      profiles: [],
      windowCount: wins.length,
      note: "Chrome MV3 cannot enumerate OS profile directories; Python reads Local State for full profile list.",
    };
  }
  if (method === "switch_chrome_profile") {
    const profile = String(params.profile || "").trim();
    if (!profile) {
      throw new Error("Missing profile name.");
    }
    throw new Error(
      `Direct OS profile switching to '${profile}' must be launched via Chrome --profile-directory on the host.`
    );
  }
  if (method === "play_youtube_index") {
    let tab;
    if (params.id) {
      tab = { id: params.id };
    } else {
      const target = String(params.target || "youtube.com").trim();
      const resolved = await resolveTab({ target });
      if (!resolved.ok) {
        return resolved;
      }
      tab = resolved.tab;
      await chrome.tabs.update(tab.id, { active: true });
      if (typeof tab.windowId === "number") {
        await chrome.windows.update(tab.windowId, { focused: true });
      }
    }
    const res = await sendToTab(tab.id, {
      action: "play_youtube_index",
      index: Number(params.index),
    });
    if (!res || !res.ok || !res.verified) {
      return { ok: false, verified: false, reason: (res && (res.reason || res.error)) || "YouTube playback could not be verified." };
    }
    return res;
  }
  if (method === "youtube_control") {
    let tab = null;
    if (params.id) {
      tab = { id: params.id };
    } else {
      const active = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
      if (active.length && String(active[0].url || "").toLowerCase().includes("youtube.com")) {
        tab = active[0];
      } else {
        const allTabs = await listTabs();
        tab =
          allTabs.find((t) => String(t.url || "").toLowerCase().includes("youtube.com/watch")) ||
          allTabs.find((t) => String(t.url || "").toLowerCase().includes("youtube.com")) ||
          null;
        if (!tab) {
          throw new Error("No YouTube tab is open.");
        }
        if (params.focus !== false) {
          await chrome.tabs.update(tab.id, { active: true });
          if (typeof tab.windowId === "number") {
            await chrome.windows.update(tab.windowId, { focused: true });
          }
          await new Promise((r) => setTimeout(r, 120));
        }
      }
    }
    const res = await sendToTab(tab.id, {
      action: "youtube_control",
      controlAction: String(params.action || "").trim().toLowerCase(),
      value: typeof params.value === "undefined" ? null : params.value,
    });
    if (!res || !res.ok) {
      throw new Error((res && (res.reason || res.error)) || "YouTube control failed.");
    }
    return res;
  }
  if (method === "click_dom_target") {
    let tab;
    if (params.id) {
      tab = { id: params.id };
    } else if (params.tab_target) {
      const resolved = await resolveTab({ target: params.tab_target });
      if (!resolved.ok) {
        return resolved;
      }
      tab = resolved.tab;
    } else {
      tab = await getActiveTab();
    }
    const res = await sendToTab(tab.id, {
      action: "click_dom_target",
      target: params.target || null,
      index: params.index ?? null,
    });
    if (!res || !res.ok) {
      return { ok: false, reason: (res && (res.reason || res.error)) || "DOM target not found." };
    }
    return res;
  }
  if (method === "focus_input" || method === "type_in_page") {
    let tab;
    if (params.id) {
      tab = { id: params.id };
    } else if (params.target) {
      const resolved = await resolveTab({ target: params.target });
      if (!resolved.ok) {
        return resolved;
      }
      tab = resolved.tab;
      await chrome.tabs.update(tab.id, { active: true });
      if (typeof tab.windowId === "number") {
        await chrome.windows.update(tab.windowId, { focused: true });
      }
      await new Promise((r) => setTimeout(r, 150));
    } else {
      tab = await getActiveTab(params.foreground_title || "");
    }
    const payload =
      method === "focus_input"
        ? { action: "focus_input", target: params.target || "" }
        : {
            action: "type_in_page",
            text: String(params.text || ""),
            pressEnter: Boolean(params.press_enter),
            target: params.target || "",
          };
    const res = await sendToTab(tab.id, payload);
    if (!res || !res.ok) {
      return { ok: false, reason: (res && (res.reason || res.error)) || "Could not interact with page input box." };
    }
    return res;
  }
  if (method === "get_page_summary_text") {
    let tab;
    if (params.id) {
      tab = { id: params.id };
    } else if (params.target) {
      const resolved = await resolveTab({ target: params.target });
      if (!resolved.ok) {
        return resolved;
      }
      tab = resolved.tab;
    } else {
      tab = await getActiveTab();
    }
    const res = await sendToTab(tab.id, {
      action: "get_page_summary_text",
      maxChars: Number(params.max_chars || 4000),
    });
    if (!res || !res.ok) {
      return { ok: false, reason: (res && (res.reason || res.error)) || "Couldn't read page text." };
    }
    return res;
  }
  if (method === "show_dom_numbers") {
    let tab;
    if (params.id) {
      tab = await chrome.tabs.get(params.id);
    } else {
      tab = await getActiveTab(params.foreground_title || "");
    }
    if (!tab || !isHttpUrl(tab.url || "")) {
      return { ok: false, reason: "Active Chrome tab is not an http(s) webpage.", url: (tab && tab.url) || "" };
    }
    const res = await sendToTab(tab.id, {
      action: "show_dom_numbers",
      limit: Number(params.limit || 40),
    });
    if (!res || !res.ok) {
      return { ok: false, reason: (res && (res.reason || res.error)) || "Could not number DOM elements." };
    }
    return { ...res, tabId: tab.id, url: tab.url || "" };
  }
  if (method === "click_dom_number") {
    let tab;
    if (params.id) {
      tab = { id: params.id };
    } else {
      tab = await getActiveTab(params.foreground_title || "");
    }
    const res = await sendToTab(tab.id, {
      action: "click_dom_number",
      index: Number(params.index),
    });
    if (!res || !res.ok) {
      return { ok: false, verified: false, reason: (res && (res.reason || res.error)) || "DOM number not found." };
    }
    return res;
  }
  if (method === "hide_dom_numbers") {
    let tab;
    if (params.id) {
      try {
        tab = await chrome.tabs.get(params.id);
      } catch {
        return { ok: true, hidden: true };
      }
    } else {
      try {
        tab = await getActiveTab(params.foreground_title || "");
      } catch {
        return { ok: true, hidden: true };
      }
    }
    if (!tab || !isHttpUrl(tab.url || "")) {
      return { ok: true, hidden: true };
    }
    try {
      const res = await sendToTab(tab.id, { action: "hide_dom_numbers" });
      return res || { ok: true, hidden: true };
    } catch {
      return { ok: true, hidden: true };
    }
  }
  if (method === "auto_scroll_start") {
    let tab;
    if (params.id) {
      tab = await chrome.tabs.get(params.id);
    } else {
      tab = await getActiveTab();
    }
    if (!tab || !isHttpUrl(tab.url || "")) {
      return { ok: false, verified: false, reason: "Active Chrome tab is not an http(s) webpage." };
    }
    const res = await sendToTab(tab.id, {
      action: "auto_scroll_start",
      direction: params.direction === "up" ? "up" : "down",
      px_per_sec: Number(params.px_per_sec || 55),
    });
    if (!res || !res.ok) {
      return {
        ok: false,
        verified: false,
        reason: (res && (res.reason || res.error)) || "Could not start auto-scroll in tab.",
      };
    }
    return { ...res, tabId: tab.id, url: tab.url || "" };
  }
  if (method === "auto_scroll_update") {
    let tab;
    if (params.id) {
      tab = await chrome.tabs.get(params.id);
    } else {
      tab = await getActiveTab();
    }
    if (!tab || !isHttpUrl(tab.url || "")) {
      return { ok: false, verified: false, reason: "Active Chrome tab is not an http(s) webpage." };
    }
    const res = await sendToTab(tab.id, {
      action: "auto_scroll_update",
      direction: params.direction,
      px_per_sec: params.px_per_sec,
      paused: params.paused,
    });
    if (!res || !res.ok) {
      return {
        ok: false,
        verified: false,
        reason: (res && (res.reason || res.error)) || "Could not update auto-scroll in tab.",
      };
    }
    return res;
  }
  if (method === "auto_scroll_stop") {
    let tab;
    if (params.id) {
      try {
        tab = await chrome.tabs.get(params.id);
      } catch {
        return { ok: true, verified: true };
      }
    } else {
      try {
        tab = await getActiveTab();
      } catch {
        return { ok: true, verified: true };
      }
    }
    if (!tab || !isHttpUrl(tab.url || "")) {
      return { ok: true, verified: true };
    }
    try {
      const res = await sendToTab(tab.id, { action: "auto_scroll_stop" });
      return res || { ok: true, verified: true };
    } catch {
      return { ok: true, verified: true };
    }
  }
  throw new Error(`Unsupported method: ${method}`);
}

chrome.runtime.onInstalled.addListener(() => {
  ensureAlarm();
  connect();
});

chrome.runtime.onStartup.addListener(() => {
  ensureAlarm();
  connect();
});

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === KEEPALIVE_ALARM) {
    if (socket && socket.readyState === WebSocket.OPEN && authenticated) {
      sendJson(socket, { type: "ping" });
    } else {
      connect();
    }
  }
});

if (chrome.runtime.onMessage && chrome.runtime.onMessage.addListener) {
  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (message && message.type === "mivi_secret_updated") {
      retryDelayMs = 1500;
      connect(true);
      sendResponse({ ok: true, connected: Boolean(authenticated) });
      return true;
    }
    return false;
  });
}

ensureAlarm();
connect();
