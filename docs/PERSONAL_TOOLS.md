# Personal tools

Try “journal entry” to dictate a follow-up, or “journal entry Had a good walk”
to save immediately. Other examples include “log workout 3 sets of 8”,
“log expense 45.50 for Coffee”, “spending this week”, “add Dune to reading”,
“show my reading list”, “start bansuri practice for 20 minutes”, and “night mode”.

Journal entries go in `notes/journal/YYYY-MM-DD.md`. Workouts and practice
sessions go in `notes/fitness.md` and `notes/bansuri.md`. Expenses use
`notes/expenses.csv`, and checklists live in `notes/lists/`. Set
`EXPENSE_CURRENCY` to label totals. Weeks begin on Monday.

Place an optional recording at `assets/tanpura.mp3`. Without it, practice
stays silent unless `BANSURI_OPEN_YOUTUBE` and a YouTube URL are configured.
Night mode requests zero brightness and pauses the current media session.
Set `NIGHT_MODE_SLEEP=true` to offer sleep after a confirmation and 30-second
delay. Closing Mivi cancels pending timers.

Select text and say “explain this” or “translate this”. Mivi sends the selected
text to the configured LLM provider, copies the full result to the clipboard,
shows it in the pill, and speaks a short summary. Local logging works without
an LLM request when commands match the fast router. Voice transcription and
speech still use the configured speech services.

The battery watcher checks every two minutes and alerts once below 20% while
unplugged. It resets when plugged in or recharged to at least 25%.
