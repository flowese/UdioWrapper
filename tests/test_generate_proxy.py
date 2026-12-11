"""Offline tests for the generate-proxy payload and captcha handling.

No Udio account or network access is needed; every HTTP call is mocked.
Run: python3 -m unittest discover -s tests -v
"""
import io
import unittest
from contextlib import redirect_stdout
from unittest import mock

import requests

from udio_wrapper import UdioWrapper


def ok_response(payload=None):
    resp = mock.Mock()
    resp.raise_for_status.return_value = None
    resp.json.return_value = {"track_ids": ["t1"]} if payload is None else payload
    resp.text = ""
    return resp


def error_response(status=500, body='{"error":"captcha required"}'):
    resp = mock.Mock()
    resp.status_code = status
    resp.reason = "Internal Server Error"
    resp.text = body
    err = requests.exceptions.HTTPError(f"{status} Server Error")
    err.response = resp
    resp.raise_for_status.side_effect = err
    return resp


class FakeHTTP:
    """Stands in for requests.get/post and records what was sent."""

    def __init__(self, captcha_required, post_responses):
        self.captcha_required = captcha_required
        self.post_responses = list(post_responses)
        self.posts = []
        self.gets = []

    def get(self, url, headers=None, timeout=None):
        self.gets.append(url)
        resp = mock.Mock()
        resp.raise_for_status.return_value = None
        resp.json.return_value = {"required": self.captcha_required}
        return resp

    def post(self, url, headers=None, json=None, timeout=None):
        self.posts.append(dict(json))  # copy: the caller may mutate it
        return self.post_responses.pop(0)


class GenerationTests(unittest.TestCase):
    def run_wrapper(self, http, **kwargs):
        wrapper = UdioWrapper("auth", **kwargs)
        with mock.patch("udio_wrapper.requests.post", side_effect=http.post), \
                mock.patch("udio_wrapper.requests.get", side_effect=http.get):
            return wrapper, wrapper

    def test_payload_uses_gen_params_shape(self):
        http = FakeHTTP(captcha_required=False, post_responses=[ok_response()])
        wrapper = UdioWrapper("auth")
        with mock.patch("udio_wrapper.requests.post", side_effect=http.post), \
                mock.patch("udio_wrapper.requests.get", side_effect=http.get):
            wrapper.generate_song("a prompt", seed=7)
        sent = http.posts[0]
        self.assertNotIn("samplerOptions", sent)
        self.assertEqual(sent["gen_params"]["prompt"], "a prompt")
        self.assertEqual(sent["gen_params"]["seed"], 7)
        self.assertEqual(sent["gen_params"]["config"]["mode"], "regular")
        self.assertIn("model_type", sent["gen_params"])
        self.assertEqual(sent["num_songs"], 2)

    def test_cookie_header_is_valid_with_bare_token(self):
        self.assertEqual(
            UdioWrapper("abc").get_headers()["Cookie"], "sb-api-auth-token=abc"
        )

    def test_cookie_header_accepts_full_cookie_string(self):
        cookie = "sb-ssr-production-auth-token.0=a; sb-ssr-production-auth-token.1=b"
        self.assertEqual(UdioWrapper(cookie).get_headers()["Cookie"], cookie)

    def test_no_captcha_token_when_udio_does_not_ask(self):
        http = FakeHTTP(captcha_required=False, post_responses=[ok_response()])
        wrapper = UdioWrapper("auth", captcha_token="static")
        with mock.patch("udio_wrapper.requests.post", side_effect=http.post), \
                mock.patch("udio_wrapper.requests.get", side_effect=http.get):
            wrapper.generate_song("p")
        self.assertNotIn("captchaToken", http.posts[0])

    def test_solver_token_attached_when_required(self):
        http = FakeHTTP(captcha_required=True, post_responses=[ok_response()])
        wrapper = UdioWrapper("auth", captcha_solver=lambda: "fresh")
        with mock.patch("udio_wrapper.requests.post", side_effect=http.post), \
                mock.patch("udio_wrapper.requests.get", side_effect=http.get):
            wrapper.generate_song("p")
        self.assertEqual(http.posts[0]["captchaToken"], "fresh")

    def test_refreshes_token_and_retries_once_on_500(self):
        http = FakeHTTP(
            captcha_required=True,
            post_responses=[error_response(), ok_response({"track_ids": ["t2"]})],
        )
        wrapper = UdioWrapper("auth", captcha_token="stale", captcha_solver=lambda: "fresh")
        with mock.patch("udio_wrapper.requests.post", side_effect=http.post), \
                mock.patch("udio_wrapper.requests.get", side_effect=http.get):
            result = wrapper.generate_song("p")
        self.assertEqual(result, {"track_ids": ["t2"]})
        self.assertEqual(
            [p["captchaToken"] for p in http.posts], ["stale", "fresh"]
        )

    def test_500_without_solver_does_not_retry(self):
        http = FakeHTTP(captcha_required=False, post_responses=[error_response()])
        wrapper = UdioWrapper("auth")
        buf = io.StringIO()
        with mock.patch("udio_wrapper.requests.post", side_effect=http.post), \
                mock.patch("udio_wrapper.requests.get", side_effect=http.get), \
                redirect_stdout(buf):
            result = wrapper.generate_song("p")
        self.assertIsNone(result)
        self.assertEqual(len(http.posts), 1)
        out = buf.getvalue()
        self.assertIn("500", out)
        self.assertIn("captcha required", out)

    def test_extend_uses_continuation_config(self):
        http = FakeHTTP(captcha_required=False, post_responses=[ok_response()])
        wrapper = UdioWrapper("auth")
        with mock.patch("udio_wrapper.requests.post", side_effect=http.post), \
                mock.patch("udio_wrapper.requests.get", side_effect=http.get):
            wrapper.generate_extend_song("p", -1, None, "song-id")
        config = http.posts[0]["gen_params"]["config"]
        self.assertEqual(config["mode"], "continuation")
        self.assertEqual(config["source"], {"source_type": "song", "song_id": "song-id"})

    def test_continuation_without_source_raises(self):
        wrapper = UdioWrapper("auth")
        with self.assertRaises(ValueError):
            wrapper.generate_extend_song("p", -1, None, None)

    def test_130_model_falls_back_when_continuing(self):
        http = FakeHTTP(captcha_required=False, post_responses=[ok_response()])
        wrapper = UdioWrapper("auth", model_type="udio130-v1.5")
        with mock.patch("udio_wrapper.requests.post", side_effect=http.post), \
                mock.patch("udio_wrapper.requests.get", side_effect=http.get), \
                redirect_stdout(io.StringIO()):
            wrapper.generate_extend_song("p", -1, None, "song-id")
        self.assertEqual(http.posts[0]["gen_params"]["model_type"], "udio32-v1.5")


if __name__ == "__main__":
    unittest.main()
