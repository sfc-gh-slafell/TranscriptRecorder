"""
Meeting-start prompt logic for Transcript Recorder.

Pure scheduling and eligibility rules (no Qt, no network) that decide which
Google Calendar events should trigger a "start recording?" prompt and when.
The GUI layer owns timers, dialogs, and session creation.
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

DEFAULT_LEAD_MINUTES = 2
GRACE_MINUTES = 5
SNOOZE_MINUTES = 5

# (platform_display_name, platform_key, url patterns).  Only real join URLs
# count; descriptive text such as "Join Zoom Meeting" is not a link.
_LINK_PATTERNS: List[Tuple[str, str, List[re.Pattern]]] = [
    ("Google Meet", "meet", [
        re.compile(r"https://meet\.google\.com/[a-z0-9-]+", re.IGNORECASE),
    ]),
    ("Zoom", "zoom", [
        re.compile(r"https://[\w.-]*zoom\.us/(?:j|my|s|wc/join)/[\w.-]+", re.IGNORECASE),
    ]),
    ("Microsoft Teams", "msteams", [
        re.compile(
            r"https://teams\.(?:microsoft|live)\.com/(?:l/meetup-join|meet)/\S+",
            re.IGNORECASE,
        ),
    ]),
    ("WebEx", "webex", [
        re.compile(r"https://[\w.-]*webex\.com/\S+", re.IGNORECASE),
    ]),
    ("Slack", "slack", [
        re.compile(r"https://[\w.-]*slack\.com/\S*huddle\S*", re.IGNORECASE),
    ]),
]

# Platform key -> capture source keys that can record it, in preference order.
PLATFORM_SOURCE_KEYS: Dict[str, Tuple[str, ...]] = {
    "meet": ("meet",),
    "zoom": ("zoom", "zoom_cc"),
    "msteams": ("msteams",),
    "webex": ("webex",),
    "slack": ("slack",),
}


@dataclass(frozen=True)
class MeetingCandidate:
    """A calendar event that is eligible for a start-recording prompt."""
    key: str
    event: Dict[str, Any]
    name: str
    start: dt.datetime
    platform_name: str
    platform_key: str
    source_keys: Tuple[str, ...]


def find_meeting_link(event: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    """Return ``(platform_name, platform_key)`` for the event's join link.

    Checks Google's structured conference fields first, then the location
    and description text.  Returns ``None`` when no join URL is present.
    """
    texts: List[str] = []
    hangout = event.get("hangoutLink")
    if hangout:
        texts.append(str(hangout))
    for entry in (event.get("conferenceData") or {}).get("entryPoints", []) or []:
        uri = entry.get("uri")
        if uri:
            texts.append(str(uri))
    for field in ("location", "description"):
        value = event.get(field)
        if value:
            texts.append(str(value))

    for text in texts:
        for name, key, patterns in _LINK_PATTERNS:
            if any(p.search(text) for p in patterns):
                return name, key
    return None


def parse_start(event: Dict[str, Any]) -> Optional[dt.datetime]:
    """Return the event's timezone-aware start, or ``None`` for all-day/invalid."""
    raw = (event.get("start") or {}).get("dateTime")
    if not raw:
        return None
    try:
        parsed = dt.datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed


def _is_declined(event: Dict[str, Any]) -> bool:
    for att in event.get("attendees", []) or []:
        if att.get("self"):
            return att.get("responseStatus") == "declined"
    return False


def occurrence_key(event: Dict[str, Any], start: dt.datetime) -> str:
    """Stable identity for one occurrence of an event across refreshes."""
    ident = event.get("id") or f"{event.get('summary', '')}"
    return f"{ident}@{start.astimezone(dt.timezone.utc).isoformat()}"


def resolve_source_keys(
    platform_key: str, installed_sources: Iterable[str],
) -> Tuple[str, ...]:
    """Installed capture source keys able to record *platform_key*."""
    installed = set(installed_sources)
    return tuple(k for k in PLATFORM_SOURCE_KEYS.get(platform_key, ()) if k in installed)


def build_candidate(
    event: Dict[str, Any], installed_sources: Iterable[str],
) -> Optional[MeetingCandidate]:
    """Return a candidate when *event* qualifies for prompting, else ``None``."""
    if event.get("status") == "cancelled" or _is_declined(event):
        return None
    if event.get("eventType", "default") in {"workingLocation", "fromGmail", "outOfOffice"}:
        return None
    start = parse_start(event)
    if start is None:
        return None
    link = find_meeting_link(event)
    if link is None:
        return None
    platform_name, platform_key = link
    sources = resolve_source_keys(platform_key, installed_sources)
    if not sources:
        return None
    return MeetingCandidate(
        key=occurrence_key(event, start),
        event=event,
        name=event.get("summary", "(No title)"),
        start=start,
        platform_name=platform_name,
        platform_key=platform_key,
        source_keys=sources,
    )


class PromptScheduler:
    """Tracks which meeting prompts are due, shown, snoozed, or dismissed.

    All decisions are derived from the wall-clock *now* passed in, so a timer
    that fires late (sleep/wake) still yields the right answer.
    """

    def __init__(
        self,
        lead_minutes: int = DEFAULT_LEAD_MINUTES,
        grace_minutes: int = GRACE_MINUTES,
        snooze_minutes: int = SNOOZE_MINUTES,
    ):
        self.lead = dt.timedelta(minutes=lead_minutes)
        self.grace = dt.timedelta(minutes=grace_minutes)
        self.snooze_delta = dt.timedelta(minutes=snooze_minutes)
        self._done: Set[str] = set()
        self._snoozed: Dict[str, dt.datetime] = {}

    def candidates(
        self, events: Iterable[Dict[str, Any]], installed_sources: Iterable[str],
    ) -> List[MeetingCandidate]:
        installed = list(installed_sources)
        found: Dict[str, MeetingCandidate] = {}
        for ev in events:
            cand = build_candidate(ev, installed)
            if cand is not None:
                found[cand.key] = cand
        return sorted(found.values(), key=lambda c: c.start)

    def due(
        self,
        events: Iterable[Dict[str, Any]],
        now: dt.datetime,
        installed_sources: Iterable[str],
    ) -> List[MeetingCandidate]:
        """Candidates whose prompt window is open and not yet handled."""
        result = []
        for cand in self.candidates(events, installed_sources):
            if cand.key in self._done:
                continue
            if not (cand.start - self.lead <= now <= cand.start + self.grace):
                continue
            wake = self._snoozed.get(cand.key)
            if wake is not None and now < wake:
                continue
            result.append(cand)
        return result

    def next_due_time(
        self,
        events: Iterable[Dict[str, Any]],
        now: dt.datetime,
        installed_sources: Iterable[str],
    ) -> Optional[dt.datetime]:
        """Earliest future moment at which a prompt may become due."""
        times = []
        for cand in self.candidates(events, installed_sources):
            if cand.key in self._done or now > cand.start + self.grace:
                continue
            open_at = max(cand.start - self.lead, self._snoozed.get(cand.key, now))
            if open_at > now:
                times.append(open_at)
        return min(times) if times else None

    def mark_handled(self, key: str) -> None:
        """Record that a prompt was answered with Start or Skip."""
        self._done.add(key)
        self._snoozed.pop(key, None)

    def snooze(self, cand: MeetingCandidate, now: dt.datetime) -> None:
        """Re-prompt after the snooze delay, unless that is past the grace window."""
        wake = now + self.snooze_delta
        if wake > cand.start + self.grace:
            self.mark_handled(cand.key)
        else:
            self._snoozed[cand.key] = wake

    def reset(self) -> None:
        self._done.clear()
        self._snoozed.clear()
