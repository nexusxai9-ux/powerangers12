"""
NEXUS AI — Shared Core
=======================
Every module used to open its own microphone, its own speech engine, and
re-calibrate for ambient noise on every single listen() call. That's what
made running everything together slow (or impossible — two scripts can't
both hold the microphone at once) and made replies lag before they even
started listening.

This module gives the whole assistant ONE microphone stream, ONE
thread-safe text-to-speech engine, and ONE config file. Every other module
imports from here instead of re-doing the setup itself.
"""
import json
import os
import queue
import threading
import time

import pyttsx3
import speech_recognition as sr

# ── CONFIG ──────────────────────────────────────────────────────────────
DEFAULT_CONFIG = {
    "browser": None,           # path to Edge (or other) .exe, optional
    "wake_word": "nexus",
    "wake_word_aliases": [],   # extra phrases that also wake Nexus (e.g. mic mishears) — empty means ONLY "nexus" wakes it
    "agent_enabled": True,     # use the OmniRoute agent for anything the fast keyword path doesn't catch
    "omniroute_base_url": "http://cloud.omniroute.online/v1",  # or "http://localhost:20128/v1" for a local OmniRoute Docker instance
    "omniroute_api_key": "",   # only needed if your OmniRoute setup requires one
    "omniroute_model": "gpt-4o-mini",  # any model id configured in your OmniRoute dashboard that supports tool calling
    "avatar_enabled": True,    # floating always-on-top talking-head overlay (avatar_ui.py)
    "session_timeout": 8,      # seconds Nexus stays "awake" after a phrase before needing the wake word again
    "volume_step": 10,
    "brightness_step": 10,
    "tts_rate": 175,
    "tts_voice": "",
    "unlock_password": "",
}


def load_config(path="config.json"):
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(path):
        try:
            with open(path) as f:
                cfg.update(json.load(f))
        except Exception as e:
            print(f"[CORE] Could not read {path} ({e}) — using defaults.")
    else:
        print(f"[CORE] No {path} found — using default settings.")
    return cfg


# ── TEXT-TO-SPEECH ──────────────────────────────────────────────────────
# Direct SAPI5 (via comtypes) on Windows provides instant, non-blocking,
# offline speech output without pyttsx3 thread-hanging issues.
class Speaker:
    def __init__(self, rate=175, voice_index=1):
        self._lock = threading.Lock()
        self.is_speaking = threading.Event()
        self.rate = rate
        self.pyttsx_engine = None

        # Attempt to initialize pyttsx3 fallback engine
        try:
            self.pyttsx_engine = pyttsx3.init()
            self.pyttsx_engine.setProperty("rate", rate)
            voices = self.pyttsx_engine.getProperty("voices")
            if voices:
                idx = voice_index if voice_index < len(voices) else 0
                self.pyttsx_engine.setProperty("voice", voices[idx].id)
        except Exception as e:
            print(f"[CORE] pyttsx3 init fallback notice: {e}")

    def say(self, text):
        """Blocking speak — returns once the audio has finished playing."""
        if not text:
            return
        print(f"[NEXUS] {text}")
        with self._lock:
            self.is_speaking.set()
            com_initialized = False
            try:
                # 1. Try Windows SAPI.SpVoice via comtypes
                import comtypes
                import comtypes.client
                comtypes.CoInitialize()
                com_initialized = True
                sapi_voice = comtypes.client.CreateObject("SAPI.SpVoice")
                # SAPI rate ranges from -10 to +10 (default rate=175 maps to ~1)
                sapi_rate = max(-10, min(10, int((self.rate - 175) / 10)))
                sapi_voice.Rate = sapi_rate
                sapi_voice.Speak(text)
            except Exception as e:
                # 2. Fall back to pyttsx3 if SAPI fails
                try:
                    if self.pyttsx_engine:
                        self.pyttsx_engine.say(text)
                        self.pyttsx_engine.runAndWait()
                    else:
                        print(f"[CORE] TTS unavailable, could not speak: {text}")
                except Exception as pyttsx_err:
                    print(f"[CORE] TTS error: {e} / {pyttsx_err}")
            finally:
                # Every CoInitialize() must be paired with CoUninitialize(), or
                # the COM apartment for this thread leaks a reference each call.
                # Since say() runs on a fresh daemon thread per call (see
                # say_async), thousands of unreleased apartments over a long
                # session is exactly the kind of slow leak that makes speech
                # (and everything sharing the process) degrade after a while.
                if com_initialized:
                    try:
                        comtypes.CoUninitialize()
                    except Exception:
                        pass
                self.is_speaking.clear()

    def say_async(self, text):
        """Non-blocking speak, so the caller / mic isn't frozen while it talks."""
        threading.Thread(target=self.say, args=(text,), daemon=True).start()


speaker = Speaker()
speak = speaker.say
speak_async = speaker.say_async


# ── SPEECH RECOGNITION ──────────────────────────────────────────────────
class Listener:
    """
    Wraps SpeechRecognition's background listener so only ONE piece of
    code ever opens the microphone, and ambient-noise calibration happens
    once at startup instead of before every single phrase.

    Recognized phrases land on a queue — pull them with .get().
    """
    # Dynamic energy thresholding can ratchet upward forever if it ever
    # picks up sustained noise (fans, TTS bleed, a noisy room) and never
    # comes back down — that's a well-known cause of a voice assistant
    # quietly going "deaf" after running for a while. Capping it keeps a
    # bad reading from permanently breaking recognition, and periodic
    # recalibration below lets the threshold track the room again if it
    # does drift.
    MAX_ENERGY_THRESHOLD = 4000
    RECALIBRATE_EVERY_SECONDS = 300

    def __init__(self, mute_while_speaking=True, calibration_seconds=1.0):
        self.recognizer = sr.Recognizer()
        self.recognizer.dynamic_energy_threshold = True
        self.recognizer.pause_threshold = 0.5
        self.recognizer.non_speaking_duration = 0.3
        self.mic = sr.Microphone()
        self.queue = queue.Queue()
        self._stop_fn = None
        self._mute_event = speaker.is_speaking if mute_while_speaking else None
        self._last_recalibrate = time.monotonic()

        with self.mic as source:
            print("[CORE] Calibrating microphone for ambient noise...")
            self.recognizer.adjust_for_ambient_noise(source, duration=calibration_seconds)
            self._clamp_energy_threshold()
            # Keep the calibrated value stable. Dynamic thresholding can
            # ratchet upward from TTS bleed or background noise and make the
            # recognizer increasingly deaf during a long session.
            self.recognizer.dynamic_energy_threshold = False

    def _clamp_energy_threshold(self):
        if self.recognizer.energy_threshold > self.MAX_ENERGY_THRESHOLD:
            print(f"[CORE] Energy threshold drifted to {self.recognizer.energy_threshold:.0f}, "
                  f"clamping to {self.MAX_ENERGY_THRESHOLD}.")
            self.recognizer.energy_threshold = self.MAX_ENERGY_THRESHOLD

    def _maybe_recalibrate(self):
        """Periodically re-anchor ambient noise calibration so a long-running
        session can't get permanently stuck with a bad energy threshold."""
        now = time.monotonic()
        if now - self._last_recalibrate < self.RECALIBRATE_EVERY_SECONDS:
            return
        self._last_recalibrate = now
        try:
            with self.mic as source:
                self.recognizer.adjust_for_ambient_noise(source, duration=0.5)
                self._clamp_energy_threshold()
        except Exception as e:
            print(f"[CORE] Recalibration skipped: {e}")

    def _callback(self, recognizer, audio):
        # Don't even try to recognize audio captured while Nexus itself is
        # talking — this stops the assistant hearing (and reacting to)
        # its own voice coming back through the speakers.
        if self._mute_event is not None and self._mute_event.is_set():
            return
        # This callback runs directly on SpeechRecognition's background
        # listening thread. If ANYTHING here raises and escapes, that
        # thread dies silently and Nexus stops listening entirely with no
        # visible error — which is exactly the "stops working after a
        # while" symptom. Every branch below is therefore defensive, and
        # the whole thing is wrapped in a final broad except as a backstop.
        try:
            self._clamp_energy_threshold()
            self._maybe_recalibrate()
            text = recognizer.recognize_google(audio).lower().strip()
            if text:
                print(f"[HEARD] {text}")
                self.queue.put(text)
        except sr.UnknownValueError:
            pass
        except sr.RequestError as e:
            print(f"[CORE] Speech service error: {e}")
        except Exception as e:
            # Network hiccups, malformed responses, etc. Log and keep
            # listening instead of letting the background thread die.
            print(f"[CORE] Unexpected recognition error (ignored): {e}")

    def start(self):
        """Start listening on SpeechRecognition's own background thread."""
        self._stop_fn = self.recognizer.listen_in_background(
            self.mic, self._callback, phrase_time_limit=10
        )
        print("[CORE] Listening in background...")

    def stop(self):
        if self._stop_fn:
            self._stop_fn(wait_for_stop=False)
            self._stop_fn = None

    def restart(self):
        """Stop and restart background listening — used as a recovery path
        if the assistant ever suspects the mic stream has gone stale."""
        self.stop()
        time.sleep(0.2)
        self.start()

    def get(self, timeout=None):
        """Blocking pop of the next recognized phrase, or None on timeout."""
        try:
            return self.queue.get(timeout=timeout)
        except queue.Empty:
            return None
