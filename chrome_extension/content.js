"use strict";

(() => {
  if (window.__miviContentLoaded) {
    return;
  }
  window.__miviContentLoaded = true;

  function querySelectorAllDeep(root, selector, _visited, _depth) {
    const out = [];
    if (!root || !selector) return out;
    const visited = _visited || new Set();
    const depth = _depth || 0;
    if (depth > 12 || visited.has(root)) return out;
    visited.add(root);
    try {
      if (root.querySelectorAll) {
        const direct = root.querySelectorAll(selector);
        for (let i = 0; i < direct.length; i += 1) {
          out.push(direct[i]);
        }
        const all = root.querySelectorAll("*");
        for (let i = 0; i < all.length; i += 1) {
          const el = all[i];
          if (el && el.shadowRoot) {
            const nested = querySelectorAllDeep(el.shadowRoot, selector, visited, depth + 1);
            for (let j = 0; j < nested.length; j += 1) {
              out.push(nested[j]);
            }
          }
        }
      }
    } catch {
      // Ignore closed/inaccessible DOM roots.
    }
    return out;
  }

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
    if (host.includes("claude.ai") || hint.includes("claude")) {
      prioritySelectors.push(
        'div[contenteditable="true"].ProseMirror',
        'fieldset [contenteditable="true"]',
        '[contenteditable="true"][role="textbox"]'
      );
    }
    if (host.includes("web.whatsapp.com") || hint.includes("whatsapp")) {
      prioritySelectors.push(
        'footer div[contenteditable="true"][role="textbox"]',
        'div[contenteditable="true"][data-tab="10"]'
      );
    }

    for (const sel of prioritySelectors) {
      const matches = querySelectorAllDeep(document, sel).filter(
        (el) => isVisible(el) && !el.disabled && !el.readOnly && !isSensitiveInput(el)
      );
      if (matches.length > 0) {
        return matches[0];
      }
    }

    // Fallback: score all visible editable inputs, preferring large bottom-anchored composers.
    const generic = querySelectorAllDeep(
      document,
      '[contenteditable="true"][role="textbox"], textarea, [contenteditable="true"], input[type="text"], input[type="search"], input:not([type])'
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
          "ytd-shorts, ytd-reel-item-renderer, ytm-shorts-lockup-view-model, [aria-label*='Sponsored' i]"
      )
    ) {
      return true;
    }
    const card = el.closest(
      "ytd-rich-item-renderer, ytd-video-renderer, ytd-compact-video-renderer, ytd-grid-video-renderer, yt-lockup-view-model"
    );
    if (card) {
      if (
        card.querySelector(
          "ytd-ad-slot-renderer, ytd-in-feed-ad-layout-renderer, ytd-promoted-sparkles-web-renderer, " +
            "ytd-reel-item-renderer, ytm-shorts-lockup-view-model, ytd-reel-shelf-renderer, a[href*='/shorts/']"
        )
      ) {
        return true;
      }
      const badge = card.querySelector("ytd-badge-supported-renderer, .badge-style-type-ad");
      const badgeText = badge ? String(badge.textContent || "").toLowerCase() : "";
      if (/\b(?:ad|sponsored)\b/.test(badgeText)) return true;
    }
    return false;
  }

  function canonicalWatchKey(url) {
    const vid = extractVideoId(url);
    if (vid) return `v:${vid}`;
    return String(url || "").split("#")[0];
  }

  function listYouTubeVideoLinks() {
    const cardSelector = [
      "ytd-rich-item-renderer",
      "ytd-video-renderer",
      "ytd-compact-video-renderer",
      "ytd-grid-video-renderer",
      "yt-lockup-view-model",
    ].join(", ");
    const linkSelectors = [
      "a#video-title-link[href*='/watch?v=']",
      "a#video-title[href*='/watch?v=']",
      "a.yt-lockup-metadata-view-model-wiz__title[href*='/watch?v=']",
      "a.yt-lockup-metadata-view-model__title[href*='/watch?v=']",
      "a[href*='/watch?v=']",
    ];

    const byKey = new Map();
    const cards = querySelectorAllDeep(document, cardSelector);
    for (const card of cards) {
      if (
        card.closest(
          "ytd-ad-slot-renderer, ytd-in-feed-ad-layout-renderer, ytd-promoted-sparkles-web-renderer, " +
            "ytd-reel-shelf-renderer, ytd-rich-shelf-renderer[is-shorts], ytd-shorts"
        )
      ) {
        continue;
      }
      if (
        card.querySelector(
          "ytd-ad-slot-renderer, ytd-in-feed-ad-layout-renderer, ytd-promoted-sparkles-web-renderer, " +
            "ytd-reel-item-renderer, ytm-shorts-lockup-view-model, a[href*='/shorts/']"
        )
      ) {
        continue;
      }
      const crect = card.getBoundingClientRect();
      if (crect.width <= 80 || crect.height <= 60 || crect.bottom <= 0) {
        continue;
      }
      let link = null;
      for (const sel of linkSelectors) {
        const found = Array.from(card.querySelectorAll(sel)).find(
          (a) => a.href && !isYouTubeAdOrShort(a)
        );
        if (found) {
          link = found;
          break;
        }
      }
      if (!link) continue;
      const key = canonicalWatchKey(link.href);
      if (!byKey.has(key)) {
        byKey.set(key, {
          link,
          top: crect.top,
          left: crect.left,
        });
      }
    }

    // Sort strictly by visual reading order: row-bucketed top (40px tolerance), then left ascending.
    const items = Array.from(byKey.values()).sort((a, b) => a.top - b.top);
    const rows = [];
    for (const item of items) {
      const lastRow = rows[rows.length - 1];
      if (lastRow && Math.abs(item.top - lastRow.anchorTop) <= 40) {
        lastRow.items.push(item);
      } else {
        rows.push({ anchorTop: item.top, items: [item] });
      }
    }
    const ordered = [];
    for (const row of rows) {
      row.items.sort((a, b) => a.left - b.left);
      for (const item of row.items) {
        ordered.push(item.link);
      }
    }
    return ordered;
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
      totalCards: unique.length,
    };
  }

  function sendYouTubeKey(key, code, keyCode, shiftKey = false) {
    const target = document.querySelector("#movie_player") || document.body;
    const opts = { key, code, keyCode, which: keyCode, shiftKey: Boolean(shiftKey), bubbles: true, cancelable: true };
    target.dispatchEvent(new KeyboardEvent("keydown", opts));
    target.dispatchEvent(new KeyboardEvent("keyup", opts));
  }

  function clickPlayerButton(selectors) {
    for (const sel of selectors) {
      const el = Array.from(document.querySelectorAll(sel)).find((b) => isVisible(b) && !b.disabled);
      if (el) {
        el.click();
        return el;
      }
    }
    return null;
  }

  function getYouTubeStatus() {
    const video = document.querySelector("video");
    const miniplayer = Boolean(document.querySelector("ytd-miniplayer[active]"));
    const fullscreen = Boolean(document.fullscreenElement);
    const theater = Boolean(document.querySelector("ytd-watch-flexy[theater]"));
    return {
      title: String(document.title || "").replace(/\s*-\s*YouTube$/i, "").trim(),
      url: String(location.href || ""),
      hasVideo: Boolean(video),
      paused: video ? Boolean(video.paused) : true,
      currentTime: video ? Number((video.currentTime || 0).toFixed(1)) : 0,
      duration: video && Number.isFinite(video.duration) ? Number(video.duration.toFixed(1)) : 0,
      playbackRate: video ? Number(video.playbackRate || 1) : 1,
      muted: video ? Boolean(video.muted) : false,
      volume: video ? Math.round(Number(video.volume || 0) * 100) : 0,
      miniplayer,
      fullscreen,
      theater,
    };
  }

  async function youtubeControl(controlAction, value) {
    const act = String(controlAction || "").trim().toLowerCase();
    const video = document.querySelector("video");
    const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

    if (act === "status") {
      const st = getYouTubeStatus();
      const stateWord = st.paused ? "Paused" : "Playing";
      return { ok: true, verified: true, reason: "", data: st, status: `${stateWord}: ${st.title} (${st.currentTime}s / ${st.duration}s, ${st.playbackRate}x)` };
    }
    if (act === "search") {
      const query = String(value || "").trim();
      if (!query) return { ok: false, verified: false, reason: "Provide a YouTube search query.", error: "Provide a YouTube search query." };
      const input = document.querySelector('input#search, input[name="search_query"]');
      if (input) {
        input.focus();
        const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value")?.set;
        if (setter) setter.call(input, query);
        else input.value = query;
        input.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: query }));
        const form = input.closest("form");
        if (form) form.submit();
        else dispatchEnter(input);
      } else {
        location.href = `https://www.youtube.com/results?search_query=${encodeURIComponent(query)}`;
      }
      return { ok: true, verified: true, reason: "", data: { query }, status: `Searching YouTube for ${query}.` };
    }
    if (act === "skip_ad") {
      const btn = clickPlayerButton([".ytp-skip-ad-button", ".ytp-ad-skip-button-modern", ".ytp-ad-skip-button"]);
      if (btn) {
        return { ok: true, verified: true, reason: "", data: getYouTubeStatus(), status: "Skipped ad." };
      }
      return { ok: false, verified: false, reason: "No skippable ad button is visible.", error: "No skippable ad button is visible." };
    }
    if (act === "like" || act === "dislike") {
      const sel = act === "like"
        ? "#actions like-button-view-model button, #actions button[aria-label*='like this video' i]"
        : "#actions dislike-button-view-model button, #actions button[aria-label*='dislike this video' i]";
      const btn = clickPlayerButton([sel]);
      if (!btn) return { ok: false, verified: false, reason: `Couldn't find ${act} button.`, error: `Couldn't find ${act} button.` };
      await sleep(150);
      const pressed = btn.getAttribute("aria-pressed");
      return { ok: true, verified: true, reason: "", data: { pressed, ...getYouTubeStatus() }, status: act === "like" ? "Liked video." : "Disliked video." };
    }
    if (act === "subscribe") {
      const btn = clickPlayerButton(["#subscribe-button button", "ytd-subscribe-button-renderer button"]);
      if (!btn) return { ok: false, verified: false, reason: "Couldn't find subscribe button.", error: "Couldn't find subscribe button." };
      const before = elementLabel(btn);
      await sleep(150);
      const after = elementLabel(btn);
      return { ok: true, verified: true, reason: "", data: { before, after }, status: `Toggled subscribe (${after || before}).` };
    }
    if (act === "next" || act === "previous") {
      const btn = act === "next"
        ? clickPlayerButton([".ytp-next-button"])
        : clickPlayerButton([".ytp-prev-button"]);
      if (!btn) {
        sendYouTubeKey(act === "next" ? "N" : "P", act === "next" ? "KeyN" : "KeyP", act === "next" ? 78 : 80, true);
      }
      return { ok: true, verified: true, reason: "", data: getYouTubeStatus(), status: act === "next" ? "Next video." : "Previous video." };
    }
    if (act === "miniplayer" || act === "minimize_video") {
      if (document.querySelector("ytd-miniplayer[active]")) {
        return { ok: true, verified: true, reason: "", data: getYouTubeStatus(), status: "Video is already in miniplayer." };
      }
      if (!clickPlayerButton([".ytp-miniplayer-button"])) {
        sendYouTubeKey("i", "KeyI", 73, false);
      }
      await sleep(300);
      const active = Boolean(document.querySelector("ytd-miniplayer[active]"));
      return active
        ? { ok: true, verified: true, reason: "", data: getYouTubeStatus(), status: "Minimized video to miniplayer." }
        : { ok: false, verified: false, reason: "Miniplayer did not activate.", error: "Miniplayer did not activate." };
    }
    if (act === "exit_miniplayer") {
      if (!document.querySelector("ytd-miniplayer[active]")) {
        return { ok: true, verified: true, reason: "", data: getYouTubeStatus(), status: "Miniplayer is already closed." };
      }
      if (!clickPlayerButton([".ytp-miniplayer-expand-watch-page-button", ".ytp-miniplayer-button"])) {
        sendYouTubeKey("i", "KeyI", 73, false);
      }
      await sleep(300);
      const stillActive = Boolean(document.querySelector("ytd-miniplayer[active]"));
      return !stillActive
        ? { ok: true, verified: true, reason: "", data: getYouTubeStatus(), status: "Exited miniplayer." }
        : { ok: false, verified: false, reason: "Could not exit miniplayer.", error: "Could not exit miniplayer." };
    }
    if (act === "fullscreen") {
      if (document.fullscreenElement) {
        return { ok: true, verified: true, reason: "", data: getYouTubeStatus(), status: "Already in fullscreen." };
      }
      if (!clickPlayerButton([".ytp-fullscreen-button"])) {
        sendYouTubeKey("f", "KeyF", 70, false);
      }
      await sleep(250);
      const okFs = Boolean(document.fullscreenElement || document.querySelector(".ytp-fullscreen-button[title*='Exit' i]"));
      return okFs
        ? { ok: true, verified: true, reason: "", data: getYouTubeStatus(), status: "Entered fullscreen." }
        : { ok: false, verified: false, reason: "Fullscreen did not activate.", error: "Fullscreen did not activate." };
    }
    if (act === "exit_fullscreen") {
      if (!document.fullscreenElement) {
        return { ok: true, verified: true, reason: "", data: getYouTubeStatus(), status: "Not in fullscreen." };
      }
      try {
        await document.exitFullscreen();
      } catch {
        if (!clickPlayerButton([".ytp-fullscreen-button"])) {
          sendYouTubeKey("Escape", "Escape", 27, false);
        }
      }
      await sleep(200);
      return !document.fullscreenElement
        ? { ok: true, verified: true, reason: "", data: getYouTubeStatus(), status: "Exited fullscreen." }
        : { ok: false, verified: false, reason: "Could not exit fullscreen.", error: "Could not exit fullscreen." };
    }
    if (act === "theater") {
      if (document.querySelector("ytd-watch-flexy[theater]")) {
        return { ok: true, verified: true, reason: "", data: getYouTubeStatus(), status: "Already in theater mode." };
      }
      if (!clickPlayerButton([".ytp-size-button"])) {
        sendYouTubeKey("t", "KeyT", 84, false);
      }
      await sleep(250);
      const isTheater = Boolean(document.querySelector("ytd-watch-flexy[theater]"));
      return isTheater
        ? { ok: true, verified: true, reason: "", data: getYouTubeStatus(), status: "Theater mode on." }
        : { ok: false, verified: false, reason: "Theater mode did not activate.", error: "Theater mode did not activate." };
    }
    if (act === "default_view") {
      if (!document.querySelector("ytd-watch-flexy[theater]")) {
        return { ok: true, verified: true, reason: "", data: getYouTubeStatus(), status: "Already in default view." };
      }
      if (!clickPlayerButton([".ytp-size-button"])) {
        sendYouTubeKey("t", "KeyT", 84, false);
      }
      await sleep(250);
      const isTheater = Boolean(document.querySelector("ytd-watch-flexy[theater]"));
      return !isTheater
        ? { ok: true, verified: true, reason: "", data: getYouTubeStatus(), status: "Default view restored." }
        : { ok: false, verified: false, reason: "Could not restore default view.", error: "Could not restore default view." };
    }
    if (act === "captions") {
      const btn = document.querySelector(".ytp-subtitles-button");
      if (!btn || !isVisible(btn)) {
        return { ok: false, verified: false, reason: "Captions button not found on this video.", error: "Captions button not found." };
      }
      const mode = String(value || "toggle").toLowerCase();
      const pressed = btn.getAttribute("aria-pressed") === "true";
      if (mode === "toggle" || (mode === "on" && !pressed) || (mode === "off" && pressed)) {
        btn.click();
        await sleep(150);
      }
      const after = btn.getAttribute("aria-pressed") === "true";
      return { ok: true, verified: true, reason: "", data: { captionsOn: after, ...getYouTubeStatus() }, status: after ? "Captions on." : "Captions off." };
    }

    if (!video) {
      return { ok: false, verified: false, reason: "No YouTube <video> element found on this page.", error: "No video element found." };
    }
    if (act === "play") {
      try {
        await video.play();
      } catch (err) {
        return { ok: false, verified: false, reason: `Playback blocked: ${err.message || err}`, error: String(err) };
      }
      return { ok: !video.paused, verified: !video.paused, reason: video.paused ? "Video stayed paused." : "", data: getYouTubeStatus(), status: "Playing." };
    }
    if (act === "pause") {
      video.pause();
      return { ok: Boolean(video.paused), verified: Boolean(video.paused), reason: video.paused ? "" : "Video stayed playing.", data: getYouTubeStatus(), status: "Paused." };
    }
    if (act === "toggle_play") {
      if (video.paused) {
        await video.play();
        return { ok: !video.paused, verified: !video.paused, reason: "", data: getYouTubeStatus(), status: "Playing." };
      }
      video.pause();
      return { ok: Boolean(video.paused), verified: Boolean(video.paused), data: getYouTubeStatus(), reason: "", status: "Paused." };
    }
    if (act === "mute") {
      video.muted = true;
      return { ok: Boolean(video.muted), verified: Boolean(video.muted), reason: "", data: getYouTubeStatus(), status: "Video muted." };
    }
    if (act === "unmute") {
      video.muted = false;
      return { ok: !video.muted, verified: !video.muted, reason: "", data: getYouTubeStatus(), status: "Video unmuted." };
    }
    if (act === "volume" || act === "volume_up" || act === "volume_down") {
      if (act === "volume_up") video.volume = Math.min(1, Number(video.volume || 0) + 0.1);
      else if (act === "volume_down") video.volume = Math.max(0, Number(video.volume || 0) - 0.1);
      else {
        let num = Number(value);
        if (!Number.isFinite(num)) return { ok: false, verified: false, reason: "Invalid volume value.", error: "Invalid volume value." };
        if (num > 1) num = num / 100;
        video.volume = Math.max(0, Math.min(1, num));
      }
      return { ok: true, verified: true, reason: "", data: getYouTubeStatus(), status: `Video volume ${Math.round(video.volume * 100)}%.` };
    }
    if (act === "seek_relative") {
      const delta = Number(value);
      if (!Number.isFinite(delta)) return { ok: false, verified: false, reason: "Invalid seek offset.", error: "Invalid seek offset." };
      const dur = Number.isFinite(video.duration) ? video.duration : Infinity;
      video.currentTime = Math.max(0, Math.min(dur, Number(video.currentTime || 0) + delta));
      return { ok: true, verified: true, reason: "", data: getYouTubeStatus(), status: `${delta >= 0 ? "Forwarded" : "Rewound"} ${Math.abs(delta)}s.` };
    }
    if (act === "seek_to") {
      const targetSec = Number(value);
      if (!Number.isFinite(targetSec) || targetSec < 0) return { ok: false, verified: false, reason: "Invalid timestamp.", error: "Invalid timestamp." };
      const dur = Number.isFinite(video.duration) ? video.duration : targetSec;
      video.currentTime = Math.max(0, Math.min(dur, targetSec));
      return { ok: true, verified: true, reason: "", data: getYouTubeStatus(), status: targetSec === 0 ? "Restarted video." : `Jumped to ${Math.round(targetSec)}s.` };
    }
    if (act === "speed") {
      let nextRate = 1;
      if (value === "faster") nextRate = Number(video.playbackRate || 1) + 0.25;
      else if (value === "slower") nextRate = Number(video.playbackRate || 1) - 0.25;
      else if (value === "normal" || value === null || typeof value === "undefined") nextRate = 1.0;
      else nextRate = Number(value);
      if (!Number.isFinite(nextRate)) return { ok: false, verified: false, reason: "Invalid playback speed.", error: "Invalid playback speed." };
      video.playbackRate = Math.max(0.25, Math.min(2.0, nextRate));
      return { ok: true, verified: true, reason: "", data: getYouTubeStatus(), status: `Playback speed ${video.playbackRate}x.` };
    }
    return { ok: false, verified: false, reason: `Unsupported YouTube control action: ${act}`, error: `Unsupported action: ${act}` };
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

  const OVERLAY_ROOT_ID = "mivi-number-overlay-root";
  const NUMBER_SELECTOR = [
    "a[href]",
    "button",
    'input:not([type="hidden"])',
    "textarea",
    "select",
    '[role="button"]',
    '[role="link"]',
    '[role="tab"]',
    '[role="menuitem"]',
    '[contenteditable="true"]',
  ].join(", ");
  const numberedElements = new Map();
  let overlayCleanup = null;

  function hideDomNumbers() {
    if (typeof overlayCleanup === "function") {
      try {
        overlayCleanup();
      } catch {
        // Ignore cleanup errors.
      }
      overlayCleanup = null;
    }
    const existing = document.getElementById(OVERLAY_ROOT_ID);
    if (existing && existing.parentNode) {
      existing.parentNode.removeChild(existing);
    }
    numberedElements.clear();
    return { ok: true, hidden: true };
  }

  function isElementCovered(el, rect, vw, vh) {
    if (typeof document.elementFromPoint !== "function") {
      return false;
    }
    const cx = Math.max(0, Math.min(vw - 1, rect.left + rect.width / 2));
    const cy = Math.max(0, Math.min(vh - 1, rect.top + rect.height / 2));
    const hit = document.elementFromPoint(cx, cy);
    if (!hit) {
      return false;
    }
    return !(hit === el || (el.contains && el.contains(hit)) || (hit.contains && hit.contains(el)));
  }

  function showDomNumbers(limit) {
    hideDomNumbers();
    const maxItems = Math.max(1, Math.min(80, Number(limit || 40)));
    const vw = window.innerWidth || document.documentElement.clientWidth || 1280;
    const vh = window.innerHeight || document.documentElement.clientHeight || 720;
    const nodes = querySelectorAllDeep(document, NUMBER_SELECTOR);
    const candidates = [];

    for (const el of nodes) {
      if (!el || el.id === OVERLAY_ROOT_ID) continue;
      if (el.closest && el.closest(`#${OVERLAY_ROOT_ID}`)) continue;
      if (el.disabled || (el.getAttribute && el.getAttribute("aria-disabled") === "true")) continue;
      const rect = el.getBoundingClientRect();
      if (rect.width < 6 || rect.height < 6) continue;
      if (rect.bottom <= 0 || rect.right <= 0 || rect.top >= vh || rect.left >= vw) continue;
      if (!isVisible(el)) continue;
      const style = window.getComputedStyle(el);
      if (style.pointerEvents === "none") continue;
      if (isElementCovered(el, rect, vw, vh)) continue;

      const label = elementLabel(el).slice(0, 120);
      const bx = Math.max(0, Math.min(Math.max(0, vw - 24), Math.round(rect.left)));
      const by = Math.max(0, Math.min(Math.max(0, vh - 20), Math.round(rect.top)));
      candidates.push({
        el,
        bx,
        by,
        top: rect.top,
        left: rect.left,
        label: label || String(el.tagName || "").toLowerCase(),
        tag: String(el.tagName || "").toLowerCase(),
        href: el.href ? String(el.href).slice(0, 240) : "",
      });
    }

    // Visual reading order: row-bucketed top (12px tolerance), then left ascending.
    candidates.sort((a, b) => a.top - b.top);
    const rows = [];
    for (const cand of candidates) {
      const lastRow = rows[rows.length - 1];
      if (lastRow && Math.abs(cand.top - lastRow.anchorTop) <= 12) {
        lastRow.items.push(cand);
      } else {
        rows.push({ anchorTop: cand.top, items: [cand] });
      }
    }
    const ordered = [];
    for (const row of rows) {
      row.items.sort((a, b) => a.left - b.left);
      for (const item of row.items) {
        ordered.push(item);
      }
    }

    // Deduplicate overlapping badges within 18px.
    const chosen = [];
    for (const cand of ordered) {
      if (chosen.length >= maxItems) break;
      const collides = chosen.some(
        (prev) => Math.hypot(cand.bx - prev.bx, cand.by - prev.by) < 18
      );
      if (collides) continue;
      chosen.push(cand);
    }

    if (!chosen.length) {
      return { ok: true, count: 0, items: [] };
    }

    const rootEl = document.documentElement;
    if (!rootEl) {
      return { ok: false, reason: "Document root not available." };
    }
    const host = document.createElement("div");
    host.id = OVERLAY_ROOT_ID;
    host.style.cssText =
      "position:fixed;top:0;left:0;width:100vw;height:100vh;pointer-events:none;z-index:2147483647;margin:0;padding:0;border:0;background:transparent;";
    const shadow = host.attachShadow({ mode: "open" });

    const items = [];
    for (let i = 0; i < chosen.length; i += 1) {
      const entry = chosen[i];
      const index = i + 1;
      numberedElements.set(index, entry.el);
      const badge = document.createElement("div");
      badge.textContent = String(index);
      badge.style.cssText =
        `position:fixed;left:${entry.bx}px;top:${entry.by}px;min-width:24px;height:20px;padding:0 5px;` +
        "display:flex;align-items:center;justify-content:center;box-sizing:border-box;" +
        "background:#FFE600;color:#000000;border:2px solid #000000;" +
        "border-radius:4px;font:800 12px/1 'Segoe UI',system-ui,sans-serif;" +
        "pointer-events:none;box-shadow:0 1px 3px rgba(0,0,0,0.5);";
      shadow.appendChild(badge);
      items.push({
        index,
        label: entry.label,
        tag: entry.tag,
        href: entry.href,
      });
    }
    rootEl.appendChild(host);

    const onScrollOrResize = () => hideDomNumbers();
    const onKeyDown = (ev) => {
      if (ev && ev.key === "Escape") {
        hideDomNumbers();
      }
    };
    const onNav = () => hideDomNumbers();
    window.addEventListener("scroll", onScrollOrResize, { passive: true, capture: true });
    window.addEventListener("resize", onScrollOrResize, { passive: true });
    window.addEventListener("keydown", onKeyDown, true);
    window.addEventListener("pagehide", onNav);
    window.addEventListener("hashchange", onNav);
    window.addEventListener("popstate", onNav);
    overlayCleanup = () => {
      window.removeEventListener("scroll", onScrollOrResize, true);
      window.removeEventListener("resize", onScrollOrResize);
      window.removeEventListener("keydown", onKeyDown, true);
      window.removeEventListener("pagehide", onNav);
      window.removeEventListener("hashchange", onNav);
      window.removeEventListener("popstate", onNav);
    };

    return { ok: true, count: items.length, items };
  }

  function clickDomNumber(index) {
    const idx = Number(index);
    const el = numberedElements.get(idx);
    hideDomNumbers();
    if (!el || !el.isConnected) {
      return { ok: false, verified: false, reason: `Number ${idx} is no longer available on this page.` };
    }
    if (!isVisible(el)) {
      return { ok: false, verified: false, reason: `Element ${idx} is no longer visible.` };
    }
    const label = elementLabel(el).slice(0, 120);
    const tag = String(el.tagName || "").toLowerCase();
    el.scrollIntoView({ block: "center", inline: "center" });
    if (tag === "input" || tag === "textarea" || tag === "select" || el.isContentEditable) {
      el.focus();
    }
    el.click();
    return {
      ok: true,
      verified: true,
      index: idx,
      label: label || tag,
      tag,
    };
  }

  const autoScrollState = {
    active: false,
    paused: false,
    direction: "down",
    pxPerSec: 55,
    container: null,
    rafId: null,
    lastTs: 0,
    remainder: 0,
    cleanup: null,
  };

  function describeScrollContainer(el) {
    if (!el) return "document";
    const tag = String(el.tagName || "document").toLowerCase();
    return el.id ? `${tag}#${el.id}` : tag;
  }

  function findScrollableContainer() {
    const startX = Math.floor(window.innerWidth * 0.6);
    const startY = Math.floor(window.innerHeight * 0.5);
    let el = document.elementFromPoint(startX, startY);
    while (el) {
      if (el.scrollHeight > el.clientHeight + 20) {
        const oy = String(getComputedStyle(el).overflowY || "").toLowerCase();
        if (oy === "auto" || oy === "scroll" || oy === "overlay") {
          return el;
        }
      }
      el = el.parentElement;
    }
    return document.scrollingElement || document.documentElement;
  }

  function autoScrollStop() {
    if (autoScrollState.rafId !== null) {
      cancelAnimationFrame(autoScrollState.rafId);
      autoScrollState.rafId = null;
    }
    if (typeof autoScrollState.cleanup === "function") {
      try {
        autoScrollState.cleanup();
      } catch {
        // Ignore cleanup errors.
      }
      autoScrollState.cleanup = null;
    }
    autoScrollState.active = false;
    autoScrollState.paused = false;
    autoScrollState.container = null;
    autoScrollState.lastTs = 0;
    autoScrollState.remainder = 0;
    return { ok: true, verified: true };
  }

  function autoScrollTick(ts) {
    if (!autoScrollState.active || !autoScrollState.container) {
      return;
    }
    const container = autoScrollState.container;
    if (!container.isConnected) {
      autoScrollStop();
      return;
    }
    if (autoScrollState.paused) {
      autoScrollState.lastTs = 0;
      autoScrollState.rafId = requestAnimationFrame(autoScrollTick);
      return;
    }
    const dt = autoScrollState.lastTs
      ? Math.min(0.1, Math.max(0, (ts - autoScrollState.lastTs) / 1000))
      : 0;
    autoScrollState.lastTs = ts;

    if (
      autoScrollState.direction === "down" &&
      container.scrollTop + container.clientHeight >= container.scrollHeight - 2
    ) {
      autoScrollStop();
      return;
    }
    if (autoScrollState.direction === "up" && container.scrollTop <= 0) {
      autoScrollStop();
      return;
    }

    const sign = autoScrollState.direction === "up" ? -1 : 1;
    autoScrollState.remainder += sign * autoScrollState.pxPerSec * dt;
    const step =
      autoScrollState.remainder < 0
        ? Math.ceil(autoScrollState.remainder)
        : Math.floor(autoScrollState.remainder);
    if (step !== 0) {
      container.scrollTop = container.scrollTop + step;
      autoScrollState.remainder -= step;
    }

    if (
      autoScrollState.direction === "down" &&
      container.scrollTop + container.clientHeight >= container.scrollHeight - 2
    ) {
      autoScrollStop();
      return;
    }
    if (autoScrollState.direction === "up" && container.scrollTop <= 0) {
      autoScrollStop();
      return;
    }
    autoScrollState.rafId = requestAnimationFrame(autoScrollTick);
  }

  function autoScrollStart(direction, pxPerSec) {
    autoScrollStop();
    const dir = String(direction || "down").toLowerCase() === "up" ? "up" : "down";
    const speed = Math.max(5, Math.min(600, Number(pxPerSec) || 55));
    const container = findScrollableContainer();
    autoScrollState.active = true;
    autoScrollState.paused = false;
    autoScrollState.direction = dir;
    autoScrollState.pxPerSec = speed;
    autoScrollState.container = container;
    autoScrollState.lastTs = 0;
    autoScrollState.remainder = 0;

    const onWheel = () => autoScrollStop();
    const onKeyDown = (ev) => {
      if (ev.key === "Escape") autoScrollStop();
    };
    const onMouseDown = (ev) => {
      const target = autoScrollState.container;
      if (!target) return;
      const docEl = document.scrollingElement || document.documentElement;
      if (target === docEl || target === document.documentElement || target === document.body) {
        if (ev.clientX >= window.innerWidth - 20) autoScrollStop();
      } else {
        const rect = target.getBoundingClientRect();
        if (
          ev.clientY >= rect.top &&
          ev.clientY <= rect.bottom &&
          ev.clientX >= rect.right - 20 &&
          ev.clientX <= rect.right
        ) {
          autoScrollStop();
        }
      }
    };
    const onVisibility = () => {
      if (document.hidden) autoScrollStop();
    };
    const onPageHide = () => autoScrollStop();

    window.addEventListener("wheel", onWheel, { passive: true, capture: true });
    window.addEventListener("keydown", onKeyDown, true);
    window.addEventListener("mousedown", onMouseDown, { passive: true, capture: true });
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("pagehide", onPageHide);
    autoScrollState.cleanup = () => {
      window.removeEventListener("wheel", onWheel, true);
      window.removeEventListener("keydown", onKeyDown, true);
      window.removeEventListener("mousedown", onMouseDown, true);
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("pagehide", onPageHide);
    };

    autoScrollState.rafId = requestAnimationFrame(autoScrollTick);
    return {
      ok: true,
      verified: true,
      container: describeScrollContainer(container),
      px_per_sec: speed,
    };
  }

  function autoScrollUpdate(direction, pxPerSec, paused) {
    if (!autoScrollState.active || !autoScrollState.container) {
      return { ok: false, verified: false, reason: "Auto-scroll is not active in this tab." };
    }
    if (direction === "up" || direction === "down") {
      if (autoScrollState.direction !== direction) {
        autoScrollState.direction = direction;
        autoScrollState.remainder = 0;
      }
    }
    if (typeof pxPerSec === "number" && Number.isFinite(pxPerSec)) {
      autoScrollState.pxPerSec = Math.max(5, Math.min(600, pxPerSec));
    }
    if (typeof paused === "boolean") {
      autoScrollState.paused = paused;
      if (!paused) autoScrollState.lastTs = 0;
    }
    return {
      ok: true,
      verified: true,
      container: describeScrollContainer(autoScrollState.container),
      direction: autoScrollState.direction,
      px_per_sec: autoScrollState.pxPerSec,
      paused: autoScrollState.paused,
    };
  }

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (!message || !message.action) {
      return false;
    }
    if (message.action === "auto_scroll_start") {
      sendResponse(autoScrollStart(message.direction, message.px_per_sec ?? message.pxPerSec));
      return true;
    }
    if (message.action === "auto_scroll_update") {
      const spd =
        typeof message.px_per_sec === "number"
          ? message.px_per_sec
          : typeof message.pxPerSec === "number"
            ? message.pxPerSec
            : undefined;
      sendResponse(autoScrollUpdate(message.direction, spd, message.paused));
      return true;
    }
    if (message.action === "auto_scroll_stop") {
      sendResponse(autoScrollStop());
      return true;
    }
    if (message.action === "show_dom_numbers") {
      sendResponse(showDomNumbers(message.limit || 40));
      return true;
    }
    if (message.action === "click_dom_number") {
      sendResponse(clickDomNumber(message.index));
      return true;
    }
    if (message.action === "hide_dom_numbers") {
      sendResponse(hideDomNumbers());
      return true;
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
    if (message.action === "youtube_control") {
      youtubeControl(message.controlAction, message.value).then(sendResponse);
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
