"""Domain-filtered, plugin-gated tool registry keeping LLM prompts compact and modular."""

from __future__ import annotations

import re
from typing import Any

import config as _cfg
from logger_setup import get_logger

log = get_logger("router")

CORE_FALLBACK_TOOLS: tuple[str, ...] = ("open_app", "switch_app", "type_text", "describe_screen")

_COMMS_TOOL_PLUGINS: dict[str, str] = {
    "wa_open_chat": "whatsapp_experimental",
    "wa_read_messages": "whatsapp_experimental",
    "wa_draft_message": "whatsapp_experimental",
    "wa_send_confirmed_message": "whatsapp_experimental",
    "wa_start_call": "whatsapp_experimental",
    "gmail_list_unread": "gmail_calendar",
    "gmail_read": "gmail_calendar",
    "gmail_draft": "gmail_calendar",
    "gmail_send": "gmail_calendar",
    "cal_list_events": "gmail_calendar",
    "cal_add_event": "gmail_calendar",
    "telegram_send": "slack_telegram",
    "slack_send": "slack_telegram",
    "listen_system_audio": "core_os",
}


def _build_domain_schemas() -> dict[str, dict[str, str]]:
    apps = ", ".join(sorted(_cfg.APP_MAP.keys()))
    dirs = ", ".join(str(p) for p in _cfg.ALLOWED_DIRS)
    projects = ", ".join(_cfg.PROJECTS_MAP) or "(none configured in config.yaml)"
    return {
        "core_os": {
            "open_app": f'{{"name": string}}  (opens ANY installed Windows 11/Store app, Settings page, system tool, or shortcut: {apps})',
            "close_app": '{"name": string}  (closes ANY matching desktop, UWP/Store, or system app)',
            "switch_app": '{"name": string}',
            "focus_window": '{"name": string}  (reliably focuses a matching visible Windows 11 window)',
            "window_action": '{"name": string, "action": "minimize"|"maximize"|"restore"}',
            "snap_window": '{"name": string, "side": "left"|"right"}',
            "arrange_windows": '{"mode": "auto"|"split"|"grid"}',
            "launch_workspace": '{"name": string}  (runs a matching workspace macro)',
            "run_macro": '{"name": string}  (runs a custom macro from macros.yaml)',
            "list_macros": '{}  (lists custom macros from macros.yaml)',
            "task_view": '{}  (Win+Tab)',
            "snap_layout": '{}  (Win+Z)',
            "virtual_desktop": '{"action": "new"|"next"|"prev"|"close"}',
            "show_desktop": '{}  (Win+D)',
            "minimize_all": '{}  (Win+M)',
            "pin_window": '{"name": optional string, "pin": optional bool}',
            "previous_window": '{}  (Alt+Tab)',
            "open_windows_panel": '{"panel": "quick_settings"|"notifications"|"sound_output"|"clipboard"}',
            "open_via_start_search": '{"app_name": string}',
            "force_kill_app": '{"name": string}  (ALWAYS requires confirmation)',
            "windows_setting": '{"action": "wifi_on"|"wifi_off"|"bluetooth_on"|"bluetooth_off"|"lock_screen"|"sleep"|"restart"|"shutdown"}  (sleep/restart/shutdown require explicit PC mention + confirmation)',
            "type_text": '{"text": string, "press_enter": optional bool, "target": optional string}',
            "press_key": '{"key": string}',
            "scroll": '{"direction": "up"|"down"}',
            "paste_from_history": '{"index": integer}  (1 is most recent)',
            "take_screenshot": '{"mode": "full"|"active", "save": optional bool}',
            "paste_screenshot": '{"app": optional string, "mode": "full"|"active", "press_enter": optional bool}',
            "paste_last_screenshot": '{"app": optional string, "press_enter": optional bool}',
            "system_status": '{}',
            "set_volume": '{"level": number}  (0-100)',
            "toggle_mute": '{}',
            "media_key": '{"action": "play_pause"|"next"|"prev"}',
            "media_control": '{"action": "play"|"pause"|"next"|"prev"}',
            "set_brightness": '{"level": number}  (0-100)',
            "set_timer": '{"minutes": number, "label": optional string}',
            "standby": '{}  (puts MIVI to sleep/standby; NEVER puts the PC to sleep)',
            "quit_assistant": '{}',
        },
        "browser": {
            "chrome_tab_action": '{"action": "new"|"close"|"next"|"prev"|"reopen"|"switch"|"url", "target": optional string}',
            "open_url": '{"url": string}  (full https:// URL)',
            "list_chrome_tabs": '{}',
            "play_youtube": '{"query": string}',
            "open_youtube_item": '{"index": integer}',
            "click_dom_target": '{"target": optional string, "index": optional integer}',
            "get_page_summary_text": '{"max_chars": optional integer}',
            "play_spotify": '{"query": string}',
            "find_on_page": '{"query": string}',
            "zoom": '{"action": "in"|"out"|"reset"}',
        },
        "files": {
            "search_files": f'{{"query": string, "folder": optional string}}  (allowed: desktop, downloads, documents, or inside: {dirs})',
            "list_folder": '{"folder": string}',
            "open_folder": '{"folder": string}',
            "recent_files": '{"folder": optional string, "count": optional integer}',
            "open_latest_file": '{"folder": optional string, "ext": optional string}',
            "open_file": '{"path": string, "app": optional string}',
            "move_file": '{"src": string, "dst_folder": string}',
            "organize_folder": '{"folder": string, "dry_run": bool}',
            "trash_file": '{"path": string}  (moves to Recycle Bin; ALWAYS requires confirmation)',
            "empty_recycle_bin": '{}  (ALWAYS requires confirmation)',
            "read_and_summarize_file": '{"path_or_latest": string, "question": optional string}',
            "undo_last_file_action": '{}  (undoes last move_file or organize_folder)',
        },
        "comms": {
            "wa_open_chat": '{"contact_or_group": string}',
            "wa_read_messages": '{"contact_or_group": string, "count": optional integer}',
            "wa_draft_message": '{"contact_or_group": string, "text": string}',
            "wa_send_confirmed_message": '{"contact_or_group": optional string, "text": optional string}  (ALWAYS requires confirmation)',
            "wa_start_call": '{"contact_or_group": string, "video": optional bool}',
            "gmail_list_unread": '{"max_results": optional integer}',
            "gmail_read": '{"message_id": string}',
            "gmail_draft": '{"to": string, "subject": string, "body": string}',
            "gmail_send": '{"to": string, "subject": string, "body": string}  (ALWAYS requires confirmation)',
            "cal_list_events": '{"max_results": optional integer, "days": optional integer}',
            "cal_add_event": '{"summary": string, "start_iso": string, "end_iso": optional string, "description": optional string}',
            "telegram_send": '{"chat_id": string, "text": string}  (ALWAYS requires confirmation)',
            "slack_send": '{"channel": string, "text": string}  (ALWAYS requires confirmation)',
            "listen_system_audio": '{"seconds": optional number, "summarize": optional bool}',
        },
        "dev": {
            "open_project": f'{{"name": string}}  (mapped: {projects})',
            "git_status": '{"project": string}',
            "git_quick_commit": '{"project": string, "message": string}  (requires confirmation)',
            "kill_port": '{"port": integer}  (requires confirmation)',
        },
        "personal": {
            "save_note": '{"text": string, "title": optional string}',
            "open_notepad_and_write": '{"text": string}',
            "log_journal": '{"text": string}',
            "log_workout": '{"entry": string}',
            "log_expense": '{"amount": number, "item": string, "category": optional string}',
            "expense_summary": '{"period": "today"|"week"|"month"|"year"|"all"}',
            "add_to_list": '{"list_name": "reading"|"watchlist"|"packing"|"todo", "item": string}',
            "read_list": '{"list_name": "reading"|"watchlist"|"packing"|"todo"}',
            "start_bansuri_practice": '{"minutes": number}',
            "night_mode": '{"sleep": optional bool}',
            "add_reminder": '{"text": string, "minutes_from_now": number}',
            "list_reminders": '{}',
            "morning_brief": '{}',
            "explain_or_translate_selected": '{"mode": "explain"|"translate"}',
            "transform_selected_text": '{"instruction": string}',
            "insert_snippet": '{"name": string}',
        },
        "vision": {
            "uia_list_elements": '{"max_depth": optional integer, "limit": optional integer}  (local Windows UIA inspection)',
            "uia_find_element": '{"target": string}  (fuzzy match Name/AutomationId locally)',
            "uia_click": '{"target": string, "double_click": optional bool, "right_click": optional bool}  (local UIA click; risky targets require confirmation)',
            "uia_fill_field": '{"field_name": string, "value": string}  (local UIA EditControl fill)',
            "describe_screen": '{"question": optional string}',
            "look_and_click": '{"target": string, "double_click": optional bool, "right_click": optional bool}  (tries local UIA first, then Vision; risky targets require confirmation)',
            "drag_and_drop": '{"from_target": string, "to_target": string}',
            "fill_form_visually": '{"fields": object}  (tries local UIA first, then Vision; never pass passwords/OTPs/card details)',
            "switch_app_chat": '{"app": "gemini"|"chatgpt"|"codex", "target": string}',
        },
    }


DOMAIN_SCHEMAS: dict[str, dict[str, str]] = _build_domain_schemas()
TOOL_TO_DOMAIN: dict[str, str] = {
    tool: domain
    for domain, tools_map in DOMAIN_SCHEMAS.items()
    for tool in tools_map
}
TOOL_TO_PLUGIN: dict[str, str] = {
    tool: (_COMMS_TOOL_PLUGINS[tool] if domain == "comms" else domain)
    for domain, tools_map in DOMAIN_SCHEMAS.items()
    for tool in tools_map
}
ALL_TOOLS: set[str] = set(TOOL_TO_DOMAIN.keys())


def is_tool_enabled(tool_name: str) -> bool:
    """Return True if the tool's owning plugin is enabled in config.yaml."""
    plugin = TOOL_TO_PLUGIN.get(tool_name)
    if not plugin:
        return False
    return _cfg.is_plugin_enabled(plugin)


def get_enabled_tools() -> set[str]:
    """Return the set of tool names whose owning plugin is currently enabled."""
    return {tool for tool in TOOL_TO_PLUGIN if is_tool_enabled(tool)}


def get_enabled_domain_schemas() -> dict[str, dict[str, str]]:
    """Return freshly built schemas filtered strictly to enabled plugins."""
    raw = _build_domain_schemas()
    enabled: dict[str, dict[str, str]] = {}
    for domain, tools_map in raw.items():
        filtered = {tool: schema for tool, schema in tools_map.items() if is_tool_enabled(tool)}
        if filtered:
            enabled[domain] = filtered
    return enabled


_DOMAIN_KEYWORDS: dict[str, re.Pattern[str]] = {
    "browser": re.compile(
        r"\b(?:tab|tabs|chrome|browser|url|website|youtube|video|spotify|song|music|zoom|find on page|google\.com|http)\b",
        re.IGNORECASE,
    ),
    "files": re.compile(
        r"\b(?:file|files|folder|downloads?|desktop|documents?|pdf|docx|word doc|excel|xlsx|csv|spreadsheet|"
        r"search|move|organize|trash|delete|recycle bin|undo|summarize|latest download)\b",
        re.IGNORECASE,
    ),
    "dev": re.compile(
        r"\b(?:git|commit|status|repo|project|port|kill port|vscode|vs code|antigravity)\b",
        re.IGNORECASE,
    ),
    "personal": re.compile(
        r"\b(?:note|notes|notepad|journal|workout|expense|expenses|spending|reading list|watchlist|packing|"
        r"todo|to-do|list|bansuri|practice|night mode|remind|reminder|reminders|morning brief|explain|translate|"
        r"grammar|rewrite|snippet)\b",
        re.IGNORECASE,
    ),
    "vision": re.compile(
        r"\b(?:screen|look|click|double click|right click|drag|drop|form|fill|button|checkbox|icon|"
        r"previous chat|gemini chat|chatgpt chat|codex chat)\b",
        re.IGNORECASE,
    ),
    "core_os": re.compile(
        r"\b(?:open|close|switch|focus|minimize|maximize|restore|snap|arrange|tile|split|grid|task view|"
        r"virtual desktop|pin|unpin|volume|mute|brightness|timer|screenshot|paste|clipboard|copy|type|press|"
        r"scroll|wifi|wi-fi|bluetooth|lock|restart|shutdown|shut down|sleep|standby|rest|cpu|ram|battery|"
        r"force kill|quick settings|notifications|sound output|alt tab|settings|workspace|macro|macros|"
        r"what did they|system audio|meeting audio)\b",
        re.IGNORECASE,
    ),
}

_COMMS_PLUGIN_KEYWORDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("whatsapp_experimental", re.compile(r"\b(?:whatsapp|wa|draft|call)\b", re.IGNORECASE)),
    ("gmail_calendar", re.compile(r"\b(?:email|emails|gmail|inbox|unread|calendar|event|events|meeting)\b", re.IGNORECASE)),
    ("slack_telegram", re.compile(r"\b(?:telegram|slack)\b", re.IGNORECASE)),
    ("core_os", re.compile(r"\b(?:what did they|system audio|meeting audio)\b", re.IGNORECASE)),
)

_FOLLOWUP_RE = re.compile(
    r"\b(?:it|that|this|them|second one|first one|third one|last one|next one|previous one|same|again)\b",
    re.IGNORECASE,
)


def _window_domain_hint(active_window: dict[str, Any] | None) -> str | None:
    if not isinstance(active_window, dict):
        return None
    proc = str(active_window.get("process") or "").lower()
    title = str(active_window.get("title") or "").lower()
    if proc in {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe"}:
        if "whatsapp" in title or "gmail" in title or "slack" in title:
            return "comms"
        return "browser"
    if proc in {"code.exe", "antigravity.exe", "windowsterminal.exe", "wt.exe", "powershell.exe", "pwsh.exe"}:
        return "dev"
    if proc == "explorer.exe":
        return "files"
    if any(tok in proc for tok in ("whatsapp", "slack", "telegram", "outlook")):
        return "comms"
    if proc == "notepad.exe":
        return "personal"
    return None


def select_tool_domains(
    transcript: str,
    active_window: dict[str, Any] | None = None,
    last_domain: str | None = None,
) -> list[str]:
    """Select 1–2 relevant enabled tool domains using keywords, active window, and continuity."""
    enabled_domains = get_enabled_domain_schemas()
    if not enabled_domains:
        return []

    text = (transcript or "").strip()
    scores: dict[str, int] = {}
    for domain, pattern in _DOMAIN_KEYWORDS.items():
        if domain not in enabled_domains:
            continue
        hits = len(pattern.findall(text))
        if hits:
            scores[domain] = hits * 3

    if "comms" in enabled_domains:
        comms_hits = 0
        for plugin, pattern in _COMMS_PLUGIN_KEYWORDS:
            if _cfg.is_plugin_enabled(plugin):
                comms_hits += len(pattern.findall(text))
        if comms_hits:
            scores["comms"] = comms_hits * 3

    win_hint = _window_domain_hint(active_window)
    if win_hint and win_hint in enabled_domains:
        scores[win_hint] = scores.get(win_hint, 0) + 1

    if last_domain in enabled_domains and (_FOLLOWUP_RE.search(text) or not scores):
        scores[last_domain] = scores.get(last_domain, 0) + 2

    if not scores:
        selected = ["core_os"] if "core_os" in enabled_domains else [sorted(enabled_domains)[0]]
    else:
        ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
        top_score = ranked[0][1]
        selected = [ranked[0][0]]
        if len(ranked) > 1 and ranked[1][1] >= max(2, top_score - 2):
            selected.append(ranked[1][0])

    return selected[:2]


def get_tool_map_for_domains(domains: list[str]) -> dict[str, str]:
    """Return enabled tool schemas for selected domains plus the enabled core fallback."""
    enabled_domains = get_enabled_domain_schemas()
    selected: dict[str, str] = {}
    for core_tool in CORE_FALLBACK_TOOLS:
        if not is_tool_enabled(core_tool):
            continue
        dom = TOOL_TO_DOMAIN.get(core_tool)
        if dom and dom in enabled_domains and core_tool in enabled_domains[dom]:
            selected[core_tool] = enabled_domains[dom][core_tool]
    for domain in domains:
        if domain in enabled_domains:
            selected.update(enabled_domains[domain])
    log.info("[ROUTER] Domains: %s (%d tools)", domains, len(selected))
    return selected


def build_tool_prompt(domains: list[str]) -> str:
    """Format only the selected domains' enabled schemas for the LLM system prompt."""
    tool_map = get_tool_map_for_domains(domains)
    return "\n".join(f"- {name}: {schema}" for name, schema in tool_map.items())
