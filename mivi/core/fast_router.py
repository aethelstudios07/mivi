"""Local, conservative, plugin-gated command matching. Unmatched speech goes to the LLM."""
from __future__ import annotations

import re
import sys

import mivi.core.config as _cfg
import mivi.core.macros as _macros

ALIASES = {
    "anti gravity": "antigravity", "krum": "chrome", "grow": "chrome",
    "code ex": "codex", "vs code": "vscode", "visual studio code": "vscode",
    "google chrome": "chrome", "note pad": "notepad", "file explorer": "explorer",
    "chat gpt": "chatgpt", "yotube": "youtube", "you tube": "youtube",
    "utube": "youtube", "git hub": "github", "whats app": "whatsapp",
    "g mail": "gmail", "linked in": "linkedin", "cloud flare": "cloudflare",
    "supa base": "supabase",
}
SITE_ALIASES = {
    "yotube": "youtube", "you tube": "youtube", "utube": "youtube",
    "git hub": "github", "chat gpt": "chatgpt", "whats app": "whatsapp",
    "g mail": "gmail", "linked in": "linkedin", "cloud flare": "cloudflare",
    "supa base": "supabase",
}
APPS = frozenset({"chrome", "vscode", "antigravity", "notepad", "explorer", "terminal",
                  "calculator", "spotify", "gemini", "chatgpt", "codex"})
WEBSITES = dict(getattr(_cfg, "SITE_URLS", {
    "youtube": "https://www.youtube.com/",
    "gmail": "https://mail.google.com/",
    "github": "https://github.com/",
    "gemini": "https://gemini.google.com/",
    "chatgpt": "https://chatgpt.com/",
    "whatsapp": "https://web.whatsapp.com/",
    "google": "https://www.google.com/",
    "reddit": "https://www.reddit.com/",
    "x": "https://x.com/",
    "twitter": "https://x.com/",
    "linkedin": "https://www.linkedin.com/",
    "cloudflare": "https://dash.cloudflare.com/",
    "supabase": "https://supabase.com/dashboard",
}))
_DOMAIN_RE = re.compile(r"^(?:https?://)?([a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/[^\s]*)?)$", re.IGNORECASE)
_DUAL_NATIVE_SITES = frozenset({"chatgpt", "gemini", "whatsapp"})
_WEB_QUALIFIER_RE = re.compile(r"(?:\b(?:in|on) (?:google )?chrome$|\b(?:website|site|page)$)", re.IGNORECASE)
_NON_URL_EXTS = (".exe", ".lnk", ".msi", ".bat", ".cmd", ".ps1", ".py", ".txt", ".pdf", ".docx", ".xlsx", ".csv", ".png", ".jpg")
_ORDINALS = {
    "first": 1, "1st": 1, "one": 1,
    "second": 2, "2nd": 2, "two": 2,
    "third": 3, "3rd": 3, "three": 3,
    "fourth": 4, "4th": 4, "four": 4,
    "fifth": 5, "5th": 5, "five": 5,
    "sixth": 6, "6th": 6, "six": 6,
    "seventh": 7, "7th": 7, "seven": 7,
    "eighth": 8, "8th": 8, "eight": 8,
    "ninth": 9, "9th": 9, "nine": 9,
    "tenth": 10, "10th": 10, "ten": 10,
}


def _parse_ordinal_or_int(token: str) -> int | None:
    low = (token or "").strip().lower()
    if low in _ORDINALS:
        return _ORDINALS[low]
    m = re.fullmatch(r"(\d{1,3})(?:st|nd|rd|th)?", low)
    if m:
        val = int(m[1])
        return val if 1 <= val <= 100 else None
    return None


def _normalize_site_url(raw_target: str) -> tuple[str | None, str | None]:
    """Return (site_key_or_domain, full_https_url) if raw_target matches a known site or domain."""
    from mivi.tools.native_apps import normalize_app_key

    cleaned = re.sub(r"\s+", " ", (raw_target or "").strip().lower()).rstrip(".!?")
    cleaned = re.sub(r"^(?:the|my)\s+", "", cleaned)
    cleaned = re.sub(r"\s+(?:in|on) (?:google )?chrome$", "", cleaned)
    cleaned = re.sub(r"\s+(?:website|site|page)$", "", cleaned).strip()
    if not cleaned:
        return None, None

    if cleaned in SITE_ALIASES:
        key = SITE_ALIASES[cleaned]
        if key in WEBSITES:
            return key, WEBSITES[key]
    if cleaned in WEBSITES:
        return cleaned, WEBSITES[cleaned]
    norm = normalize_app_key(cleaned)
    for alias, target in SITE_ALIASES.items():
        if normalize_app_key(alias) == norm and target in WEBSITES:
            return target, WEBSITES[target]
    if norm in WEBSITES:
        return norm, WEBSITES[norm]

    dom = _DOMAIN_RE.fullmatch(cleaned)
    if dom:
        host_path = dom[1]
        if any(host_path.lower().endswith(ext) for ext in _NON_URL_EXTS):
            return None, None
        url = cleaned if cleaned.startswith(("http://", "https://")) else f"https://{host_path}"
        return host_path.lower(), url
    return None, None


def _canonical(text):
    from mivi.tools.native_apps import normalize_app_key

    cleaned = (text or "").strip().lower()
    if cleaned in ALIASES:
        return ALIASES[cleaned]
    norm = normalize_app_key(cleaned)
    for alias, target in ALIASES.items():
        if normalize_app_key(alias) == norm:
            return target
    if norm in APPS:
        return norm
    return cleaned


_OVERLAY_HOMOPHONES = {
    "won": 1, "to": 2, "too": 2, "for": 4, "ate": 8,
}
_MISHEARD_SHORT_COMMANDS = frozenset({
    "height numbers", "height number", "high numbers", "high number",
    "hi numbers", "hi number", "connect tab", "the connect tab",
    "close connect", "close connect tab",
})
_SHOW_NUMBERS_PHRASES = frozenset({
    "show numbers",
    "show number",
    "show numbers on screen",
    "show number on screen",
    "show number on the screen",
    "show numbers on the screen",
    "share numbers",
    "share numbers on screen",
    "number the screen",
    "label screen",
})
_HIDE_NUMBERS_CANONICAL = frozenset({
    "hide numbers",
    "hide number",
    "clear numbers",
    "remove numbers",
})
_HIDE_NUMBERS_PHONETIC = frozenset({
    "height numbers",
    "height number",
    "high numbers",
    "high number",
    "hi numbers",
    "hi number",
    "close numbers",
    "exit numbers",
})
_HIDE_NUMBERS_PHRASES = _HIDE_NUMBERS_CANONICAL | _HIDE_NUMBERS_PHONETIC


def _parse_overlay_number(token: str) -> int | None:
    low = (token or "").strip().lower()
    if low in _OVERLAY_HOMOPHONES:
        return _OVERLAY_HOMOPHONES[low]
    return _parse_ordinal_or_int(low)


def is_likely_misheard_short_command(text: str) -> bool:
    cleaned = re.sub(r"\s+", " ", (text or "").strip().lower()).rstrip(".!?")
    return cleaned in _MISHEARD_SHORT_COMMANDS


def _is_number_overlay_visible(explicit: bool | None) -> bool:
    if explicit is not None:
        return bool(explicit)
    overlay_mod = sys.modules.get("mivi.ui.number_overlay")
    if overlay_mod is None:
        return False
    for attr in ("is_overlay_visible", "is_visible"):
        fn = getattr(overlay_mod, attr, None)
        if callable(fn):
            try:
                return bool(fn())
            except Exception:
                return False
    return False


def route_fast(
    text: str,
    *,
    number_overlay_visible: bool | None = None,
    auto_scroll_active: bool | None = None,
):
    """Return a router plan or None. Disabled plugins are never matched."""
    original = (text or "").strip().rstrip(".!?")
    text = re.sub(r"\s+", " ", (text or "").strip().lower()).rstrip(".!?")
    text = re.sub(r"^please ", "", text)

    def plan(tool, **args):
        return {"reply": "Done.", "actions": [{"tool": tool, "args": args}]}

    def enabled(plugin: str) -> bool:
        return _cfg.is_plugin_enabled(plugin)

    raw = re.sub(r"^please\s+", "", original, flags=re.IGNORECASE)

    # Standby strictly puts Mivi to sleep — never the PC.
    if re.fullmatch(r"(?:sleep|go to sleep|standby|stand by|rest|stop listening)(?: mivi)?", text):
        return {"reply": "Going back to sleep.", "actions": [], "sleep": True}

    # Optional Auto-Scroll routes (zero LLM call; bare stop/cancel/faster/slower only when active).
    if _cfg.is_feature_enabled("auto_scroll"):
        if auto_scroll_active is None:
            try:
                from mivi.tools.auto_scroll import is_active as _is_auto_scroll_active

                scrolling_on = bool(_is_auto_scroll_active())
            except Exception:
                scrolling_on = False
        else:
            scrolling_on = bool(auto_scroll_active)

        if scrolling_on and text in {"stop", "cancel", "pause"}:
            return {
                "reply": "Scrolling stopped.",
                "actions": [{"tool": "auto_scroll", "args": {"action": "stop"}}],
            }
        if text in {"stop scrolling", "stop scroll", "stop auto scroll", "end scrolling", "pause scrolling", "pause scroll"}:
            return plan("auto_scroll", action="stop")
        if text in {
            "auto scroll", "start auto scroll", "start scrolling", "scroll automatically",
            "auto scroll down", "keep scrolling", "keep scrolling down",
            "scroll continuously", "continuous scroll",
        }:
            return plan("auto_scroll", action="start", direction="down")
        if text in {"auto scroll up", "keep scrolling up"}:
            return plan("auto_scroll", action="start", direction="up")
        if text == "auto scroll slow":
            return plan("auto_scroll", action="start", direction="down", speed=1)
        if text == "auto scroll fast":
            return plan("auto_scroll", action="start", direction="down", speed=4)
        auto_spd = re.fullmatch(r"auto scroll(?: (up|down))?(?: at)? speed ([1-5])", text)
        if auto_spd:
            return plan(
                "auto_scroll",
                action="start",
                direction=auto_spd[1] or "down",
                speed=int(auto_spd[2]),
            )
        if text in {"scroll faster", "speed up scrolling"}:
            return plan("auto_scroll", action="faster")
        if text in {"scroll slower", "slow down scrolling"}:
            return plan("auto_scroll", action="slower")
        set_spd = re.fullmatch(r"(?:auto )?scroll speed ([1-5])", text)
        if set_spd:
            return plan("auto_scroll", action="set_speed", speed=int(set_spd[1]))
        if text == "pause scrolling":
            return plan("auto_scroll", action="pause")
        if text in {"resume scrolling", "continue scrolling"}:
            return plan("auto_scroll", action="resume")
        if text in {"reverse scroll", "scroll the other way"}:
            return plan("auto_scroll", action="reverse")
        if scrolling_on and text in {"faster", "speed up"}:
            return plan("auto_scroll", action="faster")
        if scrolling_on and text in {"slower", "slow down"}:
            return plan("auto_scroll", action="slower")

    # Optional Voice Stop: strictly bare "stop" / "cancel" (never intercepts "stop recording", etc.).
    if _cfg.is_feature_enabled("voice_stop") and text in {"stop", "cancel"}:
        return {"reply": "Stopped.", "actions": [], "voice_stop": True}

    # Optional Continuous Dictation routes (zero LLM call).
    if _cfg.is_feature_enabled("dictation"):
        if text in {"start dictation", "begin dictation", "dictation mode"}:
            return {"reply": "Dictating.", "actions": [{"tool": "start_dictation", "args": {}}]}
        if text in {"stop dictation", "end dictation", "exit dictation"}:
            return {"reply": "Dictation stopped.", "actions": [{"tool": "stop_dictation", "args": {}}]}

    # Optional Show Numbers overlay routes (zero LLM call; phonetic near-misses caught before LLM/search).
    if _cfg.is_feature_enabled("show_numbers"):
        overlay_on = _is_number_overlay_visible(number_overlay_visible)
        if text in _SHOW_NUMBERS_PHRASES:
            return plan("show_numbers")
        if text in _HIDE_NUMBERS_CANONICAL or (overlay_on and text in _HIDE_NUMBERS_PHONETIC):
            return plan("hide_numbers")
        if overlay_on:
            num_match = re.fullmatch(
                r"(?:click|press|tap|select|open)(?: on)? (?:number )?(\d{1,3}|[a-z]+)",
                text,
            )
            if num_match:
                num = _parse_overlay_number(num_match[1])
                if num is not None:
                    return plan("click_number", index=num)

    # Browser tab, site-open, URL-navigation, and YouTube controls ALWAYS precede generic open_app/vision.
    if enabled("browser"):
        # (a) Tab actions FIRST (strictly before generic close_app!)
        if re.fullmatch(r"(?:open (?:a )?)?new tab(?: in (?:google )?chrome)?", text):
            return plan("chrome_tab_action", action="new")
        if re.fullmatch(r"close (?:all|every)(?: open)? tabs?(?: in (?:google )?chrome)?", text):
            return plan("chrome_tab_action", action="close_all")
        if re.fullmatch(
            r"close (?:the )?(?:current(?: open)?|this|connect) tab(?: in (?:google )?chrome)?|close tab|close the tab",
            text,
        ):
            return plan("chrome_tab_action", action="close_current")
        tabs = {"switch tab": "next", "next tab": "next", "previous tab": "prev",
                "prev tab": "prev", "new tab": "new", "reopen tab": "reopen"}
        if text in tabs:
            return plan("chrome_tab_action", action=tabs[text])
        if text in {"list chrome tabs", "show chrome tabs"} or re.fullmatch(
            r"(?:what|which|word) tabs(?: are open|\s+open)?|show open tabs|list(?: open)? tabs",
            text,
        ):
            return plan("list_chrome_tabs")
        if re.fullmatch(r"(?:list|show) (?:my )?(?:chrome )?profiles", text):
            return plan("list_chrome_profiles")
        if re.fullmatch(r"(?:switch|change) (?:my |the )?(?:chrome )?profile", text):
            return plan("switch_chrome_profile", profile=None)
        prof_switch = re.fullmatch(
            r"(?:switch|change) (?:to )?(?:my |the )?(?:chrome profile(?: to)? |profile(?: in chrome)?(?: to)? )(.+?)"
            r"|(?:switch|change) to (?:my |the )?(.+?) (?:chrome )?profile",
            raw,
            re.IGNORECASE,
        )
        if prof_switch:
            prof_name = (prof_switch[1] or prof_switch[2]).strip()
            if prof_name and not re.search(r"\b(?:and|then)\b", prof_name, re.IGNORECASE):
                return plan("switch_chrome_profile", profile=prof_name)

        # (b) Direct URL navigation ("type youtube.com and send", "go to github.com")
        url_nav = re.fullmatch(
            r"(?:go to|navigate to|visit) (.+?)|type ([a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/[^\s]*)?)(?: and (?:send|press enter|go|open|submit)| in chrome)?",
            text,
        )
        if url_nav:
            candidate = (url_nav[1] or url_nav[2] or "").strip()
            _skey, surl = _normalize_site_url(candidate)
            if surl:
                return plan("open_url", url=surl)

        # (c) YouTube player controls & card index (BEFORE vision "look at my screen and..." and open_app)
        yt_idx = re.fullmatch(
            r"(?:look at (?:my |the )?screen and )?(?:play|open|click) (?:the )?"
            r"(\d{1,3}(?:st|nd|rd|th)?|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|one|two|three|four|five|six|seven|eight|nine|ten)"
            r"(?: youtube)? (?:video|item)(?: on youtube)?",
            text,
        )
        if yt_idx:
            num = _parse_ordinal_or_int(yt_idx[1])
            if num is not None:
                return plan("play_youtube_index", index=num)
        yt_idx_num = re.fullmatch(r"(?:open|play) (?:youtube )?(?:video|item) (\d{1,3})", text)
        if yt_idx_num:
            return plan("play_youtube_index", index=int(yt_idx_num[1]))
        if re.fullmatch(r"(?:minimize (?:this |the )?video|mini ?player|open mini ?player|enter mini ?player)", text):
            return plan("youtube_control", action="miniplayer")
        if re.fullmatch(r"(?:exit|close|leave) mini ?player|restore (?:this |the )?video", text):
            return plan("youtube_control", action="exit_miniplayer")
        if re.fullmatch(r"(?:full ?screen|enter full ?screen|make (?:this |the )?video full ?screen)", text):
            return plan("youtube_control", action="fullscreen")
        if re.fullmatch(r"(?:exit|leave|close) full ?screen", text):
            return plan("youtube_control", action="exit_fullscreen")
        if re.fullmatch(r"(?:theat(?:er|re) mode|enter theat(?:er|re) mode)", text):
            return plan("youtube_control", action="theater")
        if re.fullmatch(r"(?:default view|exit theat(?:er|re) mode|leave theat(?:er|re) mode)", text):
            return plan("youtube_control", action="default_view")
        if re.fullmatch(r"skip (?:the |this )?ad", text):
            return plan("youtube_control", action="skip_ad")
        fwd = re.fullmatch(r"(?:fast )?(?:forward|skip(?: forward)?)(?: by)? (\d{1,4}) seconds?", text)
        if fwd:
            return plan("youtube_control", action="seek_relative", value=int(fwd[1]))
        rwd = re.fullmatch(r"(?:rewind|go back|skip back|back)(?: by)? (\d{1,4}) seconds?", text)
        if rwd:
            return plan("youtube_control", action="seek_relative", value=-int(rwd[1]))
        jmp_mmss = re.fullmatch(r"(?:jump|seek|skip) to (\d{1,2}):(\d{2})", text)
        if jmp_mmss:
            return plan("youtube_control", action="seek_to", value=int(jmp_mmss[1]) * 60 + int(jmp_mmss[2]))
        jmp_min = re.fullmatch(r"(?:jump|seek|skip) to (\d{1,3}) minutes?(?:(?: and)? (\d{1,2}) seconds?)?", text)
        if jmp_min:
            return plan("youtube_control", action="seek_to", value=int(jmp_min[1]) * 60 + int(jmp_min[2] or 0))
        if re.fullmatch(r"restart (?:this |the )?video|start (?:this |the )?video over", text):
            return plan("youtube_control", action="seek_to", value=0)
        spd = re.fullmatch(r"(?:set )?(?:playback )?speed(?: to)? (\d(?:\.\d{1,2})?)x?", text)
        if spd:
            return plan("youtube_control", action="speed", value=max(0.25, min(2.0, float(spd[1]))))
        if re.fullmatch(r"(?:normal|1x|default) speed", text):
            return plan("youtube_control", action="speed", value=1.0)
        if re.fullmatch(r"double speed|2x speed", text):
            return plan("youtube_control", action="speed", value=2.0)
        if re.fullmatch(r"(?:speed up|play faster|faster)", text):
            return plan("youtube_control", action="speed", value="faster")
        if re.fullmatch(r"(?:slow down|play slower|slower)", text):
            return plan("youtube_control", action="speed", value="slower")
        if re.fullmatch(r"(?:(?:turn on|enable) (?:captions|subtitles)|(?:captions|subtitles) on)", text):
            return plan("youtube_control", action="captions", value="on")
        if re.fullmatch(r"(?:(?:turn off|disable) (?:captions|subtitles)|(?:captions|subtitles) off)", text):
            return plan("youtube_control", action="captions", value="off")
        if re.fullmatch(r"(?:toggle )?(?:captions|subtitles)", text):
            return plan("youtube_control", action="captions", value="toggle")
        if re.fullmatch(r"next video", text):
            return plan("youtube_control", action="next")
        if re.fullmatch(r"(?:previous|last) video", text):
            return plan("youtube_control", action="previous")
        if re.fullmatch(r"like (?:this |the )?video", text):
            return plan("youtube_control", action="like")
        if re.fullmatch(r"dislike (?:this |the )?video", text):
            return plan("youtube_control", action="dislike")
        if re.fullmatch(r"subscribe(?: to (?:this |the )?channel)?", text):
            return plan("youtube_control", action="subscribe")
        if re.fullmatch(r"pause (?:this |the )?video", text):
            return plan("youtube_control", action="pause")
        if re.fullmatch(r"(?:resume|play) (?:this |the )?video", text):
            return plan("youtube_control", action="play")
        if re.fullmatch(r"mute (?:this |the )?video", text):
            return plan("youtube_control", action="mute")
        if re.fullmatch(r"unmute (?:this |the )?video", text):
            return plan("youtube_control", action="unmute")
        if re.fullmatch(r"(?:video|youtube) status", text):
            return plan("youtube_control", action="status")

        # (d) Site-opening phrases SECOND (before generic open_app!)
        open_site = re.fullmatch(r"open (.+)", text)
        if open_site:
            site_arg = open_site[1].strip()
            if not re.search(r"\b(?:and|then)\b", site_arg) and not site_arg.startswith("whatsapp chat"):
                skey, surl = _normalize_site_url(site_arg)
                explicit_web = bool(_WEB_QUALIFIER_RE.search(site_arg) or _DOMAIN_RE.fullmatch(site_arg))
                if surl and skey is not None and (explicit_web or skey not in _DUAL_NATIVE_SITES):
                    return plan("open_url", url=surl)

        if re.fullmatch(r"zoom in", text):
            return plan("zoom", action="in")
        if re.fullmatch(r"zoom out", text):
            return plan("zoom", action="out")
        if re.fullmatch(r"reset zoom", text):
            return plan("zoom", action="reset")
        find_match = re.fullmatch(r"find (.+) on (?:this )?page|find on page (.+)", raw, re.IGNORECASE)
        if find_match:
            return plan("find_on_page", query=(find_match[1] or find_match[2]).strip())
        music = re.fullmatch(r"play (.+) on (spotify|youtube)", original, re.IGNORECASE)
        if music:
            return plan("play_" + music[2].lower(), query=music[1])

    # Custom voice/text macros from macros.yaml execute in <150ms with zero LLM call.
    if enabled("core_os"):
        matched_macro = _macros.match_macro(text)
        if matched_macro is not None:
            return {
                "reply": matched_macro.get("reply") or f"Running {matched_macro['name']}.",
                "actions": [{"tool": "run_macro", "args": {"name": matched_macro["name"]}}],
            }
        if re.fullmatch(r"(?:list|show) (?:my )?macros", text):
            return plan("list_macros")

    if enabled("core_os"):
        type_in = re.fullmatch(
            r"type (?:in|into) (gemini|chatgpt|codex|chrome)\s*[:,]\s*(.+)",
            raw,
            re.IGNORECASE,
        )
        if type_in:
            return plan("type_text", text=type_in[2].strip(), target=type_in[1].lower())
        if re.fullmatch(r"(?:(?:turn on|enable) wi-?fi|wi-?fi on)", text):
            return plan("windows_setting", action="wifi_on")
        if re.fullmatch(r"(?:(?:turn off|disable) wi-?fi|wi-?fi off)", text):
            return plan("windows_setting", action="wifi_off")
        if re.fullmatch(r"(?:(?:turn on|enable) bluetooth|bluetooth on)", text):
            return plan("windows_setting", action="bluetooth_on")
        if re.fullmatch(r"(?:(?:turn off|disable) bluetooth|bluetooth off)", text):
            return plan("windows_setting", action="bluetooth_off")
        if re.fullmatch(r"(?:keep (?:the )?(?:screen|pc|computer|laptop) awake|stay awake|caffeine(?: mode)? on)", text):
            return plan("windows_setting", action="keep_awake_on")
        if re.fullmatch(r"(?:(?:stop|disable|turn off) (?:keep awake|stay awake)|caffeine(?: mode)? off|allow sleep)", text):
            return plan("windows_setting", action="keep_awake_off")
        if re.fullmatch(r"(?:turn off (?:the )?(?:display|screen|monitor)|screen off|display off)", text):
            return plan("windows_setting", action="display_off")
        if re.fullmatch(r"(?:(?:turn on|enable) )?(?:do not disturb|dnd)(?: on)?", text):
            return plan("windows_setting", action="dnd_on")
        if re.fullmatch(r"(?:turn off|disable) (?:do not disturb|dnd)|(?:do not disturb|dnd) off", text):
            return plan("windows_setting", action="dnd_off")
        if re.fullmatch(r"mute (?:my |the )?(?:mic|microphone)", text):
            return plan("windows_setting", action="mic_mute")
        if re.fullmatch(r"unmute (?:my |the )?(?:mic|microphone)", text):
            return plan("windows_setting", action="mic_unmute")
        if re.fullmatch(r"(?:start recording with audio|record (?:my )?screen with (?:mic|audio))", text):
            return plan("screen_recorder", action="start", mode="full", with_audio=True)
        if re.fullmatch(r"record (?:this|the|active|current) window(?: with (?:mic|audio))?", text):
            return plan("screen_recorder", action="start", mode="active", with_audio="with " in text)
        if re.fullmatch(r"(?:start screen recording|record (?:my )?screen)", text):
            return plan("screen_recorder", action="start", mode="full", with_audio=False)
        if re.fullmatch(r"(?:stop screen recording|stop recording|turn off screen recording)", text):
            return plan("screen_recorder", action="stop")
        if re.fullmatch(r"record (?:a )?(?:region|screen area|area)", text):
            return plan("screen_recorder", action="region")
        if re.fullmatch(r"open (?:the )?(?:last|latest|most recent) recording", text):
            return plan("screen_recorder", action="open_latest")
        if re.fullmatch(r"(?:start|record) (?:a )?voice memo", text):
            return plan("voice_memo", action="start")
        if re.fullmatch(r"stop (?:the )?voice memo", text):
            return plan("voice_memo", action="stop")
        if re.fullmatch(r"transcribe (?:the )?(?:last|latest|most recent) voice memo", text):
            return plan("voice_memo", action="transcribe_last")
        if re.fullmatch(r"(?:region screenshot|snip screen|snipping tool|take a region screenshot)", text):
            return plan("screen_utility", action="region_snip")
        if re.fullmatch(r"(?:pick color|pick colour|color under cursor|colour under cursor|what colou?r is this)", text):
            return plan("screen_utility", action="pick_color")
        if re.fullmatch(r"(?:copy|extract) text from (?:the |my )?screen", text):
            return plan("screen_utility", action="copy_text")
        if re.fullmatch(r"lock (?:the |my )?(?:screen|computer|pc|laptop)", text):
            return plan("windows_setting", action="lock_screen")
        if re.fullmatch(r"(?:put (?:the |my )?(?:computer|pc|laptop) to sleep|sleep (?:the |my )?(?:computer|pc|laptop))", text):
            return plan("windows_setting", action="sleep")
        if re.fullmatch(r"(?:restart|reboot) (?:the |my )?(?:computer|pc|laptop)", text):
            return plan("windows_setting", action="restart")
        if re.fullmatch(r"(?:shut ?down|power off) (?:the |my )?(?:computer|pc|laptop)", text):
            return plan("windows_setting", action="shutdown")
        start_search = re.fullmatch(r"search start(?: menu)? for (.+)|open (.+) from start(?: menu)?", raw, re.IGNORECASE)
        if start_search:
            return plan("open_via_start_search", app_name=(start_search[1] or start_search[2]).strip())
        if re.fullmatch(r"(?:arrange|tile) (?:my |the )?windows", text):
            return plan("arrange_windows", mode="auto")
        if re.fullmatch(r"(?:split screen|split windows|tile split)", text):
            return plan("arrange_windows", mode="split")
        if re.fullmatch(r"(?:grid layout|grid windows|tile grid)", text):
            return plan("arrange_windows", mode="grid")
        if re.fullmatch(r"(?:open )?task view", text):
            return plan("task_view")
        if re.fullmatch(r"(?:open )?snap layouts?", text):
            return plan("snap_layout")
        if re.fullmatch(r"(?:show|toggle) desktop", text):
            return plan("show_desktop")
        if re.fullmatch(r"minimize all(?: windows)?", text):
            return plan("minimize_all")
        if re.fullmatch(r"(?:previous|last|next|switch) window|alt tab", text):
            return plan("previous_window")
        vd = re.fullmatch(r"(new|next|prev|previous|close) (?:virtual )?desktop", text)
        if vd:
            return plan("virtual_desktop", action="prev" if vd[1] == "previous" else vd[1])
        if re.fullmatch(r"(?:open )?quick settings", text):
            return plan("open_windows_panel", panel="quick_settings")
        if re.fullmatch(r"(?:open )?notifications(?: center| panel)?", text):
            return plan("open_windows_panel", panel="notifications")
        if re.fullmatch(r"(?:open )?(?:sound output|audio output)(?: panel| switcher)?", text):
            return plan("open_windows_panel", panel="sound_output")
        if re.fullmatch(r"(?:open )?clipboard(?: history| panel)?", text):
            return plan("open_windows_panel", panel="clipboard")
        pin_match = re.fullmatch(r"(pin|unpin)(?: (?:this|active|current) window| (.+))?", text)
        if pin_match and pin_match[0] in text:
            target_name = pin_match[2].strip() if pin_match[2] else None
            return plan("pin_window", name=target_name, pin=pin_match[1] == "pin")
        kill_match = re.fullmatch(r"force (?:kill|close|quit) (.+)", text)
        if kill_match:
            return plan("force_kill_app", name=kill_match[1].strip())
        if re.fullmatch(r"what did they(?: just)? say", text):
            return plan("listen_system_audio", seconds=15, summarize=False)
        sys_audio = re.fullmatch(
            r"(summarize|transcribe|capture) (?:the )?last (\d{1,3}) seconds? of (?:system|meeting) audio",
            text,
        )
        if sys_audio:
            return plan("listen_system_audio", seconds=int(sys_audio[2]), summarize=sys_audio[1] == "summarize")

    if enabled("vision"):
        if re.fullmatch(r"(?:look at (?:my |the )?screen|what(?:'s| is) on my screen|describe (?:my |the )?screen)", text):
            return plan("describe_screen", question="What is on my screen?")
        app_chat = re.fullmatch(
            r"switch to (?:my |the )?(previous|last|recent) (gemini|chatgpt|codex) chat"
            r"|switch to (?:my |the )?(gemini|chatgpt|codex) chat(?: named| called)? (.+)"
            r"|switch to (?:my |the )?(.+?) chat in (gemini|chatgpt|codex)",
            raw,
            re.IGNORECASE,
        )
        if app_chat:
            if app_chat[1] and app_chat[2]:
                return plan("switch_app_chat", app=app_chat[2].lower(), target=app_chat[1].lower() + " chat")
            if app_chat[3] and app_chat[4]:
                return plan("switch_app_chat", app=app_chat[3].lower(), target=app_chat[4].strip())
            if app_chat[5] and app_chat[6]:
                return plan("switch_app_chat", app=app_chat[6].lower(), target=app_chat[5].strip())
        click_match = re.fullmatch(
            r"(?:look at (?:my |the )?screen and )?(double |right )?click (?:on )?(?:the )?(.+)",
            raw,
            re.IGNORECASE,
        )
        if click_match and not re.search(r"\b(?:and|then)\b", click_match[2], re.IGNORECASE):
            modifier = (click_match[1] or "").strip().lower()
            return plan(
                "look_and_click",
                target=click_match[2].strip(),
                double_click=modifier == "double",
                right_click=modifier == "right",
            )

    if enabled("files"):
        folder_open = re.fullmatch(r"open (?:my |the )?(downloads|desktop|documents|workspace)(?: folder)?", text)
        if folder_open:
            return plan("open_folder", folder=folder_open[1])
        sum_latest = re.fullmatch(
            r"summarize (?:the |my )?(latest|last|most recent) (pdf|docx|word doc|excel|xlsx|csv|file|image|screenshot)(?: in (downloads|desktop|documents|workspace))?",
            text,
        )
        if sum_latest:
            spec = f"latest {sum_latest[2]}" + (f" in {sum_latest[3]}" if sum_latest[3] else "")
            return plan("read_and_summarize_file", path_or_latest=spec)
        row_match = re.fullmatch(
            r"(?:read|show|get) row (\d+) of (?:this |the |my )?(?:excel|xlsx|spreadsheet|csv)(?: sheet| file)?",
            text,
        )
        if row_match:
            return plan("read_and_summarize_file", path_or_latest="latest excel", question=f"read row {row_match[1]}")
        if re.fullmatch(r"empty (?:the |my )?recycle bin", text):
            return plan("empty_recycle_bin")
        if re.fullmatch(r"undo (?:the )?(?:last )?(?:file )?(?:move|organize|organization|file action)", text):
            return plan("undo_last_file_action")

    if enabled("gmail_calendar"):
        if re.fullmatch(r"(?:list|check|read|show) (?:my )?unread (?:emails|gmail)", text):
            return plan("gmail_list_unread", max_results=5)
        if re.fullmatch(r"(?:list|show|check) (?:my )?(?:upcoming )?(?:calendar )?events", text):
            return plan("cal_list_events", max_results=10, days=7)

    if enabled("whatsapp_experimental"):
        wa_read_count = re.fullmatch(
            r"(?:read|show|get|check) (?:the )?last (\d{1,2}) (?:whatsapp )?messages? from (.+?)(?: on whatsapp)?",
            raw,
            re.IGNORECASE,
        )
        if wa_read_count and not re.search(
            r"\b(?:and|then)\s+(?:summarize|reply|draft|send|tell|ask)\b",
            wa_read_count[2],
            re.IGNORECASE,
        ):
            return plan("wa_read_messages", contact_or_group=wa_read_count[2].strip(), count=int(wa_read_count[1]))
        wa_read = re.fullmatch(
            r"(?:read|show|check) (?:my |the )?whatsapp(?: messages)? from (.+)"
            r"|(?:read|show|check) (?:the )?messages? from (.+) on whatsapp",
            raw,
            re.IGNORECASE,
        )
        if wa_read:
            contact = (wa_read[1] or wa_read[2]).strip()
            if not re.search(r"\b(?:and|then)\s+(?:summarize|reply|draft|send|tell|ask)\b", contact, re.IGNORECASE):
                return plan("wa_read_messages", contact_or_group=contact, count=10)
        wa_draft = re.fullmatch(
            r"draft (?:a )?whatsapp(?: message)? to (.+?)\s*(?:saying|that|:)\s+(.+)",
            raw,
            re.IGNORECASE,
        )
        if wa_draft:
            return plan("wa_draft_message", contact_or_group=wa_draft[1].strip(), text=wa_draft[2].strip())
        if re.fullmatch(r"send (?:that|the|my) whatsapp (?:message|draft)", text):
            return plan("wa_send_confirmed_message")
        wa_send = re.fullmatch(
            r"send (?:a )?whatsapp(?: message)? to (.+?)\s*(?:saying|that|:)\s+(.+)",
            raw,
            re.IGNORECASE,
        )
        if wa_send:
            return plan("wa_send_confirmed_message", contact_or_group=wa_send[1].strip(), text=wa_send[2].strip())
        wa_call = re.fullmatch(
            r"(video )?call (.+) on whatsapp|whatsapp (video )?call (.+)",
            raw,
            re.IGNORECASE,
        )
        if wa_call:
            contact = (wa_call[2] or wa_call[4]).strip()
            is_video = bool(wa_call[1] or wa_call[3])
            return plan("wa_start_call", contact_or_group=contact, video=is_video)
        wa_open = re.fullmatch(
            r"open (?:whatsapp chat with|whatsapp for) (.+)|open (.+) on whatsapp",
            raw,
            re.IGNORECASE,
        )
        if wa_open:
            contact = (wa_open[1] or wa_open[2]).strip()
            return plan("wa_open_chat", contact_or_group=contact)

    if enabled("personal"):
        if text in {"journal entry", "start journal entry"}:
            return {"reply": "What would you like to journal?", "actions": [], "capture": "journal"}
        journal = re.fullmatch(r"(?:journal entry|log journal|journal)\s*:?\s+(.+)", raw, re.IGNORECASE)
        if journal:
            return plan("log_journal", text=journal[1])
        workout = re.fullmatch(r"(?:log workout|workout log)\s*:?\s+(.+)", raw, re.IGNORECASE)
        if workout:
            return plan("log_workout", entry=workout[1])
        expense = re.fullmatch(r"log expense (\d+(?:\.\d{1,2})?) (?:for |on )?(.+)", raw, re.IGNORECASE)
        if expense:
            return plan("log_expense", amount=expense[1], item=expense[2])
        if text in {"expense summary", "spending today", "today's spending"}:
            return plan("expense_summary", period="today")
        summary = re.fullmatch(r"(?:expense summary|spending) (today|this week|this month|this year|all)", text)
        if summary:
            return plan("expense_summary", period=summary[1])
        listing = re.fullmatch(r"(?:read|show) (?:my )?(reading|watchlist|packing|todo)(?: list)?", text)
        if listing:
            return plan("read_list", list_name=listing[1])
        add = re.fullmatch(r"add (.+) to (?:my |the )?(reading|watchlist|packing|todo)(?: list)?", raw, re.IGNORECASE)
        if add:
            return plan("add_to_list", list_name=add[2].lower(), item=add[1])
        practice = re.fullmatch(r"start bansuri practice(?: for (\d+(?:\.\d+)?) minutes?)?", text)
        if practice:
            return plan("start_bansuri_practice", minutes=float(practice[1]) if practice[1] else 30)
        if text == "night mode":
            return plan("night_mode")
        if text in {"explain this", "explain selected text"}:
            return plan("explain_or_translate_selected", mode="explain")
        if text in {"translate this", "translate to english", "translate selected text"}:
            return plan("explain_or_translate_selected", mode="translate")
        if text in {"morning brief", "morning briefing", "give me my morning brief"}:
            return plan("morning_brief")
        if text in {"list reminders", "show reminders", "list my reminders"}:
            return plan("list_reminders")
        reminder = re.fullmatch(r"remind me in (\d+(?:\.\d+)?) minutes? (?:to )?(.+)", original, re.IGNORECASE)
        if reminder:
            return plan("add_reminder", text=reminder[2], minutes_from_now=float(reminder[1]))

    if enabled("core_os"):
        keys = {"press enter": "enter", "undo": "ctrl+z", "copy": "ctrl+c",
                "paste": "ctrl+v", "select all": "ctrl+a"}
        if text in keys:
            return plan("press_key", key=keys[text])
        if text in {"scroll up", "scroll down", "scroll left", "scroll right"}:
            return plan("scroll", direction=text.split()[-1], amount=5)
        scroll_small = re.fullmatch(r"scroll (up|down|left|right) (?:a bit|slightly|a little)", text)
        if scroll_small:
            return plan("scroll", direction=scroll_small[1], amount=2)
        scroll_large = re.fullmatch(r"scroll (up|down|left|right) (?:a lot|more)", text)
        if scroll_large:
            return plan("scroll", direction=scroll_large[1], amount=10)
        if re.fullmatch(r"scroll (?:all the way )?(?:to (?:the )?)?bottom|scroll to end", text):
            return plan("scroll", direction="bottom")
        if re.fullmatch(r"scroll (?:all the way )?(?:to (?:the )?)?top|scroll to start", text):
            return plan("scroll", direction="top")
        if text in {"page down", "page up"}:
            return plan("scroll", direction=text.replace(" ", "_"))
        paste_new = re.fullmatch(
            r"take (?:a )?screenshot and paste(?: it)?(?: (?:in|into|to) (.+))?",
            text,
        )
        if paste_new:
            tgt = paste_new[1].strip() if paste_new[1] else None
            return plan("paste_screenshot", target=tgt, reuse_clipboard=False)
        paste_sc = re.fullmatch(
            r"paste (?:the )?screenshot(?: (?:here|(?:in|into|to) (.+)))?",
            text,
        )
        if paste_sc:
            tgt = paste_sc[1].strip() if paste_sc[1] else None
            return plan("paste_screenshot", target=tgt, reuse_clipboard=True)
        media = {"play": "play", "pause": "pause", "next song": "next",
                 "previous song": "prev", "mute": "mute"}
        if text in media:
            action = media[text]
            return plan("toggle_mute") if action == "mute" else plan("media_control", action=action)
        match = re.fullmatch(r"(?:launch|open|start) (?:the )?(coding|writing) workspace", text)
        if match:
            return plan("launch_workspace", name=match[1])
        match = re.fullmatch(r"volume (\d{1,3})(?: percent|%)?", text)
        if match and 0 <= int(match[1]) <= 100:
            return plan("set_volume", level=int(match[1]))
        match = re.fullmatch(r"(open|close|switch to|switch|focus|minimize|maximize|snap left|snap right) (.+)", text)
        if match:
            verb, target_raw = match[1], match[2].strip()
            name = _canonical(re.sub(r"^(?:the|my)\s+", "", target_raw))
            if verb in {"focus", "switch to", "switch"} and name in {"window", "app", "this", "that", "it", "active window"}:
                return {"reply": "Which app should I focus?", "actions": []}
            if verb == "focus" and not re.search(r"\b(?:and|then)\b", name):
                return plan("focus_window", name=name)
            if enabled("browser") and name in WEBSITES and name not in _DUAL_NATIVE_SITES:
                if verb == "open":
                    return plan("open_url", url=WEBSITES[name])
                if verb in {"close", "switch to", "switch"}:
                    return plan("chrome_tab_action", action="close" if verb == "close" else "switch", target=name)
            if enabled("browser") and verb == "close" and (
                name.endswith(" tab")
                or name.endswith(" tabs")
                or name in {
                    "tab", "this tab", "current tab", "current open tab",
                    "the tab", "all tabs", "all open tabs", "connect tab", "the connect tab",
                }
            ):
                if name in {"all tabs", "all open tabs", "every tab"}:
                    return plan("chrome_tab_action", action="close_all")
                tab_target = re.sub(r"\s*tabs?$", "", name).strip()
                if not tab_target or tab_target in {"this", "current", "current open", "the", "connect", "the connect"}:
                    return plan("chrome_tab_action", action="close_current")
                return plan("chrome_tab_action", action="close", target=tab_target)
            if verb in {"open", "close"}:
                if verb == "close" and name in {
                    "all tabs", "all open tabs", "current tab", "current open tab",
                    "this tab", "the tab", "connect tab", "the connect tab",
                }:
                    return {"reply": "Which Chrome tab should I close?", "actions": []}
                if re.search(r"\b(?:and|then)\b", name) or name.startswith(("http://", "https://")):
                    return None
                if enabled("browser") and verb == "close" and re.fullmatch(r"[a-z0-9-]+\.[a-z]{2,}(?:/.*)?", name):
                    return plan("chrome_tab_action", action="close", target=name)
                if verb == "open" and enabled("browser"):
                    _sk, surl = _normalize_site_url(target_raw)
                    explicit_web = bool(_WEB_QUALIFIER_RE.search(target_raw) or _DOMAIN_RE.fullmatch(target_raw.strip()))
                    if surl and (explicit_web or _sk not in _DUAL_NATIVE_SITES):
                        return plan("open_url", url=surl)
                if verb == "open" and re.fullmatch(r"[a-z0-9-]+\.[a-z]{2,}(?:/.*)?", name):
                    return None
                return plan("open_app" if verb == "open" else "close_app", name=name)
            if name not in APPS:
                return None
            if verb in {"switch to", "switch"}:
                return plan("switch_app", name=name)
            if verb.startswith("snap "):
                return plan("snap_window", name=name, side=verb.split()[-1])
            return plan("window_action", name=name, action=verb)
    return None
