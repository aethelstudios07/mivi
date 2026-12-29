# Desktop control

Common commands are matched locally before any LLM request. Unknown or
multi-step requests still use the configured provider. Routing is fast, while
Windows app startup and window focus can take longer.

Examples include “open Antigravity”, “snap left Chrome”, “next tab”,
“volume 35”, “launch coding workspace”, and “morning brief”.
Workspace presets are editable in `config.py`.

Mivi checks installed executables, Start Menu shortcuts and Windows AppsFolder
for Gemini, ChatGPT, Codex and Spotify. It opens the web version when no native
entry can be launched. YouTube opens as a website.

Reminders are stored in `notes/reminders.json`. Mivi must be running to speak
them. Overdue reminders are delivered when it next starts.

## Optional Chrome debugging

Set `CHROME_DEBUG_ENABLED=true` in `.env`, then ask Mivi to open Chrome.
This launches a separate profile in `.chrome-debug-profile` on the local
debugging port. Open YouTube in that profile to use “open video 2”. Listing
tabs and clicking numbered cards require that profile. Normal tab shortcuts
and title-based tab searches also work with debugging disabled.

The debugging port grants control over that profile to local programs. Keep it
disabled unless needed and avoid signing into sensitive accounts in it.
