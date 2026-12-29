import json
import unittest
from unittest.mock import MagicMock

import requests

from udio_wrapper import HCaptchaSolver, UdioWrapper


def _mock_response(status_code=200, json_data=None, text=""):
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.ok = 200 <= status_code < 300
    if json_data is not None:
        resp.json.return_value = json_data
        text = text or json.dumps(json_data)
    else:
        resp.json.side_effect = ValueError("No JSON")
    resp.text = text
    resp.content = text.encode("utf-8")
    if not resp.ok:
        resp.raise_for_status.side_effect = requests.exceptions.HTTPError(f"{status_code} Error", response=resp)
    return resp


class TestUdioWrapperIssue7(unittest.TestCase):
    SITEKEY = "2945592b-1928-43a9-8473-7e71d5342e1d"

    def test_cookie_header_normalization(self):
        self.assertEqual(UdioWrapper("raw-jwt").get_headers()["Cookie"], "sb-api-auth-token=raw-jwt")
        self.assertEqual(
            UdioWrapper("; sb-api-auth-token.0=a; sb-api-auth-token.1=b; ").get_headers()["Cookie"],
            "sb-api-auth-token.0=a; sb-api-auth-token.1=b",
        )

    def test_gen_params_payloads(self):
        w = UdioWrapper("tok", max_retries=0)
        w.session.post = MagicMock(return_value=_mock_response(200, {"track_ids": ["t1"]}))
        w.generate_song("lofi jazz", seed=42)
        sent = w.session.post.call_args.kwargs["json"]["gen_params"]
        self.assertEqual((sent["prompt"], sent["seed"], sent["lyrics_type"], sent["config"]["mode"]), ("lofi jazz", 42, "generate", "regular"))

        w.generate_song("strings", custom_lyrics="")
        self.assertEqual(w.session.post.call_args.kwargs["json"]["gen_params"]["lyrics_type"], "instrumental")

        w.generate_outro("fade", 7, "/songs/t1.mp3", "t1")
        outro = w.session.post.call_args.kwargs["json"]["gen_params"]
        self.assertEqual((outro["config"]["mode"], outro["song_section_start"]), ("continuation", 0.9))

    def test_reactive_auto_solve_on_500(self):
        w = UdioWrapper("tok", captcha_solver=lambda sk, u: f"solved-{sk}", hcaptcha_site_key=self.SITEKEY, max_retries=0)
        w.session.get = MagicMock(return_value=_mock_response(200, {"required": False}))
        w.session.post = MagicMock(
            side_effect=[_mock_response(500, {"error": "Internal Server Error"}), _mock_response(200, {"track_ids": ["ok"]})]
        )
        self.assertEqual(w.generate_song("synthwave"), {"track_ids": ["ok"]})
        self.assertEqual(w.session.post.call_args_list[1].kwargs["json"]["captchaToken"], f"solved-{self.SITEKEY}")

    def test_task_api_solver(self):
        sess = MagicMock()
        sess.post.side_effect = [
            _mock_response(200, {"errorId": 0, "taskId": 9}),
            _mock_response(200, {"errorId": 0, "status": "ready", "solution": {"gRecaptchaResponse": "tok-ok"}}),
        ]
        solver = HCaptchaSolver(api_key="k", site_key=self.SITEKEY, solve_endpoint="/mock-solver", poll_interval=0.01, session=sess)
        self.assertEqual(solver.solve(), "tok-ok")


if __name__ == "__main__":
    unittest.main()
