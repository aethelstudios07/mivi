"use strict";

const BRIDGE_URL = "ws://127.0.0.1:17373";
const KEEPALIVE_ALARM = "mivi-bridge-keepalive";
const MAX_RETRY_MS = 15000;

let socket = null;
let retryDelayMs = 1500;
let reconnectTimer = null;

function isHttpUrl(url) {
  try {
    const parsed = new URL(url);
    return parsed.protocol === "http:" || parsed.protocol === "https:";
  } catch {
    return false;
  }
}

function sendJson(payload) {
  if (socket && socket.readyState === WebSocket.OPEN) {
    socket.send(JSON.stringify(payload));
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

function connect() {
  if (socket && (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)) {
    return;
  }
  try {
    socket = new WebSocket(BRIDGE_URL);
  } catch {
    scheduleReconnect();
    return;
  }

  socket.onopen = () => {
    retryDelayMs = 1500;
    sendJson({ type: "hello", client: "mivi-chrome-bridge", version: "1.0.0" });
  };

  socket.onmessage = async (event) => {
    let msg;
    try {
      msg = JSON.parse(event.data);
    } catch {
      return;
    }
    if (!msg || typeof msg.id === "undefined" || !msg.method) {
      return;
    }
    try {
      const result = await handleRpc(msg.method, msg.params || {});
      sendJson({ id: msg.id, ok: true, result });
    } catch (err) {
      sendJson({
        id: msg.id,
        ok: false,
        error: err && err.message ? err.message : String(err),
      });
    }
  };

  socket.onclose = () => {
    socket = null;
    scheduleReconnect();
  };

  socket.onerror = () => {
    try {
      socket.close();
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
      throw new Error(`Tab id ${params.id} not found.`);
    }
    return exact;
  }
  const needle = String(params.target || params.title || "").trim().toLowerCase();
  if (!needle) {
    throw new Error("Missing tab id or title/URL target.");
  }
  const matches = tabs.filter(
    (t) =>
      (t.title && t.title.toLowerCase().includes(needle)) ||
      (t.url && t.url.toLowerCase().includes(needle))
  );
  if (matches.length === 1) {
    return matches[0];
  }
  if (matches.length === 0) {
    throw new Error(`No Chrome tab matching '${needle}'.`);
  }
  const activeMatch = matches.find((t) => t.active);
  if (activeMatch) {
    return activeMatch;
  }
  // Prefer shortest title match as mild disambiguation before failing.
  const exactTitle = matches.filter((t) => t.title.toLowerCase() === needle);
  if (exactTitle.length === 1) {
    return exactTitle[0];
  }
  throw new Error(
    `Multiple Chrome tabs match '${needle}': ${matches
      .slice(0, 3)
      .map((t) => t.title)
      .join(", ")}`
  );
}

async function sendToTab(tabId, message) {
  try {
    return await chrome.tabs.sendMessage(tabId, message);
  } catch {
    await chrome.scripting.executeScript({
      target: { tabId },
      files: ["content.js"],
    });
    return await chrome.tabs.sendMessage(tabId, message);
  }
}

async function getActiveTab() {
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
    const tab = await resolveTab(params);
    await chrome.tabs.update(tab.id, { active: true });
    if (typeof tab.windowId === "number") {
      await chrome.windows.update(tab.windowId, { focused: true });
    }
    return { id: tab.id, title: tab.title, url: tab.url };
  }
  if (method === "close_tab") {
    const tab = await resolveTab(params);
    await chrome.tabs.remove(tab.id);
    return { id: tab.id, title: tab.title, url: tab.url };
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
    return { id: created.id, title: created.title || "", url: created.url || rawUrl };
  }
  if (method === "click_dom_target") {
    const tab = params.id ? { id: params.id } : await getActiveTab();
    const res = await sendToTab(tab.id, {
      action: "click_dom_target",
      target: params.target || null,
      index: params.index ?? null,
    });
    if (!res || !res.ok) {
      throw new Error((res && res.error) || "DOM target not found.");
    }
    return res;
  }
  if (method === "focus_input" || method === "type_in_page") {
    let tab;
    if (params.id) {
      tab = { id: params.id };
    } else if (params.target) {
      try {
        tab = await resolveTab({ target: params.target });
        await chrome.tabs.update(tab.id, { active: true });
        if (typeof tab.windowId === "number") {
          await chrome.windows.update(tab.windowId, { focused: true });
        }
        await new Promise((r) => setTimeout(r, 150));
      } catch {
        tab = await getActiveTab();
      }
    } else {
      tab = await getActiveTab();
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
      throw new Error((res && res.error) || "Could not interact with page input box.");
    }
    return res;
  }
  if (method === "get_page_summary_text") {
    const tab = params.id ? { id: params.id } : await getActiveTab();
    const res = await sendToTab(tab.id, {
      action: "get_page_summary_text",
      maxChars: Number(params.max_chars || 4000),
    });
    if (!res || !res.ok) {
      throw new Error((res && res.error) || "Couldn't read page text.");
    }
    return res;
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
    connect();
  }
});

ensureAlarm();
connect();
