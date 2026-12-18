"""Offline tests for the public-demo limits that protect the API credit."""

import unittest
from unittest import mock

from app import main
from app.config import settings


class SessionLimiterTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.multiple(
            settings,
            max_concurrent_sessions=2,
            max_sessions_per_ip_per_hour=3,
            max_sessions_per_day=10,
            max_call_minutes_per_day=5,
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.limiter = main.SessionLimiter()

    def test_concurrent_calls_are_capped(self):
        self.assertIsNone(self.limiter.try_acquire("10.0.0.1"))
        self.assertIsNone(self.limiter.try_acquire("10.0.0.2"))
        self.assertIn("busy", self.limiter.try_acquire("10.0.0.3"))
        self.limiter.release(30)
        self.assertIsNone(self.limiter.try_acquire("10.0.0.3"))

    def test_hourly_limit_is_per_caller(self):
        for _ in range(3):
            self.assertIsNone(self.limiter.try_acquire("10.0.0.1"))
            self.limiter.release(10)
        self.assertIn("hourly", self.limiter.try_acquire("10.0.0.1"))
        self.assertIsNone(self.limiter.try_acquire("10.0.0.2"))

    def test_daily_call_count_is_capped(self):
        settings.max_sessions_per_ip_per_hour = 100
        for _ in range(10):
            self.assertIsNone(self.limiter.try_acquire("10.0.0.1"))
            self.limiter.release(1)
        self.assertIn("today", self.limiter.try_acquire("10.0.0.2"))

    def test_daily_talk_time_budget(self):
        self.assertIsNone(self.limiter.try_acquire("10.0.0.1"))
        self.limiter.release(4 * 60)
        self.assertIsNone(self.limiter.try_acquire("10.0.0.2"))  # 4 of 5 minutes used
        self.limiter.release(61)
        self.assertIn("today", self.limiter.try_acquire("10.0.0.3"))

    def test_budget_resets_on_a_new_day(self):
        self.assertIsNone(self.limiter.try_acquire("10.0.0.1"))
        self.limiter.release(10 * 60)
        self.assertIn("today", self.limiter.try_acquire("10.0.0.2"))
        self.limiter.day = "2000-01-01"  # pretend the date has changed
        self.assertIsNone(self.limiter.try_acquire("10.0.0.2"))
        self.assertEqual(self.limiter.today, 1)


if __name__ == "__main__":
    unittest.main()
