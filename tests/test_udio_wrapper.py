import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import MagicMock, patch

import requests

from udio_wrapper import UdioWrapper


class TestUdioWrapperCaptchaAndErrors(unittest.TestCase):
    def test_cookie_header_has_no_leading_semicolon(self):
        w = UdioWrapper("tok_123")
        headers = w.get_headers()
        self.assertEqual(headers["Cookie"], "sb-api-auth-token=tok_123")

    @patch("udio_wrapper.requests.post")
    def test_generate_song_sends_explicit_captcha_token(self, mock_post):
        ok_resp = MagicMock()
        ok_resp.raise_for_status.return_value = None
        ok_resp.json.return_value = {"track_ids": ["t1"]}
        mock_post.return_value = ok_resp

        w = UdioWrapper("tok_123")
        res = w.generate_song("ambient synth", -1, captcha_token="hcap_abc")
        self.assertEqual(res, {"track_ids": ["t1"]})
        sent_json = mock_post.call_args.kwargs["json"]
        self.assertEqual(sent_json["captchaToken"], "hcap_abc")

    @patch("udio_wrapper.requests.post")
    def test_solver_refreshes_on_500_and_succeeds(self, mock_post):
        err_resp = MagicMock()
        err_resp.status_code = 500
        err_resp.text = '{"error":"captcha verification failed"}'
        http_err = requests.exceptions.HTTPError("500 Server Error", response=err_resp)

        fail_resp = MagicMock()
        fail_resp.raise_for_status.side_effect = http_err

        ok_resp = MagicMock()
        ok_resp.raise_for_status.return_value = None
        ok_resp.json.return_value = {"track_ids": ["t_retry"]}

        mock_post.side_effect = [fail_resp, ok_resp]
        tokens = iter(["stale_tok", "fresh_tok"])
        w = UdioWrapper("tok_123", captcha_solver=lambda: next(tokens))

        res = w.generate_song("jazz", 42)
        self.assertEqual(res, {"track_ids": ["t_retry"]})
        self.assertEqual(mock_post.call_count, 2)
        self.assertEqual(mock_post.call_args_list[0].kwargs["json"]["captchaToken"], "stale_tok")
        self.assertEqual(mock_post.call_args_list[1].kwargs["json"]["captchaToken"], "fresh_tok")

    @patch("udio_wrapper.requests.post")
    def test_500_without_captcha_logs_response_and_hint(self, mock_post):
        err_resp = MagicMock()
        err_resp.status_code = 500
        err_resp.text = '{"message":"Missing hCaptcha token"}'
        fail_resp = MagicMock()
        fail_resp.raise_for_status.side_effect = requests.exceptions.HTTPError("500 Server Error", response=err_resp)
        mock_post.return_value = fail_resp

        w = UdioWrapper("tok_123")
        buf = io.StringIO()
        with redirect_stdout(buf):
            res = w.generate_song("rock", -1)
        out = buf.getvalue()
        self.assertIsNone(res)
        self.assertIn("Missing hCaptcha token", out)
        self.assertIn("captcha_token", out)


if __name__ == "__main__":
    unittest.main()
