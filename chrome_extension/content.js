"use strict";

(() => {
  if (window.__miviBridgeInstalled) {
    return;
  }
  window.__miviBridgeInstalled = true;

  function isVisible(el) {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return false;
    const style = window.getComputedStyle(el);
    return style.visibility !== "hidden" && style.display !== "none" && style.opacity !== "0";
  }

  function elementLabel(el) {
    return (
      (el.getAttribute && (el.getAttribute("aria-label") || el.getAttribute("placeholder") || el.getAttribute("data-placeholder"))) ||
      el.innerText ||
      el.textContent ||
      el.value ||
      el.title ||
      ""
    )
      .replace(/\s+/g, " ")
      .trim();
  }

  function isSensitiveInput(el) {
    const type = String((el.getAttribute && el.getAttribute("type")) || "").toLowerCase();
    if (type === "password") return true;
    const meta = [
      el.getAttribute && el.getAttribute("name"),
      el.getAttribute && el.getAttribute("id"),
      el.getAttribute && el.getAttribute("aria-label"),
      el.getAttribute && el.getAttribute("placeholder"),
    ]
      .filter(Boolean)
      .join(" ");
    return /\b(?:password|passwd|passcode|otp|2fa|cvv|cvc|card number)\b/i.test(meta);
  }

  function findPromptInput(targetHint) {
    const host = String(location.hostname || "").toLowerCase();
    const hint = String(targetHint || "").toLowerCase();

    // Prioritize known main chat composers on Gemini and ChatGPT.
    const prioritySelectors = [];
    if (host.includes("gemini.google") || hint.includes("gemini")) {
      prioritySelectors.push(
        'rich-textarea [contenteditable="true"]',
        'div.ql-editor[contenteditable="true"]',
        '[contenteditable="true"][aria-label*="prompt" i]',
        '[contenteditable="true"][aria-label*="gemini" i]',
        '[contenteditable="true"][data-placeholder*="gemini" i]'
      );
    }
    if (host.includes("chatgpt.com") || host.includes("openai.com") || hint.includes("chatgpt") || hint.includes("codex")) {
      prioritySelectors.push(
        '#prompt-textarea[contenteditable="true"]',
        'textarea#prompt-textarea',
        '#prompt-textarea',
        'textarea[placeholder*="message" i]',
        '[contenteditable="true"][data-placeholder*="message" i]'
      );
    }

    for (const sel of prioritySelectors) {
      const matches = Array.from(document.querySelectorAll(sel)).filter(
        (el) => isVisible(el) && !el.disabled && !el.readOnly && !isSensitiveInput(el)
      );
      if (matches.length > 0) {
        return matches[0];
      }
    }

    // Fallback: score all visible editable inputs, preferring large bottom-anchored composers.
    const generic = Array.from(
      document.querySelectorAll(
        '[contenteditable="true"][role="textbox"], textarea, [contenteditable="true"], input[type="text"], input[type="search"], input:not([type])'
      )
    ).filter((el) => isVisible(el) && !el.disabled && !el.readOnly && !isSensitiveInput(el));

    if (!generic.length) {
      return null;
    }

    const active = document.activeElement;
    const vh = window.innerHeight || 800;
    let best = null;
    let bestScore = -1;
    for (const el of generic) {
      const rect = el.getBoundingClientRect();
      const label = elementLabel(el).toLowerCase();
      let score = 0;
      if (el === active) score += 25;
      if (el.getAttribute && el.getAttribute("role") === "textbox") score += 20;
      if (el.isContentEditable) score += 15;
      if (el.tagName === "TEXTAREA") score += 14;
      if (/\b(?:prompt|message|ask|chat|gemini|reply|compose|write)\b/.test(label)) score += 30;
      if (rect.width >= 200) score += 12;
      if (rect.height >= 36) score += 8;
      if (rect.bottom >= vh * 0.6) score += 15;
      if (score > bestScore) {
        bestScore = score;
        best = el;
      }
    }
    return best;
  }

  function focusInput(targetHint) {
    const el = findPromptInput(targetHint);
    if (!el) {
      return { ok: false, error: "No visible prompt/input box found on this page." };
    }
    el.scrollIntoView({ block: "center", inline: "center" });
    el.focus();
    el.click();
    return {
      ok: true,
      tag: String(el.tagName || "").toLowerCase(),
      label: elementLabel(el).slice(0, 80),
      contentEditable: Boolean(el.isContentEditable),
    };
  }

  function placeCaretAtEnd(el) {
    try {
      const range = document.createRange();
      range.selectNodeContents(el);
      range.collapse(false);
      const sel = window.getSelection();
      if (sel) {
        sel.removeAllRanges();
        sel.addRange(range);
      }
    } catch {
      // Non-fatal.
    }
  }

  function dispatchEnter(el) {
    const opts = { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true };
    el.dispatchEvent(new KeyboardEvent("keydown", opts));
    el.dispatchEvent(new KeyboardEvent("keypress", opts));
    el.dispatchEvent(new KeyboardEvent("keyup", opts));
  }

  function typeInPage(text, pressEnter, targetHint) {
    const content = String(text || "");
    if (!content) {
      return { ok: false, error: "No text provided to type." };
    }
    const el = findPromptInput(targetHint);
    if (!el) {
      return { ok: false, error: "No visible prompt/input box found on this page." };
    }

    el.scrollIntoView({ block: "center", inline: "center" });
    el.focus();
    el.click();

    const tag = String(el.tagName || "").toLowerCase();
    let inserted = false;

    if (tag === "textarea" || tag === "input") {
      const proto = tag === "textarea" ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
      const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
      const nextVal = (el.value || "") + content;
      if (setter) {
        setter.call(el, nextVal);
      } else {
        el.value = nextVal;
      }
      el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: content }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      inserted = (el.value || "").includes(content);
    } else if (el.isContentEditable) {
      placeCaretAtEnd(el);
      try {
        document.execCommand("insertText", false, content);
      } catch {
        // Fallback below.
      }
      const currentText = String(el.innerText || el.textContent || "");
      if (currentText.includes(content)) {
        el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: content }));
        inserted = true;
      } else {
        el.dispatchEvent(new InputEvent("beforeinput", { bubbles: true, cancelable: true, inputType: "insertText", data: content }));
        el.appendChild(document.createTextNode(content));
        el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: content }));
        el.dispatchEvent(new Event("change", { bubbles: true }));
        inserted = String(el.innerText || el.textContent || "").includes(content);
      }
    }

    if (!inserted) {
      return { ok: false, error: "Focused input box, but inserting text failed." };
    }
    if (pressEnter) {
      dispatchEnter(el);
    }
    return {
      ok: true,
      tag,
      label: elementLabel(el).slice(0, 80),
      length: content.length,
      pressedEnter: Boolean(pressEnter),
    };
  }

  function clickYouTubeCard(index) {
    const num = Number(index);
    if (!Number.isInteger(num) || num < 1 || num > 100) {
      return { ok: false, error: "Video index must be between 1 and 100." };
    }
    const selectors = [
      "ytd-rich-grid-media a#video-title-link",
      "ytd-rich-grid-media a#video-title",
      "ytd-video-renderer a#video-title",
    ].join(", ");
    const links = Array.from(document.querySelectorAll(selectors)).filter(
      (a) => a.href && isVisible(a)
    );
    const unique = Array.from(new Map(links.map((a) => [a.href, a])).values());
    const chosen = unique[num - 1];
    if (!chosen) {
      return { ok: false, error: `Video card #${num} not found on this page.` };
    }
    chosen.click();
    return { ok: true, label: elementLabel(chosen), url: chosen.href };
  }

  function clickByText(target) {
    const needle = String(target || "").replace(/\s+/g, " ").trim().toLowerCase();
    if (!needle) {
      return { ok: false, error: "Missing click target text." };
    }
    const candidates = Array.from(
      document.querySelectorAll(
        'a, button, [role="button"], [role="link"], input[type="submit"], input[type="button"]'
      )
    ).filter(isVisible);

    let best = null;
    let bestScore = 0;
    for (const el of candidates) {
      const label = elementLabel(el).toLowerCase();
      if (!label) continue;
      let score = 0;
      if (label === needle) {
        score = 1.0;
      } else if (label.includes(needle)) {
        score = 0.8 + 0.15 * (needle.length / Math.max(label.length, 1));
      } else if (needle.includes(label) && label.length >= 3) {
        score = 0.72 + 0.12 * (label.length / Math.max(needle.length, 1));
      }
      if (score > bestScore) {
        bestScore = score;
        best = el;
      }
    }
    if (!best || bestScore < 0.72) {
      return { ok: false, error: `No matching DOM button/link for '${target}'.` };
    }
    best.scrollIntoView({ block: "center", inline: "center" });
    best.click();
    return { ok: true, label: elementLabel(best) };
  }

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (!message || !message.action) {
      return false;
    }
    if (message.action === "focus_input") {
      sendResponse(focusInput(message.target || ""));
      return true;
    }
    if (message.action === "type_in_page") {
      sendResponse(typeInPage(message.text, Boolean(message.pressEnter), message.target || ""));
      return true;
    }
    if (message.action === "click_dom_target") {
      if (message.index !== null && typeof message.index !== "undefined") {
        sendResponse(clickYouTubeCard(message.index));
      } else {
        sendResponse(clickByText(message.target));
      }
      return true;
    }
    if (message.action === "get_page_summary_text") {
      const maxChars = Math.max(200, Math.min(8000, Number(message.maxChars || 4000)));
      const raw = document.body ? document.body.innerText || "" : "";
      const cleaned = raw.replace(/\r/g, "").replace(/[ \t]+\n/g, "\n").replace(/\n{3,}/g, "\n\n").trim();
      sendResponse({
        ok: true,
        title: document.title || "",
        url: location.href || "",
        text: cleaned.slice(0, maxChars),
      });
      return true;
    }
    return false;
  });
})();
