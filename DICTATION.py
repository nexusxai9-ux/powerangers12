"""
NEXUS AI — Speech-to-Text Dictation Module
=============================================
Say "start dictation" -> types everything you say.
Say "stop dictation"  -> returns to sleep.

Runs standalone (python DICTATION.py) or through main.py.
"""
import pyautogui
pyautogui.FAILSAFE = False

from core import speak, Listener


class DictationMode:
    """Tracks whether Nexus is currently typing what you say."""

    def __init__(self):
        self.active = False

    def start(self):
        self.active = True
        speak("Started dictation.")

    def stop(self):
        self.active = False
        speak("Stopped dictation.")

    def handle(self, text):
        """
        Feed one recognized phrase in.
        Returns True if dictation consumed the phrase (caller should NOT
        also try to interpret it as an AI query or system command), False
        if it was passed through untouched.
        """
        if self.active:
            if "stop dictation" in text:
                self.stop()
            else:
                print(f"[STT] Typing: {text}")
                pyautogui.write(f"{text} ", interval=0.01)
            return True

        if "start dictation" in text:
            self.start()
            return True

        return False


if __name__ == "__main__":
    listener = Listener()
    listener.start()
    mode = DictationMode()
    print("[STT] Speech-to-Text Dictation Online")
    speak("System ready. Say start dictation to begin.")
    try:
        while True:
            text = listener.get(timeout=1)
            if text:
                mode.handle(text)
    except KeyboardInterrupt:
        print("\n[STT] Shutting down.")
        listener.stop()
