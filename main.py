"""
NEXUS AI — Unified Assistant
================================
Runs every accessibility module through ONE microphone stream and ONE
speech engine, with eye-tracking cursor control in its own separate
process so heavy camera/ML work never steals CPU time from speech
recognition (that competition was the main source of lag when the four
scripts ran as separate programs).

Wake word behaviour:
  Nexus starts ASLEEP. Say the wake word (default "nexus") to wake it
  up — it then stays awake and listening for `session_timeout` seconds
  (config.json) after EVERY recognized phrase, so a normal back-and-
  forth doesn't need the wake word repeated every time. Go quiet for
  that long and it goes back to sleep, ignoring everything except the
  wake word again. You can also say the wake word plus your request in
  one breath, e.g. "nexus open chrome".
  Exception: once dictation mode is active, it keeps typing everything
  you say (except "stop dictation") regardless of the sleep timer —
  pausing mid-sentence to think shouldn't kick you out of dictation.

Command vs. conversation:
  While awake, each phrase is first checked against a set of known
  command keywords (open/close/volume/switch/copy/paste/etc. — see
  intents.py). If it matches, it's routed straight to OPEN.py as a
  system command — no LLM round trip, so it stays instant.
  If it doesn't match, it goes to the OpenRouter agent (ai.py), which
  makes ONE call to a fast LLM and decides for itself whether the
  phrase was actually a command worded unusually (and if so runs it
  through the exact same OPEN.py dispatcher) or plain conversation
  (and if so just replies out loud), instead of unmatched phrases
  being silently dropped or misfired as a command.

Run:
    python main.py
"""
import multiprocessing
import re
import sys
import time

from core import load_config, speak, Listener
import ai
import DICTATION
import intents

try:
    import eye_cursor
    EYE_CURSOR_AVAILABLE = True
except Exception as e:
    print(f"[MAIN] Eye tracking unavailable ({e}). Voice, dictation and AI still work.")
    eye_cursor = None
    EYE_CURSOR_AVAILABLE = False

try:
    from OPEN import NexusAssistant
    SYSTEM_COMMANDS_AVAILABLE = True
except Exception as e:
    print(f"[MAIN] System commands unavailable ({e}). Voice, dictation, AI and eye tracking still work.")
    NexusAssistant = None
    SYSTEM_COMMANDS_AVAILABLE = False


def eye_cursor_worker(stop_event):
    """Entry point for the eye-tracking subprocess."""
    import os
    os.environ["HIDE_EYE_WINDOW"] = "1"  # no camera preview needed in the background
    try:
        mouse = eye_cursor.EyeMouse()
        mouse.run(stop_event=stop_event)
    except Exception as e:
        print(f"[MAIN] Eye cursor process stopped: {e}")


class Nexus:
    def __init__(self):
        self.cfg = load_config()
        wake_word = self.cfg.get("wake_word", "nexus")
        self.wake_word = wake_word.strip().lower() or "nexus"
        # Only the configured wake word wakes Nexus by default. Add entries to
        # "wake_word_aliases" in config.json if your mic tends to mishear
        # "nexus" as something else and you want those to also work.
        aliases = {str(a).strip().lower() for a in self.cfg.get("wake_word_aliases", []) if str(a).strip()}
        self.allowed_wake_words = {self.wake_word} | aliases
        self.listener = Listener()
        self.dictation = DICTATION.DictationMode()
        self.system = NexusAssistant(cfg=self.cfg) if SYSTEM_COMMANDS_AVAILABLE else None
        self.eye_process = None
        self.eye_stop_event = None
        self._prompt_until = 0.0  # Monotonic timestamp for brief single-turn prompt window

    # --- wake / prompt window ---------------------------------------------
    def _is_in_prompt_window(self):
        return time.monotonic() < self._prompt_until

    def _start_prompt_window(self, seconds=None):
        if seconds is None:
            seconds = self.cfg.get("session_timeout", 8)
        self._prompt_until = time.monotonic() + seconds

    def _clear_prompt_window(self):
        self._prompt_until = 0.0

    # --- eye tracking process management ---------------------------------
    def start_eye_tracking(self):
        if not EYE_CURSOR_AVAILABLE:
            speak("Eye tracking isn't available on this system.")
            return
        if self.eye_process and self.eye_process.is_alive():
            speak("Eye tracking is already running.")
            return
        self.eye_stop_event = multiprocessing.Event()
        self.eye_process = multiprocessing.Process(
            target=eye_cursor_worker, args=(self.eye_stop_event,), daemon=True
        )
        self.eye_process.start()
        speak("Eye tracking started.")

    def stop_eye_tracking(self):
        if self.eye_process and self.eye_process.is_alive():
            self.eye_stop_event.set()
            self.eye_process.join(timeout=3)
            if self.eye_process.is_alive():
                self.eye_process.terminate()
        self.eye_process = None
        speak("Eye tracking stopped.")

    # --- command routing --------------------------------------------------
    def route(self, text):
        # 0. Dictation mode, once started, owns every phrase until "stop dictation"
        if self.dictation.active:
            self.dictation.handle(text)
            return

        # 1. Direct accessibility & hands-free unlock toggles (work with or without wake word)
        if any(k in text for k in ("unlock laptop", "open laptop", "wake laptop", "open pc", "unlock pc", "open computer", "unlock computer", "wake screen", "turn on screen", "open lap top", "unlock lap top", "excess growth laptop", "access laptop")):
            if self.system is not None:
                self.system.process_command(text)
                return

        # A search query may be plain language (for example, "machine
        # learning on LinkedIn") and therefore contain no command keyword.
        if self.system is not None and getattr(self.system, "awaiting_search_query", False):
            self.system.process_command(text)
            self._clear_prompt_window()
            return

        if "start dictation" in text or "stop dictation" in text:
            if self.dictation.handle(text):
                return

        if intents.is_eye_tracking_start(text):
            self.start_eye_tracking()
            return
        if intents.is_eye_tracking_stop(text):
            self.stop_eye_tracking()
            return

        # 2. Wake-word gate: Every command requires wake word or active prompt window
        has_wake_word = any(re.search(rf"\b{re.escape(w)}\b", text) for w in self.allowed_wake_words)

        if not has_wake_word and not self._is_in_prompt_window():
            return

        self._clear_prompt_window()

        # Strip ALL occurrences of wake words ("nexus", "nexas", etc.) and "hey"
        wake_pattern = r"\b(?:" + "|".join(re.escape(w) for w in self.allowed_wake_words) + r"|hey)\b"
        clean_text = re.sub(wake_pattern, "", text, flags=re.IGNORECASE).strip()

        if not clean_text:
            time.sleep(0.5)
            speak("Yes, I am listening.")
            self._start_prompt_window()
            return

        # 3. Exit phrase
        if any(word in clean_text for word in ai.EXIT_WORDS):
            speak("Goodbye!")
            self.shutdown()
            sys.exit(0)

        # 4. Fast path: known command keyword -> straight to OPEN.py, zero LLM
        #    latency. This covers the vast majority of everyday commands.
        if intents.is_command(clean_text):
            if self.system is not None:
                try:
                    if not self.system.process_command(clean_text):
                        self.shutdown()
                        sys.exit(0)
                    if getattr(self.system, "awaiting_search_query", False):
                        self._start_prompt_window()
                except Exception as e:
                    print(f"[MAIN] Command error: {e}")
                    speak("Something went wrong with that command, but I'm still here.")
            else:
                speak("System commands aren't available right now.")
            return

        # 5. Anything else goes to the OpenRouter agent. It decides in one
        #    call whether this is actually a command phrased unusually
        #    (and if so runs it through the same system.process_command
        #    used above) or plain conversation (and if so just replies).
        if self.cfg.get("agent_enabled", True):
            ai.handle_query(clean_text, self.cfg, system=self.system)
        # else: agent disabled — unmatched phrase is ignored, same as before.

    def shutdown(self):
        self.listener.stop()
        self.stop_eye_tracking()

    def run(self):
        self.listener.start()
        speak("Nexus is ready. Say the wake word whenever you need me.")

        # Watchdog: if we go an abnormally long time without hearing anything
        # AT ALL (not even background noise misfires), the mic stream or the
        # background listening thread may have quietly died — restart it
        # rather than leaving the assistant deaf for the rest of the
        # session. A normal quiet room still gets phrases discarded pretty
        # rarely (dynamic energy thresholding keeps triggering on tiny
        # noise), so a long silent stretch is a meaningful signal, not a
        # false positive from someone simply not talking.
        watchdog_timeout = 900  # 15 minutes
        last_activity = time.monotonic()

        try:
            while True:
                try:
                    text = self.listener.get(timeout=1)
                except Exception as e:
                    # queue access should never raise, but treat any surprise
                    # here the same way: log it and keep the assistant alive.
                    print(f"[MAIN] Listener read error (ignored): {e}")
                    text = None

                if text:
                    last_activity = time.monotonic()
                    try:
                        self.route(text)
                    except Exception as e:
                        # A bug in one command must never take down the whole
                        # assistant — log it, tell the user, and keep going.
                        print(f"[MAIN] Unhandled error while routing '{text}': {e}")
                        speak("Sorry, something went wrong with that, but I'm still here.")
                elif time.monotonic() - last_activity > watchdog_timeout:
                    print("[MAIN] No mic activity for a while — restarting listener as a precaution.")
                    try:
                        self.listener.restart()
                    except Exception as e:
                        print(f"[MAIN] Listener restart failed: {e}")
                    last_activity = time.monotonic()
        except KeyboardInterrupt:
            print("\n[MAIN] Shutting down.")
            self.shutdown()


if __name__ == "__main__":
    multiprocessing.freeze_support()  # required for a frozen/packaged .exe on Windows
    nexus = Nexus()

    if nexus.cfg.get("avatar_enabled", True):
        try:
            from avatar_ui import run_avatar_with_nexus
            # Qt owns the main thread; Nexus's listen/route loop runs on a
            # background thread inside this call.
            run_avatar_with_nexus(nexus)
        except Exception as e:
            print(f"[MAIN] Avatar UI unavailable ({e}). Running voice-only.")
            nexus.run()
    else:
        nexus.run()
