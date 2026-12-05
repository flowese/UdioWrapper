"""Offline tests for the hCaptcha handling added for issue #7.

All HTTP is mocked; no Udio account or network access is needed.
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
    resp.json.return_value = payload if payload is not None else {"track_ids": ["t1"]}
    resp.text = ""
    return resp


def error_response(status=500, body='{"error": "captcha required"}'):
    resp = mock.Mock()
    resp.status_code = status
    resp.text = body
    err = requests.exceptions.HTTPError(f"{status} Server Error")
    err.response = resp
    resp.raise_for_status.side_effect = err
    return resp


class CaptchaFlowTests(unittest.TestCase):
    def test_no_token_configured_sends_no_captcha_field(self):
        wrapper = UdioWrapper("auth")
        with mock.patch("udio_wrapper.requests.post", return_value=ok_response()) as post:
            result = wrapper.generate_song("a prompt", seed=1)
        self.assertEqual(result, {"track_ids": ["t1"]})
        sent = post.call_args.kwargs["json"]
        self.assertNotIn("captchaToken", sent)

    def test_static_token_is_attached(self):
        wrapper = UdioWrapper("auth", captcha_token="tok123")
        with mock.patch("udio_wrapper.requests.post", return_value=ok_response()) as post:
            wrapper.generate_song("a prompt", seed=1)
        sent = post.call_args.kwargs["json"]
        self.assertEqual(sent["captchaToken"], "tok123")

    def test_provider_token_is_attached(self):
        wrapper = UdioWrapper("auth", captcha_token_provider=lambda: "fresh-tok")
        with mock.patch("udio_wrapper.requests.post", return_value=ok_response()) as post:
            wrapper.generate_song("a prompt", seed=1)
        sent = post.call_args.kwargs["json"]
        self.assertEqual(sent["captchaToken"], "fresh-tok")

    def test_retry_once_with_fresh_provider_token_after_500(self):
        provider = mock.Mock(return_value="fresh-tok")
        wrapper = UdioWrapper("auth", captcha_token="stale-tok",
                              captcha_token_provider=provider)
        sent_payloads = []
        responses = [error_response(), ok_response()]

        def recording_post(url, headers=None, json=None):
            sent_payloads.append(dict(json))
            return responses.pop(0)

        with mock.patch("udio_wrapper.requests.post", side_effect=recording_post):
            result = wrapper.generate_song("a prompt", seed=1)
        self.assertEqual(result, {"track_ids": ["t1"]})
        self.assertEqual(len(sent_payloads), 2)
        self.assertEqual(sent_payloads[0]["captchaToken"], "stale-tok")
        self.assertEqual(sent_payloads[1]["captchaToken"], "fresh-tok")
        provider.assert_called_once()

    def test_error_body_is_surfaced(self):
        wrapper = UdioWrapper("auth")
        buf = io.StringIO()
        with mock.patch("udio_wrapper.requests.post", return_value=error_response()), \
                redirect_stdout(buf):
            result = wrapper.generate_song("a prompt", seed=1)
        self.assertIsNone(result)
        self.assertIn("captcha required", buf.getvalue())

    def test_extend_and_outro_also_attach_token(self):
        wrapper = UdioWrapper("auth", captcha_token="tok123")
        with mock.patch("udio_wrapper.requests.post", return_value=ok_response()) as post:
            wrapper.generate_extend_song("p", 1, "/path", "song-id")
            self.assertEqual(post.call_args.kwargs["json"]["captchaToken"], "tok123")
            wrapper.generate_outro("p", 1, "/path", "song-id")
            self.assertEqual(post.call_args.kwargs["json"]["captchaToken"], "tok123")


if __name__ == "__main__":
    unittest.main()
