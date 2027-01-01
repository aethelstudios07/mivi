# Hands-free mode and screenshots

Wake-word listening is enabled by default. Say **Hey Jarvis**, then speak your
command. Mivi sends the recording to Groq after about 1.2 seconds of silence.
F8 still works. Use **Toggle Wake Word** in the pill or tray menu to turn the
microphone listener on or off. Wake detection pauses during commands and speech.

To use a custom ONNX classifier, put it at `models/hey_mivi.onnx` or set
`WAKEWORD_MODEL` in `.env`. Set `WAKEWORD_PHRASE` to its spoken phrase.
Without the custom file, Mivi uses Hey Jarvis. The first setup downloads the
official ONNX feature models and fallback classifier into
`models/openwakeword/`. They are reused on subsequent runs. Set
`WAKEWORD_ENABLED=false` to start with hands-free mode off.

For a noisy or quiet microphone, adjust `WAKEWORD_RMS_THRESHOLD` in
`config.py`. The wake score threshold is `WAKEWORD_THRESHOLD`.

Say “take a screenshot” to save and copy the full desktop. Say “take a
screenshot of this window” for the foreground window. Saved PNGs go to
`notes/screenshots/`. “Screenshot this and paste it in ChatGPT” captures the
current view, switches to an open ChatGPT window, and pastes the image.
“Take a screenshot of this window and paste here” pastes into the current
window. Pasting replaces the clipboard contents. Screenshots may contain
private information visible on your screen.
