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
      (el.getAttribute && el.getAttribute("aria-label")) ||
      el.innerText ||
      el.textContent ||
      el.value ||
      el.title ||
      ""
    )
      .replace(/\s+/g, " ")
      .trim();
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
