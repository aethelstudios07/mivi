"use strict";

const SECRET_STORAGE_KEY = "mivi_bridge_secret";
const secretInput = document.getElementById("secretInput");
const saveBtn = document.getElementById("saveBtn");
const clearBtn = document.getElementById("clearBtn");
const statusEl = document.getElementById("status");

function setStatus(text, kind) {
  statusEl.textContent = text;
  statusEl.className = kind || "";
}

function refreshStatus() {
  chrome.storage.local.get([SECRET_STORAGE_KEY], (items) => {
    const val = String((items && items[SECRET_STORAGE_KEY]) || "").trim();
    if (val.length >= 32) {
      setStatus("Pairing secret saved. Extension auto-authenticates on restart.", "ok");
    } else {
      setStatus("Not paired yet.", "");
    }
  });
}

saveBtn.addEventListener("click", () => {
  const secret = String(secretInput.value || "").trim();
  if (secret.length < 32) {
    setStatus("Secret must be at least 32 characters.", "err");
    return;
  }
  chrome.storage.local.set({ [SECRET_STORAGE_KEY]: secret }, () => {
    secretInput.value = "";
    chrome.runtime.sendMessage({ type: "mivi_secret_updated" }, () => {
      setStatus("Pairing secret saved and reconnect triggered.", "ok");
    });
  });
});

clearBtn.addEventListener("click", () => {
  chrome.storage.local.remove([SECRET_STORAGE_KEY], () => {
    secretInput.value = "";
    chrome.runtime.sendMessage({ type: "mivi_secret_updated" }, () => {
      setStatus("Pairing secret cleared.", "");
    });
  });
});

refreshStatus();
