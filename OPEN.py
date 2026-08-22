"""
NEXUS AI — System Command Module
===================================
Handles system-level voice commands: volume, brightness, opening/closing
apps and windows, browsing, screenshots, shutdown, etc.

Runs standalone (python OPEN.py) or through main.py, which is the
intended way to run it alongside the AI, dictation and eye-tracking
modules.
"""
import datetime
import json
import os
import re
import time
from ctypes import POINTER, cast
from difflib import get_close_matches

import cv2
import pyautogui
pyautogui.FAILSAFE = False
import pygetwindow as gw
import screen_brightness_control as sbc
import speech_recognition as sr
import urllib.parse
import webbrowser
from comtypes import CLSCTX_ALL
from pycaw.constants import EDataFlow, ERole
from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

from core import load_config
from core import speak as _speak

try:
    import uiautomation as auto  # type: ignore[import-not-found]
    UIAUTOMATION_AVAILABLE = True
except ImportError:
    auto = None
    UIAUTOMATION_AVAILABLE = False

try:
    import psutil
    PSUTIL_AVAILABLE = True
except ImportError:
    psutil = None
    PSUTIL_AVAILABLE = False
    print("[NEXUS] psutil not installed — 'close <app>' will only work by window "
          "title, not by process. Run: pip install psutil")

# Common spoken names mapped to the site Nexus should actually open. Without
# this, "open instagram" only works if Windows Search happens to guess right
# — which is unreliable for apps that don't have a desktop icon.
APP_ALIASES = {
    "instagram": "https://instagram.com",
    "insta": "https://instagram.com",
    "whatsapp": "https://web.whatsapp.com",
    "youtube": "https://youtube.com",
    "gmail": "https://mail.google.com",
    "email": "https://mail.google.com",
    "facebook": "https://facebook.com",
    "twitter": "https://twitter.com",
    "x": "https://twitter.com",
    "netflix": "https://netflix.com",
    "spotify": "https://open.spotify.com",
    "google": "https://google.com",
    "maps": "https://maps.google.com",
    "google maps": "https://maps.google.com",
    "amazon": "https://amazon.com",
    "linkedin": "https://linkedin.com",
    "reddit": "https://reddit.com",
    "chatgpt": "https://chat.openai.com",
    "drive": "https://drive.google.com",
    "google drive": "https://drive.google.com",
    "calendar": "https://calendar.google.com",
    "github": "https://github.com",
    "stack overflow": "https://stackoverflow.com",
    "cnn": "https://cnn.com",
    "news": "https://news.google.com",
    "bing": "https://bing.com",
    "duckduckgo": "https://duckduckgo.com",
    "browser": "https://www.google.com",
    "internet": "https://www.google.com",
    "command prompt": "cmd.exe",
    "cmd prompt": "cmd.exe",
    "command line": "cmd.exe",
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "cmd": "cmd.exe",
    "terminal": "wt.exe",
    "powershell": "powershell.exe",
    "power shell": "powershell.exe",
    "paint": "mspaint.exe",
    "task manager": "taskmgr.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "control panel": "control",
    "settings": "ms-settings:",
    "device manager": "devmgmt.msc",
    "event viewer": "eventvwr.msc",
    "services": "services.msc",
    "vscode": "code",
    "visual studio code": "code",
    "word": "winword",
    "excel": "excel",
    "powerpoint": "powerpnt",
    "chrome": "chrome.exe",
    "edge": "msedge.exe",
    "firefox": "firefox.exe",
}

FOLDER_ALIASES = {
    "desktop": os.path.join(os.path.expanduser("~"), "Desktop"),
    "documents": os.path.join(os.path.expanduser("~"), "Documents"),
    "downloads": os.path.join(os.path.expanduser("~"), "Downloads"),
    "pictures": os.path.join(os.path.expanduser("~"), "Pictures"),
    "music": os.path.join(os.path.expanduser("~"), "Music"),
    "videos": os.path.join(os.path.expanduser("~"), "Videos"),
}


class NexusAssistant:
    def __init__(self, cfg=None):
        self.cfg = cfg or load_config()
        self.current_window_index = 0
        self.awaiting_shutdown_confirm = False
        self.awaiting_browser_recommend_confirm = False
        self.awaiting_unlock_password = False
        self.awaiting_search_query = False
        self._pre_mute_volume = None   # stores volume level before muting
        b_cfg = self.cfg.get("browser")
        self.edge_path = b_cfg if isinstance(b_cfg, str) and os.path.exists(b_cfg) else None

    def speak(self, text):
        """Speak response using shared TTS engine."""
        _speak(text)

    def _press_key_native(self, vk_code):
        """Send low-level native Windows hardware key press using User32 keybd_event API."""
        try:
            import ctypes
            user32 = ctypes.windll.user32
            # Key down
            user32.keybd_event(vk_code, 0, 0, 0)
            time.sleep(0.05)
            # Key up
            user32.keybd_event(vk_code, 0, 2, 0)
            return True
        except Exception as e:
            print(f"[NEXUS] Native keypress error: {e}")
            return False

    def _focus_window(self, win):
        """Focus a window handle instantly using native Windows User32 API."""
        try:
            hwnd = getattr(win, "_hWnd", None) or getattr(win, "hwnd", None)
            if hwnd:
                import ctypes
                user32 = ctypes.windll.user32
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE = 9
                # Simulate ALT key press to bypass Windows SetForegroundWindow foreground lock restriction
                user32.keybd_event(0x12, 0, 0, 0)
                user32.keybd_event(0x12, 0, 2, 0)
                user32.SetForegroundWindow(hwnd)
                return True
            if hasattr(win, "activate"):
                if getattr(win, "isMinimized", False) and hasattr(win, "restore"):
                    win.restore()
                win.activate()
                return True
        except Exception as e:
            print(f"[NEXUS] Focus window error: {e}")
        return False

    def _normalize_command(self, query):
        """Normalize spoken query into clean lower-case command text."""
        if not query:
            return ""
        q = query.lower().strip()
        q = re.sub(r"^(?:nexus|nexas|nexes|enxus|hey)\s+", "", q, flags=re.IGNORECASE).strip()
        q = re.sub(r"[^\w\s\:\/\.\-\?]", "", q)
        return q

    def _kill_process(self, target):
        """Kill running process matching target name if psutil is available."""
        if not PSUTIL_AVAILABLE or not psutil:
            return False
        target = target.lower().strip()
        target = re.sub(r"^(?:nexus|nexas|nexes|enxus|hey)\s+", "", target, flags=re.IGNORECASE).strip()
        killed = False
        for proc in psutil.process_iter(['pid', 'name']):
            try:
                pname = (proc.info['name'] or "").lower()
                if target in pname or pname.replace(".exe", "") == target:
                    proc.kill()
                    killed = True
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                pass
        return killed

    def _switch_to_open_website_tab(self, target):
        """Check if target website tab is already open. If open, focus window & switch tab."""
        browser_keywords = ("edge", "chrome", "firefox", "opera", "brave")
        target = target.lower().strip()

        # Clean domain extensions/prefixes
        for prefix in ("https://", "http://", "www."):
            if target.startswith(prefix):
                target = target[len(prefix):]
        for domain_suffix in (".com", ".org", ".net", ".io", ".edu", ".gov"):
            if target.endswith(domain_suffix):
                target = target[:-len(domain_suffix)]

        # 1. Search browser window titles
        try:
            all_windows = gw.getAllWindows()
            for w in all_windows:
                title = w.title.strip().lower()
                if not title or len(title) < 3:
                    continue
                if any(b in title for b in browser_keywords) and target in title:
                    if self._focus_window(w):
                        return True
        except Exception:
            pass

        # 2. UI Automation tab item control inspection
        if UIAUTOMATION_AVAILABLE and auto:
            try:
                root = auto.GetRootControl()
                for win in root.GetChildren():
                    win_name = win.Name.lower()
                    if any(b in win_name for b in browser_keywords):
                        for control in win.GetDescendants():
                            if control.ControlType == auto.ControlType.TabItemControl:
                                tab_title = control.Name.lower()
                                if target in tab_title:
                                    self._focus_window(win)
                                    time.sleep(0.1)
                                    control.Click(simulateMove=False)
                                    return True
            except Exception:
                pass

        # 3. Chromium Tab Search shortcut (Ctrl+Shift+A) fallback
        try:
            browser_wins = [w for w in gw.getAllWindows() if any(b in w.title.lower() for b in browser_keywords) and w.visible]
            if browser_wins:
                bwin = browser_wins[0]
                if self._focus_window(bwin):
                    time.sleep(0.1)
                    pyautogui.hotkey("ctrl", "shift", "a")
                    time.sleep(0.15)
                    pyautogui.write(target, interval=0.01)
                    time.sleep(0.15)
                    pyautogui.press("enter")
                    time.sleep(0.2)
                    active_win = gw.getActiveWindow()
                    if active_win and target in active_win.title.lower():
                        return True
                    else:
                        pyautogui.press("esc")
        except Exception:
            pass

        return False

    def _open_target(self, target, browser_name=None):
        """Open app, website alias, or system folder."""
        target_clean = target.lower().strip()
        target_clean = re.sub(r"^(?:nexus|nexas|nexes|enxus|hey)\s+", "", target_clean, flags=re.IGNORECASE).strip()

        # Clean domain extensions so 'instagram.com' maps to 'instagram'
        site_key = target_clean
        for prefix in ("https://", "http://", "www."):
            if site_key.startswith(prefix):
                site_key = site_key[len(prefix):]
        for domain_suffix in (".com", ".org", ".net", ".io", ".edu", ".gov"):
            if site_key.endswith(domain_suffix):
                site_key = site_key[:-len(domain_suffix)]

        # 1. Check if it's a website (in APP_ALIASES or domain name)
        dest_url = None
        if site_key in APP_ALIASES and APP_ALIASES[site_key].startswith("http"):
            dest_url = APP_ALIASES[site_key]
        elif target_clean in APP_ALIASES and APP_ALIASES[target_clean].startswith("http"):
            dest_url = APP_ALIASES[target_clean]
        elif target_clean.startswith("http") or ".com" in target_clean or ".org" in target_clean or ".net" in target_clean:
            dest_url = target_clean if target_clean.startswith("http") else f"https://{target_clean}"

        if dest_url:
            self.speak(f"Opening {site_key}.")
            self.open_url(dest_url, browser_name=browser_name)
            return True

        # 2. Folder aliases
        if target_clean in FOLDER_ALIASES:
            path = FOLDER_ALIASES[target_clean]
            if os.path.exists(path):
                self.speak(f"Opening {target_clean} folder.")
                os.startfile(path)
                return True

        # 3. Exact App aliases
        if target_clean in APP_ALIASES:
            dest = APP_ALIASES[target_clean]
            self.speak(f"Launching {target_clean}.")
            try:
                os.startfile(dest)
            except Exception:
                os.system(f"start {dest}")
            return True

        # 4. Partial match against app aliases
        for alias, dest in APP_ALIASES.items():
            if alias == target_clean or alias == site_key:
                if dest.startswith("http"):
                    if self._switch_to_open_website_tab(alias):
                        self.speak(f"Switched to {alias}.")
                        return True
                    self.speak(f"Opening {alias}.")
                    self.open_url(dest, browser_name=browser_name)
                    return True
                else:
                    self.speak(f"Launching {alias}.")
                    try:
                        os.startfile(dest)
                    except Exception:
                        os.system(f"start {dest}")
                    return True
        return False

    def _extract_browser_and_clean_query(self, command):
        """
        Parses commands like 'open youtube in chrome' or 'search for cats in firefox'.
        Returns (clean_command_without_browser, browser_name)
        """
        browsers = ["chrome", "firefox", "edge", "brave", "opera", "msedge", "browser"]
        pattern = r"\s+(?:in|using|with|on)\s+(" + "|".join(browsers) + r")\b"
        match = re.search(pattern, command, re.IGNORECASE)
        if match:
            b_name = match.group(1).lower()
            if b_name == "browser":
                b_name = None
            clean_cmd = re.sub(pattern, "", command, flags=re.IGNORECASE).strip()
            return clean_cmd, b_name
        return command, None

    def _focus_browser_window(self):
        """Find and focus an open browser window (Edge, Chrome, Firefox, Opera, Brave). Returns True if focused."""
        browser_keywords = ("edge", "chrome", "firefox", "opera", "brave")
        try:
            all_windows = gw.getAllWindows()
            for win in all_windows:
                title = win.title.strip().lower()
                if not title or len(title) < 3:
                    continue
                if any(b in title for b in browser_keywords) and win.visible:
                    return self._focus_window(win)
        except Exception as e:
            print(f"[NEXUS] Focus browser error: {e}")
        return False

    def open_url(self, url, browser_name=None):
        """Open URL in specified browser, configured browser, or system default browser."""
        if not url.startswith("http://") and not url.startswith("https://"):
            url = f"https://{url}"

        b_name = (browser_name or "").lower().strip()
        if not b_name:
            cfg_b = self.cfg.get("browser")
            if isinstance(cfg_b, str) and cfg_b:
                b_name = cfg_b.lower().strip()

        browser_paths = {
            "edge": [
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"
            ],
            "msedge": [
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"
            ],
            "chrome": [
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                os.path.expanduser(r"~\AppData\Local\Google\Chrome\Application\chrome.exe")
            ],
            "firefox": [
                r"C:\Program Files\Mozilla Firefox\firefox.exe",
                r"C:\Program Files (x86)\Mozilla Firefox\firefox.exe"
            ],
            "brave": [
                r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
                r"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe"
            ],
            "opera": [
                os.path.expanduser(r"~\AppData\Local\Programs\Opera\opera.exe"),
                r"C:\Program Files\Opera\launcher.exe"
            ]
        }

        # Try executable launch first if browser specified
        if b_name in browser_paths:
            for path in browser_paths[b_name]:
                if os.path.exists(path):
                    try:
                        import subprocess
                        subprocess.Popen([path, url])
                        return
                    except Exception as e:
                        print(f"[NEXUS] Browser launcher error ({b_name}): {e}")

        # If b_name is a direct file path
        if b_name and os.path.exists(b_name):
            try:
                import subprocess
                subprocess.Popen([b_name, url])
                return
            except Exception as e:
                print(f"[NEXUS] Browser path launcher error: {e}")

        # Auto-detect any installed browser if no valid browser_name or path was matched
        for key, paths in browser_paths.items():
            for path in paths:
                if os.path.exists(path):
                    try:
                        import subprocess
                        subprocess.Popen([path, url])
                        return
                    except Exception:
                        pass

        # Final fallback to standard webbrowser launcher
        try:
            webbrowser.open(url)
        except Exception as e:
            print(f"[NEXUS] Default browser fallback error: {e}")

    def search_in_active_app_or_website(self, query, target_browser=None):
        """
        Direct & In-App Search Engine.
        Uses a whitelist of known sites/apps. Parses:
          - 'search <site> for <query>'
          - 'search <query> on/in <site>'
        """
        query = query.strip()
        if not query:
            self.speak("Please tell me what to search for.")
            return True

        query_clean = re.sub(r"^(for|in|on|the|web|online)\s+", "", query, flags=re.IGNORECASE).strip()

        # --- Sites with a known, reliable in-site search URL. Anything NOT
        # listed here still works (see the generic fallback further down) —
        # this dict only exists to give the good, precise deep link when we
        # happen to know it, instead of always bouncing through Google. ---
        SITE_ALIASES = {
            "insta": "instagram", "ig": "instagram",
            "yt": "youtube",
            "fb": "facebook",
            "lin": "linkedin", "li": "linkedin",
            "x": "twitter",
            "so": "stackoverflow", "stack overflow": "stackoverflow",
            "gh": "github",
            "wiki": "wikipedia",
        }
        SITE_SEARCH_URLS = {
            "youtube":       "https://www.youtube.com/results?search_query={query}",
            "linkedin":      "https://www.linkedin.com/search/results/all/?keywords={query}",
            "github":        "https://github.com/search?q={query}",
            "amazon":        "https://www.amazon.com/s?k={query}",
            "google":        "https://www.google.com/search?q={query}",
            "bing":          "https://www.bing.com/search?q={query}",
            "duckduckgo":    "https://duckduckgo.com/?q={query}",
            "twitter":       "https://twitter.com/search?q={query}",
            "x":             "https://twitter.com/search?q={query}",
            "reddit":        "https://www.reddit.com/search/?q={query}",
            "wikipedia":     "https://en.wikipedia.org/wiki/Special:Search?search={query}",
            "pinterest":     "https://www.pinterest.com/search/pins/?q={query}",
            "ebay":          "https://www.ebay.com/sch/i.html?_nkw={query}",
            "flipkart":      "https://www.flipkart.com/search?q={query}",
            "spotify":       "https://open.spotify.com/search/{query}",
            "netflix":       "https://www.netflix.com/search?q={query}",
            "instagram":     "https://www.instagram.com/explore/tags/{query}/",
            "facebook":      "https://www.facebook.com/search/top?q={query}",
            "tiktok":        "https://www.tiktok.com/search?q={query}",
            "stackoverflow": "https://stackoverflow.com/search?q={query}",
            "quora":         "https://www.quora.com/search?q={query}",
            "medium":        "https://medium.com/search?q={query}",
            "twitch":        "https://www.twitch.tv/search?term={query}",
            "imdb":          "https://www.imdb.com/find/?q={query}",
            "indeed":        "https://www.indeed.com/jobs?q={query}",
            "glassdoor":     "https://www.glassdoor.com/Search/results.htm?keyword={query}",
            "walmart":       "https://www.walmart.com/search?q={query}",
            "craigslist":    "https://www.craigslist.org/search/sss?query={query}",
            "yelp":          "https://www.yelp.com/search?find_desc={query}",
            "maps":          "https://www.google.com/maps/search/{query}",
            "google maps":   "https://www.google.com/maps/search/{query}",
            "drive":         "https://drive.google.com/drive/search?q={query}",
        }

        # Grammar-only bucketing: browser-level search vs. local app search vs.
        # an actual website. These are handled with dedicated logic below, so
        # they're excluded from being treated as "just another website".
        BROWSER_TARGETS = ("chrome", "firefox", "edge", "brave", "opera", "msedge", "browser", "web")
        LOCAL_APP_TARGETS = ("explorer", "file explorer", "files", "vscode", "visual studio code", "code")

        # Words that can grammatically trail "on/in/using" but are never
        # themselves a website — without this list, "search cats on my
        # screen" would try to open a site literally called "my screen".
        NOT_A_SITE = {
            "the", "this", "that", "here", "there", "it", "screen", "my screen",
            "the screen", "the web", "the internet", "internet", "the page",
            "page", "this page", "the browser", "the computer", "the laptop",
            "the phone", "the app", "the site", "this site",
        }

        # A "site" candidate is one or two plain words, optionally with a
        # domain suffix (e.g. "quora", "stack overflow", "medium.com") — this
        # is intentionally generic so ANY website name works, not just ones
        # we've hardcoded, matching how a person actually talks: "search
        # <query> on <site>" or "search <site> for <query>".
        site_token_re = r"[a-zA-Z][a-zA-Z0-9\-]*(?:\.[a-zA-Z]{2,})?(?:\s+[a-zA-Z][a-zA-Z0-9\-]*)?"

        # Pattern 1: 'search <site> for <query>'  e.g. 'search quora for python'
        p1 = re.search(
            rf"^(?:on|in|using)?\s*({site_token_re})\s+(?:for|of|about)\s+(.+)$",
            query_clean, re.IGNORECASE
        )
        # Pattern 2: 'search <query> on/in <site>'  e.g. 'search python on quora'
        p2 = re.search(
            rf"^(.+?)\s+(?:on|in|using)\s+({site_token_re})$",
            query_clean, re.IGNORECASE
        )

        target_site = None
        search_term = None

        # Prefer pattern 2 ("<query> on <site>") — it's unambiguous thanks to
        # the "on/in/using" separator, whereas pattern 1 relies purely on
        # word order and is more prone to false positives.
        if p2:
            cand = p2.group(2).lower().strip()
            if cand not in NOT_A_SITE:
                search_term = p2.group(1).strip()
                target_site = cand
        if not target_site and p1:
            cand = p1.group(1).lower().strip()
            if cand not in NOT_A_SITE and cand not in ("search", "find", "look", "up", "something"):
                target_site = cand
                search_term = p1.group(2).strip()

        # Resolve aliases
        if target_site in SITE_ALIASES:
            target_site = SITE_ALIASES[target_site]

        # Incomplete command: site found but no search term
        if target_site and not search_term:
            self.speak(f"What would you like to search for on {target_site}?")
            return True

        if target_site and search_term:
            encoded_q = urllib.parse.quote_plus(search_term)

            # Browser-level Google search
            if target_site in BROWSER_TARGETS:
                b_name = target_site if target_site not in ("browser", "web") else target_browser
                b_disp = (b_name or "Chrome").capitalize()
                self.speak(f"Searching {b_disp} for {search_term}.")
                self.open_url(f"https://www.google.com/search?q={encoded_q}", browser_name=b_name)
                return True

            # Desktop: File Explorer
            if target_site in ("explorer", "file explorer", "files"):
                self.speak(f"Searching Explorer for {search_term}.")
                self.open_app("explorer")
                time.sleep(2.0)
                pyautogui.hotkey("ctrl", "e")
                time.sleep(0.3)
                pyautogui.write(search_term, interval=0.03)
                pyautogui.press("enter")
                return True

            # Desktop: VS Code
            if target_site in ("vscode", "visual studio code", "code"):
                self.speak(f"Searching Code for {search_term}.")
                self.open_app("vscode")
                time.sleep(2.5)
                pyautogui.hotkey("ctrl", "shift", "f")
                time.sleep(0.3)
                pyautogui.write(search_term, interval=0.03)
                pyautogui.press("enter")
                return True

            # Direct platform search URL if we know one...
            if target_site in SITE_SEARCH_URLS:
                self.speak(f"Searching {target_site.capitalize()} for {search_term}.")
                url = SITE_SEARCH_URLS[target_site].format(query=encoded_q)
                self.open_url(url, browser_name=target_browser)
                return True

            # ...otherwise this is still a perfectly valid website — we just
            # don't have its search-URL syntax memorized. A Google
            # site-restricted search reliably "searches on" ANY website,
            # known or not, so nothing is ever unsupported.
            domain = target_site if "." in target_site else f"{target_site.replace(' ', '')}.com"
            self.speak(f"Searching {target_site.capitalize()} for {search_term}.")
            self.open_url(
                f"https://www.google.com/search?q={encoded_q}+site:{domain}",
                browser_name=target_browser,
            )
            return True

        # No site detected — search in active window or fall back to Google
        active_win = gw.getActiveWindow()
        active_title = (active_win.title.lower() if active_win else "")

        if any(kw in active_title for kw in ("file explorer", "explorer", "downloads", "documents", "desktop")):
            self.speak(f"Searching Explorer for {query_clean}.")
            pyautogui.hotkey("ctrl", "e")
            time.sleep(0.3)
            pyautogui.write(query_clean, interval=0.03)
            pyautogui.press("enter")
            return True

        if any(kw in active_title for kw in ("visual studio code", "vscode")):
            self.speak(f"Searching Code for {query_clean}.")
            pyautogui.hotkey("ctrl", "shift", "f")
            time.sleep(0.3)
            pyautogui.write(query_clean, interval=0.03)
            pyautogui.press("enter")
            return True

        if any(b in active_title for b in ("chrome", "edge", "firefox", "opera", "brave")):
            self.speak(f"Searching for {query_clean}.")
            pyautogui.press("/")
            time.sleep(0.3)
            pyautogui.hotkey("ctrl", "a")
            time.sleep(0.05)
            pyautogui.write(query_clean, interval=0.03)
            time.sleep(0.2)
            pyautogui.press("enter")
            return True

        self.speak(f"Searching web for {query_clean}.")
        encoded_q = urllib.parse.quote_plus(query_clean)
        self.open_url(f"https://www.google.com/search?q={encoded_q}", browser_name=target_browser)
        return True

    def switch_to_next_window(self):
        windows = [w for w in gw.getAllWindows() if w.title.strip() != "" and w.visible and len(w.title) > 2]
        if not windows:
            self.speak("No valid windows found to switch to.")
            return
        for _ in range(len(windows)):
            self.current_window_index = (self.current_window_index + 1) % len(windows)
            target = windows[self.current_window_index]
            if self._focus_window(target):
                self.speak(f"Switched to {target.title[:15]}")
                return
        self.speak("Could not switch to any available window.")

    def switch_to_specific_window(self, app_name):
        app_name = app_name.strip().lower()
        # Clean common prefixes and suffixes
        for prefix in ("to ", "app ", "the "):
            if app_name.startswith(prefix):
                app_name = app_name[len(prefix):].strip()
        for suffix in (" tab", " window", " page", " site", " website", " app"):
            if app_name.endswith(suffix):
                app_name = app_name[:-len(suffix)].strip()

        if not app_name:
            self.speak("Please tell me which app or website to switch to.")
            return

        # Map common spoken app aliases
        alias_map = {
            "vscode": "visual studio code",
            "code": "visual studio code",
            "insta": "instagram",
            "yt": "youtube",
            "fb": "facebook",
            "cmd": "command prompt",
            "explorer": "file explorer",
            "chrome": "chrome",
            "edge": "edge",
            "firefox": "firefox",
            "whatsapp": "whatsapp",
        }
        target_name = alias_map.get(app_name, app_name)

        windows = [w for w in gw.getAllWindows() if w.title.strip() and len(w.title) > 2]
        titles = {w.title.lower(): w for w in windows}

        target_window = None
        # 1. Direct substring match in open window titles
        for title_lower, w in titles.items():
            if target_name in title_lower or app_name in title_lower:
                target_window = w
                break

        # 2. Fuzzy match in window titles
        if not target_window:
            close_match = get_close_matches(target_name, titles.keys(), n=1, cutoff=0.4)
            if close_match:
                target_window = titles[close_match[0]]

        if target_window:
            if self._focus_window(target_window):
                clean_title = target_window.title.split("-")[0].strip()[:20]
                self.speak(f"Switched to {clean_title}.")
                return
            else:
                self.speak("I found the window but couldn't focus it.")
                return

        # 3. Search browser tabs (UI Automation & Tab Search)
        if self._switch_to_open_website_tab(target_name) or self._switch_to_open_website_tab(app_name):
            self.speak(f"Switched to {app_name}.")
            return

        # 4. Fallback: launch/open target if not currently running
        self.speak(f"I couldn't find an open window for {app_name}. Opening it now.")
        self._open_target(app_name)

    # --- HARDWARE CONTROLS ---
    def _get_volume_interface(self):
        """Return the pycaw EndpointVolume COM interface, or None on error."""
        try:
            import comtypes
            comtypes.CoInitialize()
            device = AudioUtilities.GetSpeakers()
            return device.EndpointVolume
        except Exception as e:
            print(f"[NEXUS] Volume interface error: {e}")
            return None

    def set_system_volume(self, level):
        vol = self._get_volume_interface()
        if vol is None:
            self.speak("Using fallback keyboard volume control.")
            steps = 5
            for _ in range(steps):
                pyautogui.press("volumeup")
            return
        try:
            level = max(0, min(100, int(level)))
            vol.SetMasterVolumeLevelScalar(level / 100.0, None)
            # Unmute when explicitly setting a level so sound actually comes out
            vol.SetMute(0, None)
            self.speak(f"Volume set to {level} percent.")
        except Exception as e:
            print(f"[NEXUS] Volume error: {e}")
            self.speak("I could not set the volume.")

    def mute_system(self):
        """Save current volume then use the real Windows mute flag."""
        vol = self._get_volume_interface()
        if vol is None:
            pyautogui.press("volumemute")
            self.speak("Muted using fallback key.")
            return
        try:
            # Store pre-mute level so unmute can restore it exactly
            self._pre_mute_volume = round(vol.GetMasterVolumeLevelScalar() * 100)
            vol.SetMute(1, None)
            self.speak("Muted.")
        except Exception as e:
            print(f"[NEXUS] Mute error: {e}")
            self.speak("I could not mute the volume.")

    def unmute_system(self):
        """Remove the Windows mute flag and restore pre-mute volume if known."""
        vol = self._get_volume_interface()
        if vol is None:
            pyautogui.press("volumemute")
            self.speak("Unmuted using fallback key.")
            return
        try:
            vol.SetMute(0, None)
            if self._pre_mute_volume is not None:
                vol.SetMasterVolumeLevelScalar(self._pre_mute_volume / 100.0, None)
                self.speak(f"Unmuted. Volume restored to {self._pre_mute_volume} percent.")
                self._pre_mute_volume = None
            else:
                # No stored level — just lift the mute flag and report current level
                current = round(vol.GetMasterVolumeLevelScalar() * 100)
                self.speak(f"Unmuted. Volume is at {current} percent.")
        except Exception as e:
            print(f"[NEXUS] Unmute error: {e}")
            self.speak("I could not unmute the volume.")

    def set_brightness(self, level):
        try:
            level = max(0, min(100, int(level)))
            sbc.set_brightness(level)
            self.speak(f"Brightness set to {level} percent.")
        except Exception as e:
            print(f"[NEXUS] Brightness error: {e}")
            self.speak("Brightness error.")

    def get_current_volume(self):
        vol = self._get_volume_interface()
        if vol is None:
            return None
        try:
            return round(vol.GetMasterVolumeLevelScalar() * 100)
        except Exception as e:
            print(f"[NEXUS] Volume read error: {e}")
            return None

    def adjust_volume(self, delta):
        """Step volume up/down by delta%."""
        current = self.get_current_volume()
        if current is None:
            self.speak("Adjusting volume.")
            key = "volumeup" if delta > 0 else "volumedown"
            steps = abs(delta) // 5 or 1
            for _ in range(steps):
                pyautogui.press(key)
            return
        self.set_system_volume(current + delta)

    def adjust_brightness(self, delta):
        try:
            current = sbc.get_brightness()[0]
            self.set_brightness(current + delta)
        except Exception as e:
            print(f"[NEXUS] Brightness error: {e}")
            self.speak("I couldn't adjust brightness automatically.")

    # --- ACTIONS ---
    def take_screenshot(self):
        desktop_path = os.path.join(os.path.expanduser("~"), "Desktop")
        timestamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        file_path = os.path.join(desktop_path, f"screenshot_{timestamp}.png")
        screenshot = pyautogui.screenshot()
        screenshot.save(file_path)
        self.speak("Screenshot captured and saved to your desktop.")

    def _close_browser_tab_by_title(self, target):
        """
        Find a specific browser tab whose title contains 'target' using UI Automation & pygetwindow,
        switch to it, and close ONLY that tab with Ctrl+W.
        NEVER closes the active tab if target tab is not found!
        """
        target = target.strip().lower()

        # Clean up target URL / prefix / domain
        for prefix in ("https://", "http://", "www."):
            if target.startswith(prefix):
                target = target[len(prefix):]
        for domain_suffix in (".com", ".org", ".net", ".io", ".edu", ".gov"):
            if target.endswith(domain_suffix):
                target = target[:-len(domain_suffix)]

        # Remove trailing noise words
        for suffix in (" tab", " website", " page", " site", " app", " window"):
            if target.endswith(suffix):
                target = target[: -len(suffix)].strip()

        # If target matches an APP_ALIAS pointing to a website, extract domain keyword
        if target in APP_ALIASES and APP_ALIASES[target].startswith("http"):
            alias_url = APP_ALIASES[target].replace("https://", "").replace("http://", "").replace("www.", "")
            url_keyword = alias_url.split(".")[0]
            if url_keyword:
                target = url_keyword

        browser_keywords = ("edge", "chrome", "firefox", "opera", "brave")

        # 1. Active window title match across browser windows
        try:
            all_windows = gw.getAllWindows()
            candidates = []
            for w in all_windows:
                title = w.title.strip().lower()
                if not title or len(title) < 3:
                    continue
                is_browser = any(b in title for b in browser_keywords)
                if not is_browser:
                    continue
                if target in title:
                    score = 0 if title.startswith(target) else 1
                    candidates.append((score, w))

            if candidates:
                candidates.sort(key=lambda x: x[0])
                win = candidates[0][1]
                if self._focus_window(win):
                    time.sleep(0.05)
                    pyautogui.hotkey("ctrl", "w")
                    self.speak(f"Closed {target} tab.")
                    return True
        except Exception as e:
            print(f"[NEXUS] Window title search error: {e}")

        # 2. UI Automation tab control inspection across browser windows
        if UIAUTOMATION_AVAILABLE and auto:
            try:
                root = auto.GetRootControl()
                for win in root.GetChildren():
                    win_name = win.Name.lower()
                    if any(b in win_name for b in browser_keywords):
                        for control in win.GetDescendants():
                            if control.ControlType == auto.ControlType.TabItemControl:
                                tab_title = control.Name.lower()
                                if target in tab_title:
                                    # Target tab found! Select it, then close it
                                    control.Click(simulateMove=False)
                                    time.sleep(0.05)
                                    pyautogui.hotkey("ctrl", "w")
                                    self.speak(f"Closed {target} tab.")
                                    return True
            except Exception as e:
                print(f"[NEXUS] UIAutomation tab search error: {e}")

        # 3. Chromium Tab Search (Ctrl+Shift+A) as fallback — ONLY close if verified match
        try:
            browser_wins = [w for w in gw.getAllWindows() if any(b in w.title.lower() for b in browser_keywords) and w.visible]
            if browser_wins:
                bwin = browser_wins[0]
                if self._focus_window(bwin):
                    time.sleep(0.05)
                    pyautogui.hotkey("ctrl", "shift", "a")
                    time.sleep(0.1)
                    pyautogui.write(target, interval=0.01)
                    time.sleep(0.1)
                    pyautogui.press("enter")
                    time.sleep(0.1)
                    
                    active_win = gw.getActiveWindow()
                    active_title = (active_win.title.lower() if active_win else "")
                    if target in active_title:
                        pyautogui.hotkey("ctrl", "w")
                        self.speak(f"Closed {target} tab.")
                        return True
                    else:
                        pyautogui.press("esc")
        except Exception as e:
            print(f"[NEXUS] Chromium tab search fallback error: {e}")
        return False

    def close_target(self, target):
        """Finds and closes matching tabs, processes, or windows."""
        target = target.lower().strip()

        for noise in (" tab", " website", " page", " window", " app"):
            if target.endswith(noise):
                target = target[: -len(noise)].strip()

        if "currency" in target:
            self.speak("I cannot close the currency page. It is protected.")
            return True

        # 1. Try browser tab close first (works for websites)
        if self._close_browser_tab_by_title(target):
            return True

        # 2. Try killing process by name
        if self._kill_process(target):
            self.speak(f"Closed {target}.")
            return True

        # 3. Window title match + Alt+F4
        try:
            all_windows = gw.getAllWindows()
            matching_windows = [
                w for w in all_windows
                if w.title.strip() and len(w.title) > 2 and target in w.title.lower()
            ]

            if not matching_windows:
                return False

            count = 0
            for win in matching_windows:
                if "currency" in win.title.lower():
                    continue
                if not self._focus_window(win):
                    continue
                time.sleep(0.3)
                pyautogui.hotkey("alt", "f4")
                count += 1

            if count > 0:
                self.speak(f"Closed {target}.")
                return True
            return False
        except Exception as e:
            print(f"[NEXUS] Close error: {e}")
            return False

    # --- STANDALONE LISTENING (only used when this file is run by itself) ---
    def listen(self):
        r = sr.Recognizer()
        r.dynamic_energy_threshold = True
        with sr.Microphone() as source:
            print("\n[LISTENING...]")
            r.adjust_for_ambient_noise(source, duration=0.8)
            try:
                audio = r.listen(source, timeout=5, phrase_time_limit=5)
                query = r.recognize_google(audio).lower()
                print(f"[YOU SAID]: {query}")
                return query
            except (sr.UnknownValueError, sr.RequestError, sr.WaitTimeoutError):
                return ""
            except Exception:
                return ""

    # --- MAIN ENGINE ---
    def process_command(self, query):
        print(f"[COMMAND] {query}")
        raw_command = self._normalize_command(query)
        command, target_browser = self._extract_browser_and_clean_query(raw_command)

        # A spoken search is often naturally split into two phrases:
        # "Nexus, search" followed by the actual query. Keep that second
        # phrase out of the generic active-app keyboard fallback.
        if self.awaiting_search_query:
            self.awaiting_search_query = False
            if command:
                return self.search_in_active_app_or_website(
                    command, target_browser=target_browser
                )
            self.speak("Please tell me what to search for.")
            return True

        # Two-turn shutdown confirmation
        if self.awaiting_shutdown_confirm:
            self.awaiting_shutdown_confirm = False
            if "yes" in command or "confirm" in command:
                self.speak("Shutting down now.")
                os.system("shutdown /s /t 5")
                return False
            self.speak("Shutdown cancelled.")
            return True

        # Hands-free recommendation response turn
        if getattr(self, "awaiting_browser_recommend_confirm", False):
            self.awaiting_browser_recommend_confirm = False
            for b in ("chrome", "firefox", "edge", "brave", "opera"):
                if b in command:
                    self.cfg["browser"] = b
                    try:
                        with open("config.json", "w") as f:
                            json.dump(self.cfg, f, indent=2)
                    except Exception:
                        pass
                    self.speak(f"Default browser set to {b.capitalize()}.")
                    return True
            self.speak("I didn't hear a recognized browser. Keeping current browser.")
            return True

        # Hands-free unlock password entry
        if getattr(self, "awaiting_unlock_password", False):
            self.awaiting_unlock_password = False
            if any(p in command for p in ("no password", "no pin", "none", "skip", "just enter", "no")):
                pyautogui.press("enter")
                self.speak("Pressed enter. Welcome back.")
            else:
                # Extract the spoken password and type it
                password = command.strip()
                # Remove common speech noise
                for noise in ("my password is", "password is", "the password is", "type", "enter"):
                    password = password.replace(noise, "").strip()
                if password:
                    pyautogui.typewrite(password, interval=0.03)
                    pyautogui.press("enter")
                    self.speak("Password entered. Welcome back.")
                    # Offer to save for next time
                    self.awaiting_save_password = password
                    self.speak("Would you like me to remember this password for next time? Say yes or no.")
                else:
                    pyautogui.press("enter")
                    self.speak("Pressed enter. Welcome back.")
            return True

        # Save password confirmation
        if getattr(self, "awaiting_save_password", None):
            pw_to_save = self.awaiting_save_password
            self.awaiting_save_password = None
            if "yes" in command or "save" in command or "remember" in command:
                self.cfg["unlock_password"] = pw_to_save
                try:
                    with open("config.json", "w") as f:
                        json.dump(self.cfg, f, indent=2)
                except Exception:
                    pass
                self.speak("Password saved. I'll enter it automatically next time.")
            else:
                self.speak("Okay, I won't save it.")
            return True

        # Browser recommendation query
        if any(p in command for p in ("recommend browser", "which browser do you recommend", "what browser do you recommend", "suggest browser")):
            self.awaiting_browser_recommend_confirm = True
            self.speak("I recommend Google Chrome or Microsoft Edge. Which browser would you like to use?")
            return True

        # BROWSER SELECTION & CONFIGURATION
        if any(p in command for p in ("set browser to", "change browser to", "use browser", "set default browser")):
            for b in ("chrome", "firefox", "edge", "brave", "opera"):
                if b in command:
                    self.cfg["browser"] = b
                    try:
                        with open("config.json", "w") as f:
                            json.dump(self.cfg, f, indent=2)
                    except Exception:
                        pass
                    self.speak(f"Set default browser to {b.capitalize()}.")
                    return True
        elif command in ("which browser", "what browser", "current browser"):
            b = self.cfg.get("browser", "default browser")
            self.speak(f"Current browser is set to {b}.")
            return True

        # 1. VOLUME / BRIGHTNESS
        if re.search(r"\b(volume|sound|audio)\b", command):
            match = re.search(r"(\d+)", command)
            if match and ("set" in command or "to" in command or "at" in command or "make" in command or "percent" in command or command.startswith("volume")):
                self.set_system_volume(match.group(1))
                return True

        if any(p in command for p in ("volume up", "turn up volume", "turn up the volume", "louder", "increase volume", "raise volume", "increase the volume")):
            self.adjust_volume(self.cfg.get("volume_step", 10))
            return True
        elif any(p in command for p in ("volume down", "turn down volume", "turn down the volume", "quieter", "decrease volume", "lower volume", "lower the volume")):
            self.adjust_volume(-self.cfg.get("volume_step", 10))
            return True
        elif "unmute" in command:
            self.unmute_system()
            return True
        elif "mute" in command:
            self.mute_system()
            return True
        elif "max volume" in command or "full volume" in command or "volume max" in command:
            self.set_system_volume(100)
            return True

        elif "set brightness to" in command or "brightness to" in command or "brightness at" in command:
            match = re.search(r"(\d+)", command)
            if match:
                self.set_brightness(match.group(1))
                return True
        elif "brightness up" in command or "brighten" in command or "increase brightness" in command or "make it brighter" in command:
            self.adjust_brightness(self.cfg.get("brightness_step", 10))
            return True
        elif "brightness down" in command or "dim" in command or "decrease brightness" in command or "make it darker" in command:
            self.adjust_brightness(-self.cfg.get("brightness_step", 10))
            return True

        # 2. WINDOW MANAGEMENT
        elif "minimize" in command:
            pyautogui.hotkey("win", "down")
            self.speak("Window minimized.")
            return True
        elif "maximize" in command or "fullscreen" in command:
            pyautogui.hotkey("win", "up")
            self.speak("Window maximized.")
            return True
        elif "snap left" in command or "left" in command and "snap" in command:
            pyautogui.hotkey("win", "left")
            self.speak("Snapped left.")
            return True
        elif "snap right" in command or "right" in command and "snap" in command:
            pyautogui.hotkey("win", "right")
            self.speak("Snapped right.")
            return True
        elif "show desktop" in command or "hide all windows" in command or "desktop" in command and "show" in command:
            pyautogui.hotkey("win", "d")
            self.speak("Showing desktop.")
            return True
        elif any(p in command for p in ("switch app to", "switch to", "focus on", "go to app")):
            pattern = r"^.*(?:switch app to|switch to|focus on|go to app)"
            app_name = re.sub(pattern, "", command).strip()
            if app_name:
                self.switch_to_specific_window(app_name)
            else:
                self.speak("Please tell me which app or website to switch to.")
            return True
        elif "switch app" in command or "next window" in command or "next app" in command:
            self.switch_to_next_window()
            return True
        elif "previous window" in command or "previous app" in command:
            pyautogui.hotkey("alt", "shift", "tab")
            self.speak("Switched to the previous window.")
            return True
        elif "close window" in command or "close app" in command:
            pyautogui.hotkey("alt", "f4")
            self.speak("Closed the active window.")
            return True

        # 3. BROWSER / TAB OPERATIONS
        elif any(kw in command for kw in ("next tab", "switch tab", "change tab")):
            if self._focus_browser_window():
                time.sleep(0.3)
                pyautogui.hotkey("ctrl", "tab")
                self.speak("Switched to the next tab.")
            else:
                self.speak("No browser window is currently open.")
            return True
        elif "previous tab" in command or "last tab" in command:
            if self._focus_browser_window():
                time.sleep(0.3)
                pyautogui.hotkey("ctrl", "shift", "tab")
                self.speak("Switched to the previous tab.")
            else:
                self.speak("No browser window is currently open.")
            return True
        elif "new tab" in command or "open tab" in command:
            if self._focus_browser_window():
                time.sleep(0.3)
                pyautogui.hotkey("ctrl", "t")
                self.speak("Opened a new browser tab.")
            else:
                self.speak("No browser window is currently open.")
            return True
        elif command.strip() in ("close tab", "close the tab", "close this tab"):
            if self._focus_browser_window():
                time.sleep(0.3)
                pyautogui.hotkey("ctrl", "w")
                self.speak("Closed the tab.")
            else:
                self.speak("No browser window is currently open.")
            return True
        elif "reopen tab" in command or "restore tab" in command or "undo close tab" in command:
            if self._focus_browser_window():
                time.sleep(0.3)
                pyautogui.hotkey("ctrl", "shift", "t")
                self.speak("Restored the last closed tab.")
            else:
                self.speak("No browser window is currently open.")
            return True
        elif "bookmark" in command or "bookmark page" in command:
            if self._focus_browser_window():
                time.sleep(0.3)
                pyautogui.hotkey("ctrl", "d")
                self.speak("Bookmarked this page.")
            return True
        elif "open history" in command or "history" in command and "open" in command:
            if self._focus_browser_window():
                time.sleep(0.3)
                pyautogui.hotkey("ctrl", "h")
                self.speak("Opening browser history.")
            return True
        elif "open downloads" in command or "downloads" in command and "open" in command:
            if self._focus_browser_window():
                time.sleep(0.3)
                pyautogui.hotkey("ctrl", "j")
                self.speak("Opening browser downloads.")
            return True

        # 4. NAVIGATION & SCROLL
        elif "scroll down" in command:
            pyautogui.scroll(-800)
            self.speak("Scrolling down.")
            return True
        elif "scroll up" in  command:
            pyautogui.scroll(800)
            self.speak("Scrolling up.")
            return True
        elif "page down" in command:
            pyautogui.press("pagedown")
            self.speak("Page down.")
            return True
        elif "page up" in command:
            pyautogui.press("pageup")
            self.speak("Page up.")
            return True
        elif "zoom in" in command:
            pyautogui.hotkey("ctrl", "+")
            self.speak("Zooming in.")
            return True
        elif "zoom out" in command:
            pyautogui.hotkey("ctrl", "-")
            self.speak("Zooming out.")
            return True
        elif "reset zoom" in command or "zoom reset" in command:
            pyautogui.hotkey("ctrl", "0")
            self.speak("Zoom reset.")
            return True

        # 5. MEDIA CONTROLS
        elif "play" in command or "pause" in command or "play pause" in command:
            pyautogui.press("space")
            self.speak("Toggled media playback.")
            return True
        elif "mute media" in command or "mute audio" in command:
            pyautogui.press("volumemute")
            self.speak("Media muted.")
            return True
        elif "next track" in command or "next song" in command or "skip" in command:
            pyautogui.press("nexttrack")
            self.speak("Playing the next track.")
            return True
        elif "previous track" in command or "previous song" in command or "last track" in command:
            pyautogui.press("prevtrack")
            self.speak("Playing the previous track.")
            return True

        # 6. TEXT EDITING
        elif "select all" in command:
            pyautogui.hotkey("ctrl", "a")
            self.speak("Selected all.")
            return True
        elif "copy" in command and "copy to" not in command:
            pyautogui.hotkey("ctrl", "c")
            self.speak("Copied to clipboard.")
            return True
        elif "cut" in command:
            pyautogui.hotkey("ctrl", "x")
            self.speak("Cut the selection.")
            return True
        elif "paste" in command:
            pyautogui.hotkey("ctrl", "v")
            self.speak("Pasted from clipboard.")
            return True
        elif "undo" in command:
            pyautogui.hotkey("ctrl", "z")
            self.speak("Undo.")
            return True
        elif "redo" in command:
            pyautogui.hotkey("ctrl", "y")
            self.speak("Redo.")
            return True
        elif "save file" in command or "save" in command:
            pyautogui.hotkey("ctrl", "s")
            self.speak("Saved.")
            return True
        elif "enter" in command or "press enter" in command:
            self._press_key_native(0x0D)
            pyautogui.press("enter")
            self.speak("Enter pressed.")
            return True
        elif "backspace" in command or "delete text" in command or "delete" in command:
            pyautogui.press("backspace")
            self.speak("Backspace pressed.")
            return True
        elif "escape" in command or "cancel" in command:
            pyautogui.press("esc")
            self.speak("Escape pressed.")
            return True

        # 7. MOUSE ACTIONS
        elif "click" in command and "right" not in command and "double" not in command:
            pyautogui.click()
            self.speak("Clicked.")
            return True
        elif "right click" in command or "right-click" in command:
            pyautogui.rightClick()
            self.speak("Right clicked.")
            return True
        elif "double click" in command or "double-click" in command:
            pyautogui.doubleClick()
            self.speak("Double clicked.")
            return True

        # 8. SYSTEM UTILITY COMMANDS
        elif "open task manager" in command:
            pyautogui.hotkey("ctrl", "shift", "esc")
            self.speak("Opening Task Manager.")
            return True
        # LAPTOP UNLOCK & OPENING & PASSWORD MANAGEMENT
        elif any(p in command for p in ("set unlock password", "save unlock password")):
            pw = re.sub(r"^.*(?:set unlock password|save unlock password)", "", command).strip()
            if pw:
                self.cfg["unlock_password"] = pw
                try:
                    with open("config.json", "w") as f:
                        json.dump(self.cfg, f, indent=2)
                except Exception:
                    pass
                self.speak("Unlock password saved successfully.")
            else:
                self.speak("Please specify the password to save.")
            return True

        elif any(p in command for p in ("clear unlock password", "remove unlock password", "delete unlock password")):
            self.cfg["unlock_password"] = ""
            try:
                with open("config.json", "w") as f:
                    json.dump(self.cfg, f, indent=2)
            except Exception:
                pass
            self.speak("Unlock password cleared.")
            return True

        elif any(p in command for p in ("open laptop", "unlock laptop", "open pc", "unlock pc", "open computer", "unlock computer", "wake laptop", "wake screen", "turn on screen", "wake up screen", "open lap top", "unlock lap top", "excess growth laptop", "access laptop", "open screen", "turn on laptop")):
            try:
                import ctypes
                ctypes.windll.kernel32.SetThreadExecutionState(0x80000003)
                ctypes.windll.user32.mouse_event(0x0001, 0, 1, 0, 0)
            except Exception:
                pass
            # 1. Send Space to wake display & clock screen
            self._press_key_native(0x20)
            pyautogui.press("space")
            time.sleep(0.5)

            # 2. Send Enter to activate Sign In
            self._press_key_native(0x0D)
            pyautogui.press("enter")
            time.sleep(0.5)

            stored_pw = self.cfg.get("unlock_password", "")
            if stored_pw:
                pyautogui.typewrite(stored_pw, interval=0.05)
                time.sleep(0.3)
                self._press_key_native(0x0D)
                pyautogui.press("enter")
                self.speak("Laptop opened and unlocked. Welcome back.")
            else:
                # 3. Send Enter again to Sign In without password
                self._press_key_native(0x0D)
                pyautogui.press("enter")
                time.sleep(0.3)
                self._press_key_native(0x0D)
                pyautogui.press("enter")
                self.speak("Laptop opened.")
            return True
        elif "lock laptop" in command or "lock pc" in command or "lock computer" in command:
            self.speak("Locking the system.")
            os.system("rundll32.exe user32.dll,LockWorkStation")
            return True
        elif "take screenshot" in command or "screenshot" in command or "screencap" in command:
            self.take_screenshot()
            return True

        # 9. HELP
        elif "help" in command or "what can you do" in command or "list commands" in command or "show commands" in command:
            self.speak(
                "I can open apps, websites, folders, adjust volume and brightness, switch windows, scroll pages, take screenshots, "
                "control media playback, and do text editing shortcuts. Say open followed by the app or website name, or say volume up, brightness down, search for, or close window."
            )
            return True

        # 10. APP LAUNCH / FOLDER / SITE OPENING
        elif re.search(r"\b(open|launch|run|visit|go to|show|open folder)\b", command):
            target = re.sub(r"\b(open|launch|run|visit|go to|show|open folder)\b", "", command, count=1).strip()
            if target:
                if self._open_target(target, browser_name=target_browser):
                    return True
                if target.startswith("http") or ".com" in target or ".org" in target or ".net" in target:
                    url = target if target.startswith("http") else f"https://{target}"
                    self.speak(f"Opening {target}.")
                    self.open_url(url, browser_name=target_browser)
                    return True
                # Last resort: Windows Search
                self.speak(f"Searching Windows for {target}.")
                pyautogui.press("win")
                time.sleep(0.5)
                pyautogui.write(target)
                pyautogui.press("enter")
                return True

        # 11. SEARCH IN ACTIVE WEBSITE OR APP
        elif any(kw in command for kw in ("search for", "search in", "search page", "search bar", "web search", "search web", "search online", "google search", "search", "google", "look up", "find")):
            search_query = re.sub(r"\b(search for|search in|search page|search bar|web search|search web|search online|google search|search|google|look up|find)\b", "", command).strip()
            if search_query:
                return self.search_in_active_app_or_website(search_query, target_browser=target_browser)
            else:
                self.awaiting_search_query = True
                self.speak("Please tell me what to search for.")
                return True

        # 11. CLOSING
        elif "close" in command:
            # "close tab" / "close this tab" with no specific site → just Ctrl+W
            if command.strip() in ("close tab", "close the tab", "close this tab"):
                pyautogui.hotkey("ctrl", "w")
                self.speak("Closed the current tab.")
                return True
            # "close <something>" — extract target and let close_target() decide
            # whether it's a browser tab, a process, or a window.
            target = re.sub(r"^close\s+", "", command).strip()
            # Strip leading 'the' / 'my' for natural speech
            target = re.sub(r"^(the|my|this)\s+", "", target).strip()
            if target:
                if not self.close_target(target):
                    self.speak(f"I couldn't find {target} to close.")
                return True
            # No target at all → close whatever is currently in focus
            pyautogui.hotkey("alt", "f4")
            self.speak("Closed the current window.")
            return True

        # 12. HELP
        elif "help" in command or "what can you do" in command or "list commands" in command or "show commands" in command:
            self.speak(
                "I can open apps, websites, folders, adjust volume and brightness, switch windows, scroll pages, take screenshots, "
                "control media playback, and do text editing shortcuts. Say open followed by the app or website name, or say volume up, brightness down, search for, or close window."
            )
            return True

        # 13. SYSTEM ACTIONS
        elif "shutdown" in command or "shut down" in command:
            self.awaiting_shutdown_confirm = True
            self.speak("Are you sure you want to shut down? Say yes to confirm.")
            return True

        # 14. FALLBACK
        self.speak("Sorry, I can't process your request.")
        return True

    def run(self):
        """Standalone mode — only used when this file is run by itself."""
        from core import Listener
        listener = Listener()
        listener.start()
        self.speak("Nexus systems online. All modules active.")
        try:
            while True:
                query = listener.get(timeout=1)
                if not query:
                    continue
                if not self.process_command(query):
                    break
        except KeyboardInterrupt:
            print("\n[NEXUS] Shutting down.")
            listener.stop()


if __name__ == "__main__":
    nexus = NexusAssistant()
    nexus.run()
