"""Offline tests for the generate-proxy payload and hCaptcha handling.

No Udio account or network access is needed; all HTTP calls are mocked.
Run: python -m unittest discover -s tests -v
"""

import copy
import io
import unittest
from contextlib import redirect_stdout
from unittest import mock

import requests

from udio_wrapper import HCaptchaSolver, UdioCaptchaError, UdioWrapper


def ok_response(payload=None):
    resp = mock.Mock()
    resp.status_code = 200
    resp.text = ""
    resp.raise_for_status.return_value = None
    resp.json.return_value = {"track_ids": ["t1"]} if payload is None else payload
    return resp


def error_response(status=500, body='{"error":"captcha required"}', reason="Internal Server Error"):
    resp = mock.Mock()
    resp.status_code = status
    resp.reason = reason
    resp.text = body
    err = requests.exceptions.HTTPError(f"{status} {reason}", response=resp)
    err.response = resp
    resp.raise_for_status.side_effect = err
    return resp


class MockHTTP:
    """Records requests.get / requests.post calls and returns queued responses."""

    def __init__(self, captcha_required=False, post_responses=None, captcha_body=None):
        self.captcha_required = captcha_required
        self.captcha_body = captcha_body
        self.post_responses = list(post_responses or [ok_response()])
        self.posts = []
        self.gets = []

    def get(self, url, headers=None, timeout=None):
        self.gets.append({"url": url, "headers": headers, "timeout": timeout})
        resp = mock.Mock()
        resp.status_code = 200
        resp.text = ""
        resp.raise_for_status.return_value = None
        if self.captcha_body is not None:
            resp.json.return_value = self.captcha_body
        else:
            resp.json.return_value = {"required": self.captcha_required}
        return resp

    def post(self, url, headers=None, json=None, timeout=None):
        self.posts.append({"url": url, "headers": headers, "json": copy.deepcopy(json),
                           "timeout": timeout})
        if not self.post_responses:
            return ok_response()
        if len(self.post_responses) == 1:
            return self.post_responses[0]
        return self.post_responses.pop(0)

    def patch(self):
        return (
            mock.patch("udio_wrapper.requests.get", side_effect=self.get),
            mock.patch("udio_wrapper.requests.post", side_effect=self.post),
        )

    def __enter__(self):
        self._patches = self.patch()
        for p in self._patches:
            p.start()
        return self

    def __exit__(self, *args):
        for p in self._patches:
            p.stop()


class PayloadTests(unittest.TestCase):
    def test_regular_generation_uses_gen_params(self):
        with MockHTTP() as http:
            result = UdioWrapper("raw-token").generate_song("lofi jazz", seed=42)
        self.assertEqual(result, {"track_ids": ["t1"]})
        sent = http.posts[0]
        self.assertEqual(sent["url"], "https://www.udio.com/api/generate-proxy")
        self.assertNotIn("samplerOptions", sent["json"])
        self.assertEqual(sent["json"]["num_songs"], 2)
        params = sent["json"]["gen_params"]
        self.assertEqual((params["prompt"], params["seed"]), ("lofi jazz", 42))
        self.assertEqual(params["config"], {"mode": "regular"})
        self.assertEqual(params["lyrics_type"], "generate")
        self.assertEqual(params["model_type"], "udio32-v1.5")
        for key in ("prompt_strength", "clarity_strength", "lyrics_strength",
                    "generation_quality", "bypass_prompt_optimization"):
            self.assertIn(key, params)
        self.assertNotIn("captchaToken", sent["json"])
        self.assertEqual(http.gets[0]["url"], "https://www.udio.com/api/generate-proxy/captcha")
        self.assertEqual(sent["timeout"], 30)

    def test_lyrics_types(self):
        with MockHTTP() as http:
            wrapper = UdioWrapper("raw-token")
            wrapper.generate_song("jazz", custom_lyrics="")
            self.assertEqual(http.posts[-1]["json"]["gen_params"]["lyrics_type"], "instrumental")
            wrapper.generate_song("jazz", custom_lyrics="la la la")
            params = http.posts[-1]["json"]["gen_params"]
            self.assertEqual(params["lyrics_type"], "user")
            self.assertEqual(params["lyrics"], "la la la")

    def test_extend_and_outro_use_continuation_config(self):
        with MockHTTP() as http:
            wrapper = UdioWrapper("raw-token")
            wrapper.generate_extend_song("more", -1, "/songs/t1.mp3", "t1")
            wrapper.generate_outro("fade", -1, "/songs/t1.mp3", "t1")
        extend = http.posts[0]["json"]["gen_params"]
        outro = http.posts[1]["json"]["gen_params"]
        self.assertEqual(extend["config"]["mode"], "continuation")
        self.assertEqual(extend["config"]["source"], {"source_type": "song", "song_id": "t1",
                                                      "song_path": "/songs/t1.mp3"})
        self.assertEqual(extend["config"]["context_length"], 130)
        self.assertEqual(extend["song_section_start"], 0.4)
        self.assertEqual(outro["song_section_start"], 0.9)

    def test_continuation_requires_source(self):
        with self.assertRaises(ValueError):
            UdioWrapper("raw-token").generate_extend_song("more", -1, None, None)

    def test_130_model_falls_back_on_continuation(self):
        buf = io.StringIO()
        with MockHTTP() as http, redirect_stdout(buf):
            UdioWrapper("raw-token", model_type="udio130-v1.5").generate_extend_song(
                "more", -1, None, "t1"
            )
        self.assertEqual(http.posts[0]["json"]["gen_params"]["model_type"], "udio32-v1.5")

    def test_cookie_header_normalization(self):
        self.assertEqual(UdioWrapper("raw-jwt").get_headers()["Cookie"],
                         "sb-api-auth-token=raw-jwt")
        self.assertEqual(
            UdioWrapper("; sb-api-auth-token.0=a; sb-api-auth-token.1=b; ").get_headers()["Cookie"],
            "sb-api-auth-token.0=a; sb-api-auth-token.1=b",
        )


class CaptchaTests(unittest.TestCase):
    def test_static_token_sent_only_when_required(self):
        with MockHTTP(captcha_required=False) as http:
            UdioWrapper("raw-token", captcha_token="P1_static").generate_song("p")
        self.assertNotIn("captchaToken", http.posts[0]["json"])

        with MockHTTP(captcha_required=True) as http:
            UdioWrapper("raw-token", captcha_token="P1_static").generate_song("p")
        self.assertEqual(http.posts[0]["json"]["captchaToken"], "P1_static")

    def test_solver_callback_supplies_token(self):
        with MockHTTP(captcha_required=True) as http:
            UdioWrapper("raw-token", captcha_solver=lambda: "P1_solved").generate_song("p")
        self.assertEqual(http.posts[0]["json"]["captchaToken"], "P1_solved")

    def test_refresh_and_retry_on_500(self):
        solver = lambda: "P1_fresh"
        http = MockHTTP(captcha_required=True, post_responses=[
            error_response(), ok_response({"track_ids": ["t2"]}),
        ])
        with http:
            result = UdioWrapper("raw-token", captcha_token="P1_stale",
                                 captcha_solver=solver).generate_song("p")
        self.assertEqual(result, {"track_ids": ["t2"]})
        self.assertEqual([p["json"]["captchaToken"] for p in http.posts],
                         ["P1_stale", "P1_fresh"])

    def test_500_without_solver_reports_diagnostics_without_retry(self):
        http = MockHTTP(captcha_required=False, post_responses=[error_response()])
        buf = io.StringIO()
        with http, redirect_stdout(buf):
            result = UdioWrapper("raw-token").generate_song("p")
        self.assertIsNone(result)
        self.assertEqual(len(http.posts), 1)
        out = buf.getvalue()
        self.assertIn("500", out)
        self.assertIn("captcha required", out)
        self.assertIn("captcha_token", out)

    def test_required_captcha_without_token_does_not_post(self):
        http = MockHTTP(captcha_required=True)
        buf = io.StringIO()
        with http, redirect_stdout(buf):
            result = UdioWrapper("raw-token").generate_song("p")
        self.assertIsNone(result)
        self.assertEqual(len(http.posts), 0)
        self.assertIn("requires an hCaptcha token", buf.getvalue())

    def test_verify_captcha_false_skips_preflight(self):
        with MockHTTP(captcha_required=True, post_responses=[ok_response()]) as http:
            UdioWrapper("raw-token", verify_captcha=False, captcha_token="P1_manual").generate_song("p")
        self.assertEqual(len(http.gets), 0)
        self.assertEqual(http.posts[0]["json"]["captchaToken"], "P1_manual")

    def test_requires_captcha_parses_site_key_and_fails_open(self):
        site_key = "2945592b-1928-43a9-8473-7e71d5342e1d"
        with MockHTTP(captcha_body={"required": True, "siteKey": site_key}) as http:
            wrapper = UdioWrapper("raw-token")
            self.assertTrue(wrapper.requires_captcha())
            self.assertEqual(wrapper.hcaptcha_site_key, site_key)
        with mock.patch("udio_wrapper.requests.get",
                        side_effect=requests.exceptions.ConnectionError("offline")):
            self.assertFalse(UdioWrapper("raw-token").requires_captcha())

    def test_task_api_solver(self):
        session = mock.Mock()
        session.post.side_effect = [
            ok_response({"errorId": 0, "taskId": 9}),
            ok_response({"errorId": 0, "status": "ready",
                         "solution": {"gRecaptchaResponse": "P1_task"}}),
        ]
        solver = HCaptchaSolver("api-key", "https://solver.example",
                                site_key="site-key", poll_interval=0, session=session)
        self.assertEqual(solver.solve(), "P1_task")
        self.assertEqual(session.post.call_args_list[0].kwargs["json"]["task"]["websiteKey"],
                         "site-key")

    def test_task_api_solver_missing_site_key(self):
        solver = HCaptchaSolver("api-key", "https://solver.example")
        with self.assertRaises(UdioCaptchaError):
            solver.solve()

    def test_callback_receiving_site_key_and_page_url(self):
        seen = []

        def solver(site_key, page_url):
            seen.append((site_key, page_url))
            return "P1_signed"

        with MockHTTP(captcha_required=True) as http:
            UdioWrapper("raw-token", captcha_solver=solver,
                        hcaptcha_site_key="custom-site-key").generate_song("p")
        self.assertEqual(http.posts[0]["json"]["captchaToken"], "P1_signed")
        self.assertEqual(seen, [("custom-site-key", "https://www.udio.com/create")])

    def test_no_retry_on_unrelated_http_error(self):
        calls = []
        solver = lambda: (calls.append(1) or "P1_fresh")
        http = MockHTTP(captcha_required=True, post_responses=[
            error_response(status=401, body='{"error":"unauthorized"}', reason="Unauthorized"),
            ok_response(),
        ])
        with http:
            result = UdioWrapper("raw-token", captcha_token="P1_stale",
                                 captcha_solver=solver).generate_song("p")
        self.assertIsNone(result)
        self.assertEqual(len(http.posts), 1)
        self.assertEqual(calls, [])

    def test_env_var_fallbacks(self):
        env = {
            "UDIO_AUTH_TOKEN": "env-auth",
            "UDIO_CAPTCHA_API_KEY": "env-key",
            "UDIO_CAPTCHA_ENDPOINT": "https://solver.example",
            "UDIO_HCAPTCHA_SITEKEY": "env-site-key",
        }
        with mock.patch.dict("os.environ", env, clear=False):
            wrapper = UdioWrapper()
        self.assertEqual(wrapper.get_headers()["Cookie"], "sb-api-auth-token=env-auth")
        self.assertEqual(wrapper.hcaptcha_site_key, "env-site-key")
        self.assertIsInstance(wrapper.captcha_solver, HCaptchaSolver)
        self.assertEqual(wrapper.captcha_solver.endpoint, "https://solver.example")


if __name__ == "__main__":
    unittest.main()
