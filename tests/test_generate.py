"""Offline tests for the /api/generate-proxy request (issue #7).

Every HTTP call is mocked, so no Udio account or network is needed.
Run with: python -m unittest discover -s tests -v
"""
import io
import unittest
from contextlib import redirect_stdout
from unittest import mock

import requests

from udio_wrapper import CaptchaRequiredError, UdioWrapper


def response(payload=None, status=200, text=""):
    resp = mock.Mock()
    resp.status_code = status
    resp.text = text
    resp.json.return_value = payload if payload is not None else {}
    if status >= 400:
        err = requests.exceptions.HTTPError(f"{status} Server Error", response=resp)
        resp.raise_for_status.side_effect = err
    else:
        resp.raise_for_status.return_value = None
    return resp


class FakeUdio:
    """Replaces requests.get/post and records what the wrapper sends."""

    def __init__(self, captcha_required=False, post_response=None):
        self.captcha_required = captcha_required
        self.post_response = post_response or response({"generation_id": "g1", "track_ids": ["t1", "t2"]})
        self.posts = []

    def get(self, url, headers=None, timeout=None):
        assert url.endswith("/generate-proxy/captcha"), url
        return response({"required": self.captcha_required})

    def post(self, url, headers=None, json=None, timeout=None):
        assert url.endswith("/generate-proxy"), url
        self.posts.append({"json": json, "headers": headers, "timeout": timeout})
        return self.post_response

    def patch(self):
        return mock.patch.multiple(
            "udio_wrapper.requests",
            get=mock.Mock(side_effect=self.get),
            post=mock.Mock(side_effect=self.post),
        )


class GenerateProxyTests(unittest.TestCase):
    def test_new_song_uses_gen_params_payload(self):
        udio = FakeUdio()
        with udio.patch():
            result = UdioWrapper("tok").generate_song("jazz", 7, "my lyrics")

        self.assertEqual(result["track_ids"], ["t1", "t2"])
        body = udio.posts[0]["json"]
        self.assertNotIn("samplerOptions", body)
        self.assertNotIn("captchaToken", body)
        self.assertEqual(body["gen_params"], {
            "prompt": "jazz",
            "seed": 7,
            "model_type": "udio32-v1.5",
            "lyrics": "my lyrics",
            "lyrics_type": "user",
            "config": {"mode": "regular"},
        })

    def test_no_lyrics_lets_udio_generate_them(self):
        udio = FakeUdio()
        with udio.patch():
            UdioWrapper("tok").generate_song("jazz", -1)
        gen_params = udio.posts[0]["json"]["gen_params"]
        self.assertEqual(gen_params["lyrics_type"], "generate")
        self.assertEqual(gen_params["lyrics"], "")

    def test_extend_sends_continuation_source(self):
        udio = FakeUdio()
        with udio.patch():
            UdioWrapper("tok").generate_extend_song("more", -1, "https://x/song.mp3", "song-1")
        gen_params = udio.posts[0]["json"]["gen_params"]
        self.assertEqual(gen_params["config"], {
            "mode": "continuation",
            "source": {"source_type": "song", "song_id": "song-1"},
        })
        self.assertNotIn("song_section_start", gen_params)

    def test_outro_starts_at_end_of_source(self):
        udio = FakeUdio()
        with udio.patch():
            UdioWrapper("tok").generate_outro("end", -1, None, "song-2")
        gen_params = udio.posts[0]["json"]["gen_params"]
        self.assertEqual(gen_params["config"]["source"]["song_id"], "song-2")
        self.assertEqual(gen_params["song_section_start"], 0.9)

    def test_extend_without_song_id_fails_early(self):
        with self.assertRaises(ValueError):
            UdioWrapper("tok").generate_extend_song("more", -1, None, None)

    def test_cookie_header_is_well_formed(self):
        self.assertEqual(UdioWrapper("abc").get_headers()["Cookie"], "sb-api-auth-token=abc")

    def test_requests_have_a_timeout(self):
        udio = FakeUdio()
        with udio.patch():
            UdioWrapper("tok", timeout=12).generate_song("jazz", -1)
        self.assertEqual(udio.posts[0]["timeout"], 12)


class CaptchaTests(unittest.TestCase):
    def test_token_is_sent_only_when_udio_asks(self):
        udio = FakeUdio(captcha_required=False)
        with udio.patch():
            UdioWrapper("tok", captcha_token="P1_abc").generate_song("jazz", -1)
        self.assertNotIn("captchaToken", udio.posts[0]["json"])

    def test_token_is_sent_when_required_and_used_once(self):
        udio = FakeUdio(captcha_required=True)
        wrapper = UdioWrapper("tok", captcha_token="P1_abc")
        with udio.patch():
            wrapper.generate_song("jazz", -1)
        self.assertEqual(udio.posts[0]["json"]["captchaToken"], "P1_abc")
        self.assertIsNone(wrapper.captcha_token)

    def test_missing_token_raises_clear_error_without_posting(self):
        udio = FakeUdio(captcha_required=True)
        with udio.patch(), self.assertRaises(CaptchaRequiredError):
            UdioWrapper("tok").generate_song("jazz", -1)
        self.assertEqual(udio.posts, [])

    def test_set_captcha_token(self):
        udio = FakeUdio(captcha_required=True)
        wrapper = UdioWrapper("tok")
        wrapper.set_captcha_token("P1_new")
        with udio.patch():
            wrapper.generate_song("jazz", -1)
        self.assertEqual(udio.posts[0]["json"]["captchaToken"], "P1_new")


class ErrorReportingTests(unittest.TestCase):
    def test_server_error_body_is_printed(self):
        udio = FakeUdio(post_response=response(status=500, text='{"error":"Invalid captcha"}'))
        out = io.StringIO()
        with udio.patch(), redirect_stdout(out):
            result = UdioWrapper("tok").generate_song("jazz", -1)
        self.assertIsNone(result)
        self.assertIn("500", out.getvalue())
        self.assertIn("Invalid captcha", out.getvalue())


if __name__ == "__main__":
    unittest.main()
