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
    if (host.includes("youtube.com") || hint.includes("youtube")) {
      prioritySelectors.push('input#search', 'input[name="search_query"]');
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
    let prevValue = "";

    if (tag === "textarea" || tag === "input") {
      prevValue = String(el.value || "");
      const proto = tag === "textarea" ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
      const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
      const nextVal = prevValue + content;
      if (setter) {
        setter.call(el, nextVal);
      } else {
        el.value = nextVal;
      }
      el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: content }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      inserted = String(el.value || "").includes(content);
    } else if (el.isContentEditable) {
      prevValue = String(el.innerText || el.textContent || "");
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

    const activeEl = document.activeElement;
    const activeTag = String((activeEl && activeEl.tagName) || "").toLowerCase();
    const isInputActive = Boolean(activeEl === el || (el.contains && el.contains(activeEl)));
    if (!inserted) {
      return {
        ok: false,
        verified: false,
        activeTag,
        reason: "Focused input box, but inserting text could not be verified.",
        error: "Focused input box, but inserting text failed.",
      };
    }
    if (!isInputActive) {
      return {
        ok: false,
        verified: false,
        activeTag,
        reason: `Expected '${tag}' to stay focused, but active element is '${activeTag || "none"}'.`,
        error: `Input focus verification failed (active element: '${activeTag || "none"}').`,
      };
    }
    if (pressEnter) {
      dispatchEnter(el);
      const host = String(location.hostname || "").toLowerCase();
      if (host.includes("gemini.google") || host.includes("chatgpt.com") || host.includes("openai.com")) {
        const sendBtn = Array.from(
          document.querySelectorAll('button[data-testid="send-button"], button[aria-label*="send" i], button[aria-label*="submit" i]')
        ).find((b) => isVisible(b) && !b.disabled);
        if (sendBtn) {
          sendBtn.click();
        }
      }
    }
    return {
      ok: true,
      verified: true,
      reason: "",
      tag,
      activeTag,
      label: elementLabel(el).slice(0, 80),
      length: content.length,
      pressedEnter: Boolean(pressEnter),
      previousLength: prevValue.length,
    };
  }

  function isYouTubeAdOrShort(el) {
    if (!el) return true;
    const href = String(el.href || el.getAttribute("href") || "").toLowerCase();
    if (!href) return true;
    if (href.includes("/shorts/") || href.includes("googleadservices") || href.includes("/pagead/")) {
      return true;
    }
    if (
      el.closest(
        "ytd-ad-slot-renderer, ytd-in-feed-ad-layout-renderer, ytd-promoted-sparkles-web-renderer, " +
          "ytd-display-ad-renderer, ytd-reel-shelf-renderer, ytd-rich-shelf-renderer[is-shorts], " +
          "ytd-shorts, ytd-reel-item-renderer, [aria-label*='Sponsored' i]"
      )
    ) {
      return true;
    }
    const card = el.closest("ytd-rich-item-renderer, ytd-video-renderer, ytd-grid-video-renderer");
    if (card) {
      const badge = card.querySelector("ytd-badge-supported-renderer, .badge-style-type-ad");
      const badgeText = badge ? String(badge.textContent || "").toLowerCase() : "";
      if (/\b(?:ad|sponsored)\b/.test(badgeText)) return true;
    }
    return false;
  }

  function listYouTubeVideoLinks() {
    const selectors = [
      "ytd-rich-item-renderer a#video-title-link",
      "ytd-rich-item-renderer a#video-title",
      "ytd-rich-grid-media a#video-title-link",
      "ytd-rich-grid-media a#video-title",
      "ytd-video-renderer a#video-title",
      "ytd-grid-video-renderer a#video-title",
    ].join(", ");
    const links = Array.from(document.querySelectorAll(selectors)).filter(
      (a) => a.href && isVisible(a) && !isYouTubeAdOrShort(a)
    );
    return Array.from(new Map(links.map((a) => [a.href, a])).values());
  }

  function waitForYouTubePlayback(prevUrl, targetVideoId, timeoutMs) {
    return new Promise((resolve) => {
      const deadline = Date.now() + Math.max(800, Number(timeoutMs || 2500));
      function check() {
        const href = String(location.href || "");
        const urlChanged = href !== prevUrl || (targetVideoId && href.includes(targetVideoId));
        const watchPage = href.includes("/watch?v=") || (targetVideoId && href.includes(targetVideoId));
        const video = document.querySelector("video");
        const currentTime = video ? Number(video.currentTime || 0) : 0;
        const paused = video ? Boolean(video.paused) : true;
        const playing = Boolean(video && (currentTime > 0 || !paused));
        if ((watchPage && urlChanged) || playing) {
          resolve({
            ok: true,
            verified: true,
            url: href,
            title: String(document.title || ""),
            currentTime,
            paused,
          });
          return;
        }
        if (Date.now() >= deadline) {
          resolve({
            ok: false,
            verified: false,
            url: href,
            title: String(document.title || ""),
            currentTime,
            paused,
            reason: !urlChanged
              ? "Clicked YouTube card, but URL did not change to the watch page."
              : "YouTube watch page opened, but video playback could not be verified (paused or currentTime == 0).",
          });
          return;
        }
        setTimeout(check, 220);
      }
      setTimeout(check, 250);
    });
  }

  function extractVideoId(url) {
    try {
      const parsed = new URL(url, location.href);
      return parsed.searchParams.get("v") || "";
    } catch {
      return "";
    }
  }

  function clickYouTubeCard(index) {
    const num = Number(index);
    if (!Number.isInteger(num) || num < 1 || num > 100) {
      return { ok: false, verified: false, error: "Video index must be between 1 and 100.", reason: "Video index must be between 1 and 100." };
    }
    const unique = listYouTubeVideoLinks();
    const chosen = unique[num - 1];
    if (!chosen) {
      const msg = `Non-ad, non-Short video card #${num} not found on this page (found ${unique.length}).`;
      return { ok: false, verified: false, error: msg, reason: msg };
    }
    const label = elementLabel(chosen);
    const targetUrl = chosen.href;
    const prevUrl = String(location.href || "");
    chosen.scrollIntoView({ block: "center", inline: "center" });
    chosen.click();
    return {
      ok: true,
      verified: false,
      clicked: true,
      label,
      url: targetUrl,
      prevUrl,
      videoId: extractVideoId(targetUrl),
    };
  }

  async function playYouTubeIndex(index) {
    const clicked = clickYouTubeCard(index);
    if (!clicked.ok) {
      return clicked;
    }
    const check = await waitForYouTubePlayback(clicked.prevUrl, clicked.videoId, 2500);
    if (!check.verified) {
      return {
        ok: false,
        verified: false,
        label: clicked.label,
        url: check.url || clicked.url,
        title: check.title || "",
        currentTime: check.currentTime,
        paused: check.paused,
        reason: check.reason,
        error: check.reason,
      };
    }
    return {
      ok: true,
      verified: true,
      reason: "",
      label: clicked.label,
      url: check.url,
      title: check.title,
      currentTime: check.currentTime,
      paused: check.paused,
    };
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
    if (message.action === "play_youtube_index") {
      playYouTubeIndex(message.index).then(sendResponse);
      return true;
    }
    if (message.action === "verify_youtube_playback") {
      waitForYouTubePlayback(message.prevUrl || "", message.videoId || "", message.timeoutMs || 2500).then(sendResponse);
      return true;
    }
    if (message.action === "click_dom_target") {
      if (message.index !== null && typeof message.index !== "undefined") {
        playYouTubeIndex(message.index).then(sendResponse);
      } else {
        const beforeUrl = location.href;
        const beforeTitle = document.title;
        const res = clickByText(message.target);
        if (!res.ok) {
          sendResponse({ ...res, verified: false, reason: res.error });
        } else {
          setTimeout(() => {
            sendResponse({
              ...res,
              verified: true,
              url: location.href,
              title: document.title,
              changed: location.href !== beforeUrl || document.title !== beforeTitle,
            });
          }, 180);
        }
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
