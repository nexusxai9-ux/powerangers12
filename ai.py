"""
NEXUS AI — Conversational Agent (OmniRoute)
================================================
This is Nexus's "brain" for everything that isn't an obvious, fast,
keyword-matched command (that fast path still lives in intents.py /
OPEN.py and never touches this file — see main.py's route()).

Everything that reaches here gets ONE call to an LLM through OmniRoute
(https://github.com/diegosouzapw/omniroute — an OpenAI-compatible AI
gateway that proxies 60+ providers behind one endpoint, including free
models) with a single tool available:

    run_system_command(command)

The model decides, per phrase, whether the user is:
  - telling Nexus to DO something (open an app, change volume, switch a
    tab, search for something, lock the laptop, etc.) — even if it's
    phrased in a way intents.py's keyword list wouldn't catch — in
    which case it calls the tool with a clean command string, and that
    string is handed straight to OPEN.py's NexusAssistant.process_command
    (the exact same dispatcher the fast keyword path uses, so every
    existing command still works exactly the same way).
  - or just talking to Nexus, in which case the model's own reply is
    spoken back directly. No tool call, no detour.

Why one combined agent instead of a separate "AI chat" mode:
  Splitting "is this a command?" and "what should I reply?" into two
  LLM calls would double latency for every single non-keyword phrase.
  Doing both in one function-calling request keeps it to a single
  round trip either way.

Setup — OmniRoute can run two ways, pick one in config.json:
  1. LOCAL (fastest, no internet round trip once models are cached):
     run the OmniRoute Docker container, then set
       "omniroute_base_url": "http://localhost:20128/v1"
  2. CLOUD (no local setup):
       "omniroute_base_url":  "http://localhost:20128/v1"
  Then set "omniroute_api_key" if your OmniRoute setup requires one
  (free/local instances often don't), and "omniroute_model" to whichever
  model id you've configured in OmniRoute's dashboard.
"""
import json
import threading

import requests

from core import load_config, speak, speak_async, Listener

EXIT_WORDS = ("exit", "goodbye", "stop", "quit")

# Sensible defaults — override in config.json.
DEFAULT_BASE_URL = "http://localhost:20128/v1"
DEFAULT_MODEL = "mistral/mistral-medium-3-5"
REQUEST_TIMEOUT = 12  # seconds — fail fast rather than leave the user hanging

SYSTEM_PROMPT = (
    "You are Nexus, a voice assistant living on the user's computer. You are "
    "speaking with the user out loud in real time, so replies must be short "
    "(1-2 sentences), natural, and conversational — never use markdown, lists, "
    "code blocks, or emoji, since this is read aloud by text-to-speech.\n\n"
    "You have exactly one tool: run_system_command. Call it whenever the user "
    "is asking Nexus to DO something on the computer — open or close an app, "
    "site, or folder; switch windows or tabs; adjust volume or brightness; "
    "search for something; take a screenshot; lock or unlock the laptop; "
    "copy/paste/scroll; or any similar action — even if they phrase it "
    "casually or indirectly (e.g. 'I can't hear anything' probably means "
    "raise the volume; 'I need to look something up on the web' means open "
    "a browser or search). Pass a short, clear command string like you'd say "
    "it yourself, e.g. 'open chrome', 'increase volume', 'switch to spotify', "
    "'search cats on google'.\n\n"
    "If the user is just talking, asking a question, or making conversation "
    "with no action to take, do NOT call the tool — just reply normally."
)

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "run_system_command",
            "description": (
                "Execute an action on the user's computer through Nexus's "
                "command system: opening/closing apps, sites or folders, "
                "browser tab switching, volume/brightness, window switching, "
                "search, screenshots, locking/unlocking, copy/paste, "
                "scrolling, and similar system actions."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": (
                            "The action to perform, phrased plainly, e.g. "
                            "'open chrome', 'mute volume', 'switch to instagram', "
                            "'search python tutorial'."
                        ),
                    }
                },
                "required": ["command"],
            },
        },
    }
]


def _call_omniroute(user_text, cfg):
    """One request/response round trip to OmniRoute. Returns the parsed
    JSON body, or raises on network/timeout errors so the caller can give
    the user a clean spoken fallback instead of hanging silently."""
    base_url = (cfg.get("omniroute_base_url") or DEFAULT_BASE_URL).rstrip("/")
    url = f"{base_url}/chat/completions"

    model = cfg.get("omniroute_model") or DEFAULT_MODEL
    headers = {"Content-Type": "application/json"}
    api_key = cfg.get("omniroute_api_key", "")
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_text},
        ],
        "tools": TOOLS,
        "tool_choice": "auto",
        # Keep replies short — this is spoken aloud, and shorter completions
        # are also simply faster to generate.
        "max_tokens": 200,
        "temperature": 0.4,
        "stream": False,
    }
    resp = requests.post(url, headers=headers, data=json.dumps(payload), timeout=REQUEST_TIMEOUT)
    resp.raise_for_status()
    return resp.json()


def _extract_tool_call(data):
    """Returns (command_or_None, message_dict) — command is set only if the
    model called run_system_command."""
    try:
        message = data["choices"][0]["message"]
    except (KeyError, IndexError):
        return None, None

    tool_calls = message.get("tool_calls") or []
    for call in tool_calls:
        fn = call.get("function", {})
        if fn.get("name") == "run_system_command":
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            command = args.get("command", "").strip()
            if command:
                return command, message
    return None, message


def handle_query(clean_query, cfg, system=None, async_reply=True):
    """
    Send a phrase to the OmniRoute agent and either:
      - run the resulting command through the real NexusAssistant
        (system.process_command), same as the fast keyword path, or
      - speak the model's own conversational reply.

    `system` should be the running NexusAssistant instance (main.py's
    self.system) so tool calls can actually execute — without it, a
    tool call falls back to a spoken message saying commands aren't
    available.

    Runs on a background thread by default so a slow/broken network
    connection to OmniRoute never blocks the mic loop or dictation.
    """

    def _work():
        try:
            data = _call_omniroute(clean_query, cfg)
        except requests.exceptions.Timeout:
            print("[AI] OmniRoute request timed out.")
            speak("Sorry, that took too long. Try again?")
            return
        except requests.exceptions.ConnectionError:
            print("[AI] Could not reach OmniRoute.")
            speak("I can't reach OmniRoute right now. Check it's running and the connection.")
            return
        except Exception as e:
            print(f"[AI] Unexpected error: {e}")
            speak("Something went wrong reaching the AI.")
            return

        command, message = _extract_tool_call(data)

        if command:
            print(f"[AI] Routed to system command: {command}")
            if system is not None:
                try:
                    system.process_command(command)
                except Exception as e:
                    print(f"[AI] Error running routed command: {e}")
                    speak("I tried to do that, but something went wrong.")
            else:
                speak("I understood that as a command, but system commands aren't available right now.")
            return

        # No tool call -> plain conversational reply.
        reply = (message or {}).get("content") or "I'm not sure how to respond to that."
        speak(reply.strip())

    if async_reply:
        threading.Thread(target=_work, daemon=True).start()
    else:
        _work()


if __name__ == "__main__":
    cfg = load_config()
    listener = Listener()
    listener.start()
    speak("Nexus AI is online. How can I help you?")
    try:
        while True:
            text = listener.get(timeout=1)
            if not text:
                continue

            if any(word in text for word in EXIT_WORDS):
                speak("Goodbye!")
                break

            print(f"[AI] Processing: {text}")
            handle_query(text, cfg, system=None, async_reply=False)
    except KeyboardInterrupt:
        print("\n[AI] Shutting down.")
        listener.stop()
