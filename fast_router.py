"""Local, conservative, plugin-gated command matching. Unmatched speech goes to the LLM."""
from __future__ import annotations

import re

import config as _cfg
import macros as _macros

ALIASES = {
    "anti gravity": "antigravity", "krum": "chrome", "grow": "chrome",
    "code ex": "codex", "vs code": "vscode", "visual studio code": "vscode",
    "google chrome": "chrome", "note pad": "notepad", "file explorer": "explorer",
    "chat gpt": "chatgpt",
}
APPS = frozenset({"chrome", "vscode", "antigravity", "notepad", "explorer", "terminal",
                  "calculator", "spotify", "gemini", "chatgpt", "codex"})
WEBSITES = {"youtube": "https://www.youtube.com/"}


def _canonical(text):
    from native_apps import normalize_app_key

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


def route_fast(text: str):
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
        if re.fullmatch(r"(?:previous|last) window|alt tab", text):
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

    if enabled("browser"):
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
        if re.fullmatch(r"zoom in", text):
            return plan("zoom", action="in")
        if re.fullmatch(r"zoom out", text):
            return plan("zoom", action="out")
        if re.fullmatch(r"reset zoom", text):
            return plan("zoom", action="reset")
        find_match = re.fullmatch(r"find (.+) on (?:this )?page|find on page (.+)", raw, re.IGNORECASE)
        if find_match:
            return plan("find_on_page", query=(find_match[1] or find_match[2]).strip())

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

    if enabled("browser"):
        tabs = {"next tab": "next", "previous tab": "prev", "new tab": "new",
                "close tab": "close", "reopen tab": "reopen"}
        if text in tabs:
            return plan("chrome_tab_action", action=tabs[text])
        if text in {"list chrome tabs", "show chrome tabs"}:
            return plan("list_chrome_tabs")
        music = re.fullmatch(r"play (.+) on (spotify|youtube)", original, re.IGNORECASE)
        if music:
            return plan("play_" + music[2].lower(), query=music[1])
        match = re.fullmatch(r"(?:open|play) (?:youtube )?(?:video|item) (\d{1,3})", text)
        if match:
            return plan("open_youtube_item", index=int(match[1]))

    if enabled("core_os"):
        keys = {"press enter": "enter", "undo": "ctrl+z", "copy": "ctrl+c",
                "paste": "ctrl+v", "select all": "ctrl+a"}
        if text in keys:
            return plan("press_key", key=keys[text])
        if text in {"scroll up", "scroll down"}:
            return plan("scroll", direction=text.split()[-1])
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
        match = re.fullmatch(r"(open|close|switch to|focus|minimize|maximize|snap left|snap right) (.+)", text)
        if match:
            verb, target_raw = match[1], match[2].strip()
            name = _canonical(re.sub(r"^(?:the|my)\s+", "", target_raw))
            if verb == "focus" and not re.search(r"\b(?:and|then)\b", name):
                return plan("focus_window", name=name)
            if enabled("browser") and name in WEBSITES:
                if verb == "open":
                    return plan("chrome_tab_action", action="new", target=WEBSITES[name])
                if verb in {"close", "switch to"}:
                    return plan("chrome_tab_action", action="close" if verb == "close" else "switch", target=name)
            if enabled("browser") and verb == "close" and (
                name.endswith(" tab") or name in {"tab", "this tab", "current tab"}
            ):
                tab_target = re.sub(r"\s*tab$", "", name).strip()
                if not tab_target or tab_target in {"this", "current"}:
                    return plan("chrome_tab_action", action="close")
                return plan("chrome_tab_action", action="close", target=tab_target)
            if verb in {"open", "close"}:
                if re.search(r"\b(?:and|then)\b", name) or name.startswith(("http://", "https://")):
                    return None
                if enabled("browser") and verb == "close" and re.fullmatch(r"[a-z0-9-]+\.[a-z]{2,}(?:/.*)?", name):
                    return plan("chrome_tab_action", action="close", target=name)
                if verb == "open" and re.fullmatch(r"[a-z0-9-]+\.[a-z]{2,}(?:/.*)?", name):
                    return None
                return plan("open_app" if verb == "open" else "close_app", name=name)
            if name not in APPS:
                return None
            if verb == "switch to":
                return plan("switch_app", name=name)
            if verb.startswith("snap "):
                return plan("snap_window", name=name, side=verb.split()[-1])
            return plan("window_action", name=name, action=verb)
    return None
