import datetime as dt
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6.QtWidgets import QApplication, QPushButton  # noqa: E402

app = QApplication([])

import gui.main_window  # noqa: E402,F401
from gui.calendar_dialogs import MeetingPromptDialog  # noqa: E402
from gui.meeting_prompt import build_candidate  # noqa: E402

start = dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=2)
event = {
    "id": "x",
    "summary": "Smoke test meeting",
    "start": {"dateTime": start.isoformat()},
    "description": "https://acme.zoom.us/j/123456789",
}
cand = build_candidate(event, ["zoom", "zoom_cc"])
assert cand is not None and cand.source_keys == ("zoom", "zoom_cc")

sources = [("zoom", "Zoom"), ("zoom_cc", "Zoom Captions")]
dlg = MeetingPromptDialog(cand, sources, snooze_minutes=5, parent=None)
assert dlg.result_action == "snooze"
assert dlg.selected_source_key() == "zoom"

buttons = {b.text(): b for b in dlg.findChildren(QPushButton)}
assert set(buttons) == {"Skip this meeting", "Snooze 5 min", "Start recording"}, buttons.keys()

buttons["Start recording"].click()
assert dlg.result_action == "start"

dlg2 = MeetingPromptDialog(cand, [("zoom", "Zoom")], snooze_minutes=5, parent=None)
assert dlg2.selected_source_key() == "zoom"
{b.text(): b for b in dlg2.findChildren(QPushButton)}["Skip this meeting"].click()
assert dlg2.result_action == "skip"

print("dialog smoke test OK")
