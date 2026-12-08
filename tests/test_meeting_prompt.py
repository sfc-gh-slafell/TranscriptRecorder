import datetime as dt
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gui.meeting_prompt import (  # noqa: E402
    PromptScheduler,
    build_candidate,
    find_meeting_link,
    occurrence_key,
    parse_start,
)

UTC = dt.timezone.utc
START = dt.datetime(2026, 12, 8, 18, 0, tzinfo=UTC)
ALL_SOURCES = ["zoom", "zoom_cc", "msteams", "webex", "meet", "slack"]


def make_event(**overrides):
    event = {
        "id": "evt1",
        "summary": "Weekly sync",
        "start": {"dateTime": START.isoformat()},
        "description": "Join https://acme.zoom.us/j/123456789",
    }
    event.update(overrides)
    return event


class LinkDetectionTests(unittest.TestCase):
    def test_zoom_url(self):
        self.assertEqual(find_meeting_link(make_event()), ("Zoom", "zoom"))

    def test_meet_via_hangout_link(self):
        ev = make_event(description="", hangoutLink="https://meet.google.com/abc-defg-hij")
        self.assertEqual(find_meeting_link(ev), ("Google Meet", "meet"))

    def test_meet_via_conference_data(self):
        ev = make_event(
            description="",
            conferenceData={"entryPoints": [{"uri": "https://meet.google.com/abc-defg-hij"}]},
        )
        self.assertEqual(find_meeting_link(ev), ("Google Meet", "meet"))

    def test_teams_in_location(self):
        ev = make_event(
            description="",
            location="https://teams.microsoft.com/l/meetup-join/19%3ameeting_abc",
        )
        self.assertEqual(find_meeting_link(ev), ("Microsoft Teams", "msteams"))

    def test_webex_and_slack(self):
        self.assertEqual(
            find_meeting_link(make_event(description="https://acme.webex.com/meet/bob"))[1],
            "webex",
        )
        self.assertEqual(
            find_meeting_link(make_event(description="https://acme.slack.com/huddle/T1/C1"))[1],
            "slack",
        )

    def test_platform_text_without_url_is_not_a_link(self):
        self.assertIsNone(find_meeting_link(make_event(description="Join Zoom Meeting soon")))

    def test_no_link(self):
        self.assertIsNone(find_meeting_link(make_event(description="Lunch at the cafe")))


class EligibilityTests(unittest.TestCase):
    def test_eligible(self):
        cand = build_candidate(make_event(), ALL_SOURCES)
        self.assertIsNotNone(cand)
        self.assertEqual(cand.source_keys, ("zoom", "zoom_cc"))
        self.assertEqual(cand.start, START)

    def test_all_day_excluded(self):
        self.assertIsNone(build_candidate(make_event(start={"date": "2026-12-08"}), ALL_SOURCES))

    def test_declined_excluded(self):
        ev = make_event(attendees=[{"self": True, "responseStatus": "declined"}])
        self.assertIsNone(build_candidate(ev, ALL_SOURCES))

    def test_cancelled_excluded(self):
        self.assertIsNone(build_candidate(make_event(status="cancelled"), ALL_SOURCES))

    def test_non_meeting_event_type_excluded(self):
        self.assertIsNone(build_candidate(make_event(eventType="outOfOffice"), ALL_SOURCES))

    def test_missing_source_excluded(self):
        self.assertIsNone(build_candidate(make_event(), ["msteams"]))

    def test_invalid_start_excluded(self):
        self.assertIsNone(build_candidate(make_event(start={"dateTime": "garbage"}), ALL_SOURCES))

    def test_z_suffix_and_offset_parse(self):
        self.assertEqual(parse_start({"start": {"dateTime": "2026-12-08T18:00:00Z"}}), START)
        offset = parse_start({"start": {"dateTime": "2026-12-08T13:00:00-05:00"}})
        self.assertEqual(offset, START)

    def test_dst_offsets_give_distinct_utc_instants(self):
        winter = parse_start({"start": {"dateTime": "2026-03-07T09:00:00-05:00"}})
        summer = parse_start({"start": {"dateTime": "2026-03-09T09:00:00-04:00"}})
        self.assertEqual(winter.astimezone(UTC).hour, 14)
        self.assertEqual(summer.astimezone(UTC).hour, 13)

    def test_occurrence_key_distinguishes_recurrences(self):
        a = occurrence_key({"id": "series"}, START)
        b = occurrence_key({"id": "series"}, START + dt.timedelta(days=7))
        self.assertNotEqual(a, b)


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.sched = PromptScheduler()
        self.events = [make_event()]

    def due(self, now):
        return self.sched.due(self.events, now, ALL_SOURCES)

    def test_not_due_before_lead(self):
        self.assertEqual(self.due(START - dt.timedelta(minutes=3)), [])

    def test_due_at_lead_boundary(self):
        self.assertEqual(len(self.due(START - dt.timedelta(minutes=2))), 1)

    def test_due_after_start_within_grace(self):
        self.assertEqual(len(self.due(START + dt.timedelta(minutes=5))), 1)

    def test_not_due_after_grace(self):
        self.assertEqual(self.due(START + dt.timedelta(minutes=5, seconds=1)), [])

    def test_late_arrival_still_prompts(self):
        self.assertEqual(len(self.due(START + dt.timedelta(minutes=3))), 1)

    def test_handled_prompt_not_repeated_after_refresh(self):
        now = START - dt.timedelta(minutes=1)
        cand = self.due(now)[0]
        self.sched.mark_handled(cand.key)
        self.events = [make_event()]
        self.assertEqual(self.due(now), [])

    def test_snooze_suppresses_then_reprompts(self):
        now = START - dt.timedelta(minutes=2)
        cand = self.due(now)[0]
        self.sched.snooze(cand, now)
        self.assertEqual(self.due(now + dt.timedelta(minutes=1)), [])
        self.assertEqual(len(self.due(now + dt.timedelta(minutes=5))), 1)

    def test_snooze_past_grace_dismisses(self):
        now = START + dt.timedelta(minutes=3)
        cand = self.due(now)[0]
        self.sched.snooze(cand, now)
        self.assertEqual(self.due(now + dt.timedelta(minutes=5)), [])

    def test_overlapping_events_ordered_by_start(self):
        second = make_event(
            id="evt2",
            summary="Second",
            start={"dateTime": (START + dt.timedelta(minutes=1)).isoformat()},
        )
        self.events = [second, make_event()]
        found = self.due(START - dt.timedelta(minutes=1))
        self.assertEqual([c.name for c in found], ["Weekly sync", "Second"])

    def test_next_due_time(self):
        now = START - dt.timedelta(hours=1)
        self.assertEqual(
            self.sched.next_due_time(self.events, now, ALL_SOURCES),
            START - dt.timedelta(minutes=2),
        )

    def test_next_due_time_none_when_past(self):
        now = START + dt.timedelta(hours=1)
        self.assertIsNone(self.sched.next_due_time(self.events, now, ALL_SOURCES))

    def test_next_due_time_uses_snooze_wake(self):
        now = START - dt.timedelta(minutes=2)
        cand = self.due(now)[0]
        self.sched.snooze(cand, now)
        self.assertEqual(
            self.sched.next_due_time(self.events, now, ALL_SOURCES),
            now + dt.timedelta(minutes=5),
        )

    def test_reset_clears_state(self):
        now = START - dt.timedelta(minutes=1)
        self.sched.mark_handled(self.due(now)[0].key)
        self.sched.reset()
        self.assertEqual(len(self.due(now)), 1)


if __name__ == "__main__":
    unittest.main()
