"""
Test suite for NEXUS AI System & Commands
==========================================
Verifies that prefix stripping, eye-tracking/dictation toggles, smart site tab
switching, unlock laptop, and app launch routines work cleanly with 0 errors.
"""
import sys
import json
import os
import re

print("[TEST] Initializing test suite...")

# 1. Test Config Loading
from core import load_config, DEFAULT_CONFIG
cfg = load_config()
print(f"[TEST] Config loaded: {cfg}")

# 2. Test Intent Recognition
import intents
assert intents.is_command("open youtube in chrome"), "Failed to match open command"
assert intents.is_command("nexus open notepad"), "Failed to match nexus open notepad"
assert intents.is_command("unlock laptop"), "Failed to match unlock laptop"
assert intents.is_command("wake screen"), "Failed to match wake screen"
assert intents.is_eye_tracking_start("start eye tracking"), "Failed to match eye tracking start"
assert intents.is_eye_tracking_stop("stop eye mouse"), "Failed to match eye tracking stop"
print("[TEST] Intents test PASSED.")

# 3. Test Wake Word Stripping Logic
allowed_wake_words = {"nexus", "nexas", "nexes", "enxus"}
wake_pattern = r"\b(?:" + "|".join(re.escape(w) for w in allowed_wake_words) + r"|hey)\b"

t1 = re.sub(wake_pattern, "", "nexus open notepad", flags=re.IGNORECASE).strip()
assert t1 == "open notepad", f"Prefix strip failed: '{t1}'"

t2 = re.sub(wake_pattern, "", "nexus nexus open chrome", flags=re.IGNORECASE).strip()
assert t2 == "open chrome", f"Double wake word strip failed: '{t2}'"

t3 = re.sub(wake_pattern, "", "hey nexus open instagram.com", flags=re.IGNORECASE).strip()
assert t3 == "open instagram.com", f"Hey nexus strip failed: '{t3}'"
print("[TEST] Wake word prefix stripping test PASSED.")

# 4. Test OPEN.py NexusAssistant Engine
from OPEN import NexusAssistant, APP_ALIASES, FOLDER_ALIASES

assistant = NexusAssistant(cfg=cfg)

# Test speak & helper methods existence
assert hasattr(assistant, "speak"), "NexusAssistant missing speak method"
assert hasattr(assistant, "_focus_window"), "NexusAssistant missing _focus_window method"
assert hasattr(assistant, "_normalize_command"), "NexusAssistant missing _normalize_command method"
assert hasattr(assistant, "_kill_process"), "NexusAssistant missing _kill_process method"
assert hasattr(assistant, "_open_target"), "NexusAssistant missing _open_target method"

# Mock speak & open_url so tests run quietly
speak_logs = []
assistant.speak = lambda txt: speak_logs.append(txt)

opened_urls = []
assistant.open_url = lambda url, browser_name=None: opened_urls.append((url, browser_name))

# Mock site tab switcher
switched_tabs = []
assistant._switch_to_open_website_tab = lambda target: switched_tabs.append(target) or False

# Test process_command routes
print("[TEST] Testing command routing & smart site opening logic...")

# Test nexus open app without prefix error
speak_logs.clear()
norm_cmd = assistant._normalize_command("nexus open notepad")
assert norm_cmd == "open notepad", f"Normalization failed: '{norm_cmd}'"

# Test open instagram.com on edge
opened_urls.clear()
switched_tabs.clear()
speak_logs.clear()
res = assistant.process_command("open instagram.com on edge")
assert res is True, "process_command failed on open instagram.com on edge"
assert len(opened_urls) > 0 and opened_urls[-1][0] == "https://instagram.com" and opened_urls[-1][1] == "edge", f"URL open failed: {opened_urls}"
assert speak_logs[-1] == "Opening instagram.", f"Unexpected speak output: {speak_logs}"

# Test open instagram (opens site directly)
speak_logs.clear()
res = assistant.process_command("open instagram")
assert res is True
assert "Opening instagram" in speak_logs[-1], f"Open output failed: {speak_logs}"

# Test switch to instagram (switches to tab)
assistant._switch_to_open_website_tab = lambda target: True if target == "instagram" else False
speak_logs.clear()
res = assistant.process_command("switch to instagram")
assert res is True
assert "Switched to instagram" in speak_logs[-1], f"Smart switch output failed: {speak_logs}"

# Test open laptop command
speak_logs.clear()
res = assistant.process_command("open laptop")
assert res is True, "process_command failed on open laptop"
assert "Laptop opened" in speak_logs[-1], f"Open laptop speak output failed: {speak_logs}"

# Test set unlock password command
speak_logs.clear()
res = assistant.process_command("set unlock password secret123")
assert res is True
assert "saved successfully" in speak_logs[-1], f"Set unlock password failed: {speak_logs}"
assert assistant.cfg.get("unlock_password") == "secret123"

# Test clear unlock password command
speak_logs.clear()
res = assistant.process_command("clear unlock password")
assert res is True
assert "cleared" in speak_logs[-1]
assert assistant.cfg.get("unlock_password") == ""

# Test switch app to chrome command
speak_logs.clear()
res = assistant.process_command("switch app to chrome")
assert res is True
assert len(speak_logs) > 0, "Switch app to chrome failed to log speak output"

# Test in-page search command
speak_logs.clear()
res = assistant.process_command("search python tutorial")
assert res is True
assert "Searching" in speak_logs[-1], f"In-page search failed: {speak_logs}"

# Test site-specific search command
speak_logs.clear()
res = assistant.process_command("search machine learning on linkedin")
assert res is True
assert "Searching Linkedin" in speak_logs[0] or "Searching" in speak_logs[0], f"Site search failed: {speak_logs}"

# Test search spotify for any song command
speak_logs.clear()
res = assistant.process_command("search spotify for any song")
assert res is True
assert "Searching Spotify" in speak_logs[0] or "Searching" in speak_logs[0], f"Spotify search failed: {speak_logs}"

# 5. Test Dictation & Eye Tracking Handlers
from DICTATION import DictationMode
dict_mode = DictationMode()
dict_mode.start()
assert dict_mode.active is True
dict_mode.stop()
assert dict_mode.active is False
print("[TEST] Dictation & Eye tracking test PASSED.")

print("\n[SUCCESS] All NEXUS tests passed clean!")
