import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import MagicMock, patch

import requests

from udio_wrapper import UdioWrapper


class TestUdioWrapper(unittest.TestCase):
    def setUp(self):
        self.wrapper = UdioWrapper("test-auth-token")

    def test_build_generate_payload_without_captcha(self):
        payload = self.wrapper._build_generate_payload("jazz music", 42, "la la")
        self.assertEqual(
            payload,
            {
                "prompt": "jazz music",
                "samplerOptions": {"seed": 42},
                "lyricInput": "la la",
            },
        )
        self.assertNotIn("captchaToken", payload)

    def test_build_generate_payload_uses_instance_captcha_token(self):
        wrapper = UdioWrapper("test-auth-token", captcha_token="instance-token")
        payload = wrapper._build_generate_payload("jazz music", -1)
        self.assertEqual(payload["captchaToken"], "instance-token")

    def test_build_generate_payload_per_call_overrides_instance_token(self):
        wrapper = UdioWrapper("test-auth-token", captcha_token="instance-token")
        payload = wrapper._build_generate_payload(
            "jazz music", -1, captcha_token="override-token"
        )
        self.assertEqual(payload["captchaToken"], "override-token")

    @patch("udio_wrapper.requests.post")
    def test_generate_song_sends_captcha_token(self, mock_post):
        mock_response = MagicMock()
        mock_response.json.return_value = {"track_ids": ["t1"]}
        mock_post.return_value = mock_response

        result = self.wrapper.generate_song("rock", 1, captcha_token="manual-token")

        self.assertEqual(result, {"track_ids": ["t1"]})
        _, kwargs = mock_post.call_args
        self.assertEqual(kwargs["json"]["captchaToken"], "manual-token")

    @patch("udio_wrapper.requests.post")
    def test_make_request_logs_500_captcha_hint(self, mock_post):
        mock_response = MagicMock()
        mock_response.status_code = 500
        mock_response.text = '{"error":"captcha required"}'
        http_error = requests.exceptions.HTTPError(
            "500 Server Error", response=mock_response
        )
        mock_response.raise_for_status.side_effect = http_error
        mock_post.return_value = mock_response

        buf = io.StringIO()
        with redirect_stdout(buf):
            result = self.wrapper.make_request(
                "https://www.udio.com/api/generate-proxy", "POST", data={}
            )

        self.assertIsNone(result)
        output = buf.getvalue()
        self.assertIn("status 500", output)
        self.assertIn("captcha required", output)
        self.assertIn("captcha_token", output)


if __name__ == "__main__":
    unittest.main()
