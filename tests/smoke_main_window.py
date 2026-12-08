import datetime as dt
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP_HOME = Path(tempfile.mkdtemp(prefix="tr_smoke_home_"))
os.environ["HOME"] = str(TMP_HOME)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(ROOT))

support = TMP_HOME / "Library" / "Application Support" / "TranscriptRecorder"
support.mkdir(parents=True)
export_dir = TMP_HOME / "export"
export_dir.mkdir()
cfg = json.loads((ROOT / "config.json").read_text())
cfg["client_settings"]["export_directory"] = str(export_dir)
(support / "config.json").write_text(json.dumps(cfg))

from PyQt6.QtGui import QCloseEvent  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

app = QApplication([])

import gui.main_window as mw  # noqa: E402
from gui.calendar_integration import CalendarConfig  # noqa: E402

assert str(mw.CONFIG_PATH).startswith(str(TMP_HOME)), mw.CONFIG_PATH

mw.AXIsProcessTrusted = lambda: True


class _NoNetworkUpdateWorker:
    def __init__(self, *a, **k):
        self.update_available = type("S", (), {"connect": lambda s, f: None})()

    def start(self):
        pass


mw.UpdateCheckWorker = _NoNetworkUpdateWorker

win = mw.TranscriptRecorderApp()
assert "zoom" in win._discovered_sources, list(win._discovered_sources)
assert win._calendar_prompt_action.isCheckable() and not win._calendar_prompt_action.isChecked()
assert win.config["calendar_prompt"] == {"enabled": False, "lead_minutes": 2}

secret = TMP_HOME / "client_secret.json"
secret.write_text("{}")
token = TMP_HOME / "token.json"
token.write_text("{}")
win._calendar_config = CalendarConfig(
    enabled=True, client_secret_path=str(secret), token_path=str(token),
)
mw._HAS_GOOGLE = True
import gui.calendar_integration as ci  # noqa: E402
ci._HAS_GOOGLE = True

win._request_prompt_refresh = lambda force=False: None

win.config["calendar_prompt"]["enabled"] = True
win._sync_meeting_prompt()
assert win._prompt_running and win._calendar_prompt_action.isChecked()

now = dt.datetime.now(dt.timezone.utc).astimezone()
event = {
    "id": "smoke1",
    "summary": "Smoke meeting",
    "start": {"dateTime": (now + dt.timedelta(minutes=1)).isoformat()},
    "description": "Join https://acme.zoom.us/j/123456789",
}
win._prompt_events = [event]
win._prompt_events_date = now.date().isoformat()

shown = []
win._show_meeting_prompt = lambda cand: shown.append(cand)
win._on_prompt_tick()
assert len(shown) == 1 and shown[0].name == "Smoke meeting", shown
assert win._prompt_timer.isActive()

win.is_recording = True
win._on_prompt_tick()
assert len(shown) == 1, "recording must suppress prompts"
win.is_recording = False

class FakeTray:
    def __init__(self):
        self.messages = []
    def isVisible(self):
        return True
    def hide(self):
        pass
    def showMessage(self, *a, **k):
        self.messages.append(a)

win.tray_icon = FakeTray()
assert win._background_prompt_active()

win._has_accessibility = True
started = []
win._on_start_recording = lambda: (started.append(True), setattr(win, "is_recording", True))
win._on_calendar_event_selected = lambda data: started.append(("details", data["name"]))
win.app_combo.setCurrentIndex(0)
cand = shown[0]
win._start_recording_from_prompt(cand, "zoom")
assert win.selected_app_key == "zoom", win.selected_app_key
assert win.recorder_instance is not None and win.current_recording_path is not None
assert ("details", "Smoke meeting") in started and True in started, started
assert win.is_recording

win.is_recording = False
win._calendar_config = CalendarConfig(enabled=False, client_secret_path="", token_path=str(token))
win._on_prompt_tick()
assert not win._prompt_running, "disabling calendar must stop prompting"

win._sync_meeting_prompt()
assert not win._prompt_running
win._quitting = False
ev = QCloseEvent()
win.closeEvent(ev)
assert ev.isAccepted(), "non-spontaneous close must quit"

shutil.rmtree(TMP_HOME, ignore_errors=True)
print("main window smoke test OK")
