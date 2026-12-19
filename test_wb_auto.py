"""仅使用模拟响应，避免运行真实签到和群通知。"""
import io
import json
import os
import unittest
from contextlib import ExitStack, redirect_stdout
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import wb_auto as wb


def response(**data):
    stream = io.BytesIO(json.dumps({"code": 0, "data": data}).encode())
    stream.status = 200
    return stream


class DailyTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.open = stack.enter_context(patch("urllib.request.urlopen"))
        self.sleep = stack.enter_context(patch("time.sleep"))
        stack.enter_context(patch.dict(os.environ, {}, clear=True))
        stack.enter_context(patch("ssl.create_default_context"))
        self.out = stack.enter_context(redirect_stdout(io.StringIO()))

    def test_trim_across_checkin_and_travel(self):
        os.environ["WB_ACCESS_TOKEN"] = " \tfake.token-Q==\r\n"
        self.open.side_effect = [
            response(active=True, today_checked_in=False), response(credit=10),
            response(streak_days=2), response(state="arrived", record_id=1),
            response(reward_credit=3), response(locations=[{"id": 2}]),
            response(duration_hours=1),
        ]
        self.assertEqual(wb.main(), 0)
        requests = [call.args[0] for call in self.open.call_args_list]
        self.assertEqual([r.full_url.split("/")[-1] for r in requests], [
            "checkin-activity-status", "daily-checkin", "checkin-activity-status",
            "status", "claim", "config", "depart",
        ])
        for req in requests:
            self.assertEqual(req.get_header("Authorization"), "Bearer fake.token-Q==")
        self.assertIn("DEPARTED", self.out.getvalue())
        self.assertNotIn("fake.token", self.out.getvalue())

    def test_invalid_token_stops_before_request(self):
        self.assertEqual(wb.main(), 2)
        for value in ("  \r\n", "fake\nsecret", "Bearer fake", "fake\tvalue", "-", "fake中文"):
            with self.subTest(value=value):
                os.environ["WB_ACCESS_TOKEN"] = value
                self.assertEqual(wb.main(), 2)
        self.open.assert_not_called()
        self.assertNotIn("fake", self.out.getvalue())

    def test_header_error_is_private_and_not_retried(self):
        os.environ["WB_ACCESS_TOKEN"] = "fake"
        self.open.side_effect = ValueError("Invalid header value: Bearer secret")
        self.assertEqual(wb.main(), 1)
        self.assertEqual(self.open.call_count, 2)
        self.sleep.assert_not_called()
        self.assertIn("CONFIG", self.out.getvalue())
        self.assertNotIn("网络不可达", self.out.getvalue())
        self.assertNotIn("secret", self.out.getvalue())

    def test_invalid_endpoint(self):
        self.assertEqual(wb.get("invalid", {})[0], wb.CODE_BAD_REQUEST)
        self.open.assert_not_called()

    def test_timeout_still_retries(self):
        self.open.side_effect = URLError(TimeoutError("timed out"))
        ok, checkin = wb.run_checkin({}, wb.DEFAULT_ENDPOINT)
        self.assertFalse(ok)
        self.assertEqual(checkin["result"], "NETWORK")
        self.assertEqual(self.open.call_count, wb.MAX_RETRY)
        self.assertEqual(self.sleep.call_count, wb.MAX_RETRY - 1)

    def test_buddy_auth_failure_does_not_fail_checkin(self):
        os.environ["WB_ACCESS_TOKEN"] = "fake"
        self.open.side_effect = [
            response(today_checked_in=True),
            HTTPError(wb.DEFAULT_ENDPOINT, 401, "Unauthorized", {}, io.BytesIO(b"{}")),
        ]
        self.assertEqual(wb.main(), 0)
        self.sleep.assert_not_called()
        self.assertIn("AUTH", self.out.getvalue())
        self.assertNotIn("NETWORK", self.out.getvalue())
