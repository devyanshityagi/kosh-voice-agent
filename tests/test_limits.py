"""Offline tests for the public-demo limits that protect the API credit."""

import os
import unittest
from unittest import mock

from fastapi.testclient import TestClient
from starlette.datastructures import Headers

from app import main
from app.client_ip import client_ip
from app.config import Settings, settings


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


class ClientIpTests(unittest.TestCase):
    """The limits key on an address the hosting proxy wrote, never on one the caller typed."""

    def ip(self, headers=None, peer="10.1.2.3", **kwargs):
        return client_ip(Headers(headers or {}), peer, **kwargs)

    def test_without_a_proxy_the_peer_is_used(self):
        self.assertEqual(self.ip(trusted_header="", proxy_hops=1), "10.1.2.3")
        self.assertEqual(client_ip(Headers({}), None, trusted_header="", proxy_hops=1), "unknown")

    def test_typed_x_forwarded_for_entries_are_ignored(self):
        # The caller typed 203.0.113.7; the proxy appended the address it saw.
        h = {"X-Forwarded-For": "203.0.113.7, 198.51.100.20"}
        self.assertEqual(self.ip(h, trusted_header="", proxy_hops=1), "198.51.100.20")

    def test_more_trusted_proxies_look_further_left(self):
        h = {"X-Forwarded-For": "203.0.113.7, 198.51.100.20, 10.0.0.5"}
        self.assertEqual(self.ip(h, trusted_header="", proxy_hops=2), "198.51.100.20")
        self.assertEqual(self.ip({"X-Forwarded-For": "198.51.100.20"}, trusted_header="", proxy_hops=3), "198.51.100.20")
        self.assertEqual(self.ip({"X-Forwarded-For": "198.51.100.20"}, trusted_header="", proxy_hops=0), "10.1.2.3")

    def test_the_edge_header_wins_over_x_forwarded_for(self):
        h = {"CF-Connecting-IP": "198.51.100.20", "X-Forwarded-For": "203.0.113.7"}
        self.assertEqual(self.ip(h, trusted_header="cf-connecting-ip", proxy_hops=1), "198.51.100.20")

    def test_a_missing_or_bad_edge_header_falls_back(self):
        h = {"X-Forwarded-For": "203.0.113.7, 198.51.100.20"}
        self.assertEqual(self.ip(h, trusted_header="cf-connecting-ip", proxy_hops=1), "198.51.100.20")
        h["CF-Connecting-IP"] = "not-an-ip"
        self.assertEqual(self.ip(h, trusted_header="cf-connecting-ip", proxy_hops=1), "198.51.100.20")

    def test_values_that_are_not_addresses_never_become_keys(self):
        for junk in ("x" * 500, "a, b, c", "unknown", ""):
            self.assertEqual(self.ip({"X-Forwarded-For": junk}, trusted_header="", proxy_hops=1), "10.1.2.3", junk[:10])

    def test_ports_and_ipv6_are_normalised(self):
        self.assertEqual(self.ip({"X-Forwarded-For": "198.51.100.20:443"}, trusted_header="", proxy_hops=1), "198.51.100.20")
        self.assertEqual(self.ip({"X-Forwarded-For": "[2001:DB8::1]:443"}, trusted_header="", proxy_hops=1), "2001:db8::1")
        self.assertEqual(self.ip({"CF-Connecting-IP": "2001:DB8:0::1"}, trusted_header="cf-connecting-ip"), "2001:db8::1")

    def test_render_trusts_its_edge_header_by_default(self):
        with mock.patch.dict(os.environ, {"RENDER": "true"}):
            os.environ.pop("CLIENT_IP_HEADER", None)
            os.environ.pop("TRUSTED_PROXY_HOPS", None)
            self.assertEqual(Settings().client_ip_header, "cf-connecting-ip")
            self.assertEqual(Settings().trusted_proxy_hops, 3)
        with mock.patch.dict(os.environ):
            for name in ("RENDER", "CLIENT_IP_HEADER", "TRUSTED_PROXY_HOPS"):
                os.environ.pop(name, None)
            self.assertEqual(Settings().client_ip_header, "")
            self.assertEqual(Settings().trusted_proxy_hops, 1)

    def test_render_header_chain_as_seen_on_the_live_app(self):
        # X-Forwarded-For as it reached the app on Render: whatever the caller (or a corporate
        # proxy) sent, then the caller as Cloudflare saw it, a Cloudflare edge, a Render proxy.
        h = {"X-Forwarded-For": "203.0.113.7, 198.51.100.20, 104.23.1.1, 10.0.0.5"}
        self.assertEqual(self.ip(h, trusted_header="", proxy_hops=3), "198.51.100.20")
        h["CF-Connecting-IP"] = "198.51.100.20"
        self.assertEqual(self.ip(h, trusted_header="cf-connecting-ip", proxy_hops=3), "198.51.100.20")


class VoiceEndpointTests(unittest.TestCase):
    def test_calls_are_counted_by_the_trusted_address(self):
        seen = []

        class FakeSession:  # stands in for a real call: no Sarvam requests
            def __init__(self, ws, http, ip):
                seen.append(ip)

            async def run(self):
                return None

        with mock.patch.object(main, "VoiceSession", FakeSession), \
                mock.patch.object(main, "limiter", main.SessionLimiter()), \
                mock.patch.multiple(settings, sarvam_api_key="placeholder", client_ip_header="", trusted_proxy_hops=1), \
                TestClient(main.app) as client:
            with client.websocket_connect("/ws", headers={"X-Forwarded-For": "203.0.113.7, 198.51.100.20"}):
                pass
        self.assertEqual(seen, ["198.51.100.20"])


if __name__ == "__main__":
    unittest.main()
