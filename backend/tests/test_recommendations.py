import unittest
from datetime import timedelta
from unittest.mock import Mock

from backend.models import Event, Filters, SearchRequest, Verification, today
from backend.services.cache import now
from backend.services.eligibility import assess
from backend.services.ranking import matches, rank
from backend.services.verification import combine, evaluate, inspect_page
from tinyfish import FetchResult

URL = "https://test.devfolio.co/overview"


class Recommendations(unittest.TestCase):
    def setUp(self):
        self.e = Event(id="test", name="Unit test", source="Devfolio", event_url=URL,
                       source_urls=[URL], start_date=today()+timedelta(days=20), cached=True,
                       retrieved_at=now(), evidence={"name":"test","start_date":"test"},
                       verification_status="page evidence", min_team_size=2, max_team_size=3)
        self.profile = SearchRequest(year=2, team_size=2, interests=["Robotics"])
        self.cache = Mock()
        self.cache.get.return_value = None

    def test_year_team_and_campus(self):
        for rule in ["Third year students only", "IIT Madras students only", "Only for VIT Chennai students"]:
            with self.subTest(rule=rule):
                self.assertEqual(assess(self.e, self.profile, [rule])[0], "Not Eligible")
        self.assertEqual(assess(self.e, self.profile, ["Open to all learners. Beginners encouraged."])[0], "Eligible")
        self.assertEqual(assess(self.e, self.profile, ["Undergraduate students"])[0], "Likely Eligible")
        self.profile.team_size = 4
        result = rank(self.e, self.profile, self.cache)
        self.assertFalse(result.recommended)
        self.assertTrue(matches(result, Filters(view="excluded")))

    def test_missing_data(self):
        self.e.registration_status = "open"
        r = rank(self.e, self.profile, self.cache)
        self.assertEqual((r.eligibility_status, r.registration_status), ("Unclear", "unverified"))
        self.assertIsNone(r.registration.days_remaining)
        self.assertEqual(r.points["urgency"], 0)

    def test_closed_by_clock(self):
        signal = Verification(status="open", reason="test")
        self.e.registration_deadline = today()-timedelta(days=1)
        self.assertEqual(evaluate(self.e, signal).status, "closed")
        self.e.registration_deadline = today()
        self.assertEqual(evaluate(self.e, signal).status, "unverified")
        self.e.registration_deadline = None
        self.e.start_date = today()-timedelta(days=1)
        self.assertEqual(evaluate(self.e, signal).status, "closed")

    def test_scoring_filters_and_days(self):
        self.e.themes = ["Robotics"]
        self.e.eligibility = "Open to all learners"
        self.e.registration_deadline = today()+timedelta(days=2)
        self.e.mode = "online"
        self.e.prize_pool = "test"
        self.e.registration_fee = "Free"
        self.cache.get.side_effect = lambda kind, key: (now(), {"status":"open", "reason":"test"}) if kind=="verification" else None
        r = rank(self.e, self.profile, self.cache)
        self.assertEqual(r.registration.days_remaining, 2)
        self.assertEqual(r.score, 100)
        self.assertEqual(sum(r.points.values()), r.score)
        self.assertTrue(matches(r, Filters(fee="free", mode="online", registration="open")))
        self.assertFalse(matches(r, Filters(interests=["Design"])))
        self.profile.interests = ["Design"]
        self.assertEqual(rank(self.e, self.profile, self.cache).score, 60)

    def test_failed_or_cancelled(self):
        self.e.registration_url = URL + "/register"
        signals = {URL: ("open", "Register")}
        self.assertEqual(combine(self.e, signals).status, "unverified")
        for raw, expected in [("Event cancelled\nRegister", "cancelled"),
                              ("Registration closed\nApply now", "closed"),
                              ("Log in to register", "unverified"), ("Access denied", "unverified")]:
            signals[self.e.registration_url] = inspect_page(FetchResult(url=URL, text=raw, format="markdown"))
            self.assertEqual(combine(self.e, signals).status, expected)
