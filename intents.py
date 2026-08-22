"""
NEXUS AI — Intent Recognition
================================
Lets the user phrase things loosely ("start eye cursor" instead of the
exact "start eye tracking", "what's the weather like" instead of only
"nexus <question>") rather than needing one exact wording.

Two jobs live here:

1. is_command(text)   -> True if the phrase sounds like an INSTRUCTION
                          (do something), False if it sounds like a
                          QUESTION / conversation that should go to the
                          local LLM instead.
2. eye-tracking start/stop matchers, since main.py has to catch those
   before a phrase ever reaches OPEN.py's command dispatcher.

This is deliberately simple "verb + noun" keyword-group matching
rather than a full NLP/ML model — fast, fully offline, and
predictable. For an accessibility tool, a missed command is annoying
but a silently WRONG one can be worse, so predictability wins over
cleverness here.
"""

# If ANY of these show up anywhere in the phrase, treat it as an
# instruction to do something rather than small talk. Keep this list in
# sync with the phrases OPEN.py's process_command() actually reacts to.
COMMAND_KEYWORDS = [
    "open", "launch", "run", "start", "close", "shut down", "shutdown", "restart", "reboot", "sign out", "log off", "lock", "unlock", "wake", "wake screen", "turn on screen",
    "open laptop", "unlock laptop", "wake laptop", "open pc", "unlock pc", "open computer", "unlock computer", "open lap top", "unlock lap top", "wake lap top", "excess growth laptop", "access laptop", "excess laptop",
    "set unlock password", "save unlock password", "clear unlock password", "remove unlock password",
    "volume", "louder", "quieter", "mute", "unmute", "raise volume", "lower volume", "increase volume", "decrease volume",
    "turn up volume", "turn down volume", "turn up the volume", "turn down the volume", "mute sound", "unmute sound",
    "brightness", "screen brightness", "dim", "brighten", "make it brighter", "make it darker",
    "go to", "website", "visit", "search for", "search in", "search page", "search bar", "search web", "web search", "search online", "search", "google search", "google", "find", "look up",
    "scroll", "page down", "page up", "zoom in", "zoom out", "reset zoom",
    "switch to", "switch app to", "switch app", "focus on", "next window", "previous window", "snap left", "snap right",
    "next tab", "previous tab", "switch tab", "change tab", "new tab", "close tab", "reopen tab", "open tab",
    "minimize", "maximize", "restore", "show desktop", "hide all windows",
    "select all", "select word", "select line", "copy", "cut", "paste", "undo", "redo", "save", "save file",
    "deselect", "cancel selection", "find", "search history", "open history", "open downloads",
    "screenshot", "take screenshot", "screencap", "screengrab", "analyze screen",
    "enter", "press enter", "backspace", "delete", "escape", "cancel",
    "play", "pause", "next track", "previous track", "mute media", "media",
    "help", "what can you do", "list commands", "show commands",
    "set browser to", "change browser to", "use browser", "set default browser", "which browser", "what browser", "current browser", "recommend browser", "recommend",
    "task manager", "control panel", "settings", "file explorer", "downloads", "desktop", "documents", "pictures",
    "calculator", "notepad", "cmd", "terminal", "powershell", "run dialog", "device manager",
    "open task manager", "open control panel", "open settings", "open file explorer",
    "open downloads folder", "open documents folder", "open desktop folder",
]

_EYE_NOUNS = ("eye tracking", "eye cursor", "eye mouse", "eye control", "eye movement", "eye", "cursor")
_VERBS_ON = ("start", "begin", "turn on", "enable", "activate", "resume", "open")
_VERBS_OFF = ("stop", "turn off", "disable", "deactivate", "end", "pause", "close", "off")


def is_command(text):
    """True if this phrase looks like something to DO, not a question to ask."""
    text = text.lower()
    return any(kw in text for kw in COMMAND_KEYWORDS)


def is_eye_tracking_start(text):
    text = text.lower()
    return any(n in text for n in _EYE_NOUNS) and any(v in text for v in _VERBS_ON)


def is_eye_tracking_stop(text):
    text = text.lower()
    return any(n in text for n in _EYE_NOUNS) and any(v in text for v in _VERBS_OFF)