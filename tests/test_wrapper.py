import json
import unittest
from unittest.mock import Mock, patch

import requests

from udio_wrapper import AccessDeniedError, AuthenticationError, CaptchaRequiredError, UdioError, UdioWrapper


def response(body, status=200):
    result = requests.Response()
    result.status_code = status
    result._content = body if isinstance(body, bytes) else json.dumps(body).encode()
    return result


class WrapperTests(unittest.TestCase):
    def setUp(self):
        for name in ("get", "post"):
            mock = patch("udio_wrapper.requests." + name)
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)
        self.get.return_value = response({"required": False})
        self.post.return_value = response({"track_ids": ["one"]})
        self.client = UdioWrapper("session-secret", raise_on_error=True)

    def submit(self):
        return self.client.generate_song("private-prompt", 42)

    @property
    def payload(self):
        return self.post.call_args.kwargs["json"]

    def test_regular(self):
        self.client.captcha_provider = Mock()
        self.assertEqual(self.submit(), {"track_ids": ["one"]})
        self.client.captcha_provider.assert_not_called()
        self.assertEqual(self.get.call_args.args[0], self.client.API_BASE_URL + "/generate-proxy/captcha")
        self.assertEqual(self.post.call_args.args[0], self.client.API_BASE_URL + "/generate-proxy")
        for call in (self.get.call_args, self.post.call_args):
            self.assertEqual(call.kwargs["headers"]["Cookie"], "sb-api-auth-token=session-secret")
            self.assertFalse(call.kwargs["allow_redirects"])
            self.assertEqual(call.kwargs["timeout"], 60)
        self.assertNotIn("captchaToken", self.payload)
        self.assertEqual(self.payload, {"gen_params": {
            "prompt": "private-prompt", "seed": 42, "model_type": "udio32-v1.5",
            "lyrics": "", "lyrics_type": "generate", "config": {"mode": "regular"}}})

    def test_model_override(self):
        client = UdioWrapper("cookie", model_type="test-only")
        client.generate_song("x", 1)
        self.assertEqual(self.payload["gen_params"]["model_type"], "test-only")
        with self.assertRaises(ValueError):
            UdioWrapper("cookie", model_type=" ")

    def test_continuations(self):
        for outro, generate in enumerate((self.client.generate_extend_song, self.client.generate_outro)):
            generate("prompt", -1, "path", "id", "verse")
            expected = {"prompt": "prompt", "seed": -1, "model_type": "udio32-v1.5",
                        "lyrics_type": "user", "lyrics": "verse",
                        "config": {"mode": "continuation",
                                   "source": {"source_type": "song", "song_id": "id"}}}
            if outro:
                expected["song_section_start"] = 0.9
            self.assertEqual(self.payload, {"gen_params": expected})

    def test_legacy(self):
        self.client.legacy_payload = True
        self.client.generate_song("prompt", 1)
        self.assertEqual(self.payload, {"prompt": "prompt", "samplerOptions": {"seed": 1}})
        for outro, generate in enumerate((self.client.generate_extend_song, self.client.generate_outro)):
            generate("prompt", 1, "path", "id", "lyrics")
            options = dict(seed=1, audio_conditioning_path="path",
                           audio_conditioning_song_id="id", audio_conditioning_type="continuation")
            if outro:
                options["crop_start_time"] = 0.9
            self.assertEqual(self.payload, {"prompt": "prompt", "lyricInput": "lyrics",
                                            "samplerOptions": options})

    def test_missing_verification(self):
        self.get.return_value = response({"required": True})
        for provider in (None, lambda: "  ", lambda: None):
            self.client.captcha_provider = provider
            with self.assertRaises(CaptchaRequiredError):
                self.submit()
        self.post.assert_not_called()

    def test_each_submission_needs_fresh_verification(self):
        self.get.return_value = response({"required": True})
        self.client.captcha_provider = Mock(side_effect=["first", "second"])
        self.submit()
        self.submit()
        self.assertEqual([c.kwargs["json"].get("captchaToken") for c in self.post.call_args_list],
                         ["first", "second"])
        self.assertEqual(self.get.call_count, 2)

    def test_unknown_check_stops_generation(self):
        for body in ({}, {"required": 1}, [], b"html"):
            self.get.return_value = response(body)
            with self.assertRaises(UdioError):
                self.submit()
        self.post.assert_not_called()

    def test_auth_and_redirect(self):
        for status in (401, 403, 302):
            self.get.return_value = response({}, status)
            with self.assertRaises({401: AuthenticationError, 403: AccessDeniedError, 302: UdioError}[status]) as caught:
                self.submit()
            self.assertEqual(caught.exception.status, status)
        self.post.assert_not_called()

    def test_explicit_challenge_no_retry(self):
        self.post.return_value = response({"code": "invalid_captcha"}, 403)
        with self.assertRaises(CaptchaRequiredError):
            self.submit()
        self.post.assert_called_once()

    def test_generic_500_is_not_a_challenge(self):
        self.get.return_value = response({"required": True})
        self.client.captcha_provider = lambda: "token-secret"
        self.post.return_value = response(b"session-secret token-secret private-prompt captcha", 500)
        with self.assertLogs("udio_wrapper") as logs, self.assertRaises(UdioError) as caught:
            self.submit()
        self.assertIs(type(caught.exception), UdioError)
        self.assertEqual(caught.exception.status, 500)
        message = str(logs.output) + str(caught.exception)
        self.assertIn("500", message)
        for private in ("secret", "private-prompt", "captcha"):
            self.assertNotIn(private, message)
        self.post.assert_called_once()

    def test_default_returns_none(self):
        self.post.return_value = response({}, 429)
        with self.assertLogs("udio_wrapper"):
            self.assertIsNone(UdioWrapper("cookie").create_song("prompt"))
        self.get.assert_called_once()

    def test_transport(self):
        for error in (requests.Timeout, requests.ConnectionError):
            self.get.side_effect = error("session-secret")
            with self.assertLogs("udio_wrapper") as logs, self.assertRaises(UdioError):
                self.submit()
            self.assertNotIn("secret", str(logs.output))
        self.post.assert_not_called()

    def test_bad_generation_response(self):
        for body in (b"html", [], {}, {"track_ids": []}, {"track_ids": [None]}):
            self.post.return_value = response(body)
            with self.assertRaises(UdioError):
                self.submit()

    def test_invalid_input(self):
        for token in ("", "x;y", "x\ny", None):
            with self.assertRaises(ValueError):
                UdioWrapper(token)
        with self.assertRaises(UdioError):
            self.client.extend("x")
        self.get.assert_not_called()

    def test_invalid_status(self):
        for songs in (None, [{}], [{"finished": True}]):
            self.get.return_value = response({"songs": songs})
            with self.assertRaises(UdioError):
                self.client.check_song_status(["x"])

    @patch("udio_wrapper.time.sleep")
    def test_bounded_poll(self, sleep):
        self.client.max_polls = 2
        self.get.return_value = response({"songs": []})
        with self.assertRaisesRegex(UdioError, "polling limit"):
            self.client.process_songs(["one"], "folder")
        sleep.assert_called_once_with(5)

    def test_duplicate_submitted_ids(self):
        self.post.return_value = response({"track_ids": ["one", "one"]})
        with self.assertRaises(UdioError):
            self.submit()

    def test_invalid_requested_ids(self):
        for ids in ([], ["x", "x"], ["x,y"], [None], "one"):
            with self.assertRaises(UdioError):
                self.client.check_song_status(ids)
        self.get.assert_not_called()

    def test_mismatched_or_duplicate_results(self):
        for ids in (["other"], ["one", "one"], ["one", "other"], [[]]):
            songs = [dict(id=i, finished=True, title="x", song_path="path") for i in ids]
            self.get.return_value = response({"songs": songs})
            with self.assertRaises(UdioError):
                self.client.check_song_status(["one"] if len(ids) == 1 else ["one", "two"])

    @patch("udio_wrapper.time.sleep")
    @patch.object(UdioWrapper, "download_song")
    def test_partial_then_reordered(self, download, sleep):
        one = dict(id="one", finished=True, title="A", song_path="a")
        two = dict(id="two", finished=True, title="B", song_path="b")
        self.get.side_effect = [response({"songs": batch}) for batch in
                                ([two], [dict(one, finished=False), two], [two, one])]
        result = self.client.process_songs(["one", "two"], "folder")
        self.assertEqual(result, [one, two])
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual([call.args[0] for call in download.call_args_list], ["a", "b"])

    @patch.object(UdioWrapper, "download_song")
    def test_sequence(self, download):
        ids = ["short", "first", "second", "end"]
        responses = []
        for key in ids:
            song = dict(id=key, title="test", song_path="path", finished=True)
            responses.extend([response({"required": False}), response({"songs": [song]})])
        self.get.side_effect = responses
        self.post.side_effect = [response({"track_ids": [key]}) for key in ids]
        result = self.client.create_complete_song("start", ["middle"], "end", num_extensions=2)
        self.assertEqual(result["outro_song"], [song])
        self.assertEqual(download.call_count, 4)
        self.assertEqual(self.client.all_track_ids, ids)
        params = [call.kwargs["json"]["gen_params"] for call in self.post.call_args_list]
        self.assertEqual([p["config"]["source"]["song_id"] for p in params[1:]], ids[:-1])

    def test_post_timeout_no_retry(self):
        self.post.side_effect = requests.Timeout("secret")
        with self.assertRaises(UdioError):
            self.submit()
        self.post.assert_called_once()

    def test_provider_failure_is_private(self):
        self.get.return_value = response({"required": True})
        self.client.captcha_provider = Mock(side_effect=RuntimeError("private"))
        with self.assertLogs("udio_wrapper") as logs, self.assertRaises(CaptchaRequiredError):
            self.submit()
        self.assertNotIn("private", str(logs.output))
        self.post.assert_not_called()

    def test_download_failure_stops_processing(self):
        song = dict(id="one", title="test", song_path="private", finished=True)
        self.get.side_effect = [response({"songs": [song]}), response({}, 403)]
        with self.assertLogs("udio_wrapper") as logs:
            self.assertIsNone(UdioWrapper("cookie").process_songs(["one"], "folder"))
        self.assertNotIn("private", str(logs.output))

    def test_non_challenge_http_errors(self):
        for status in (429, 502, 503):
            self.post.return_value = response({"message": "private"}, status)
            with self.assertRaises(UdioError) as caught:
                self.submit()
            self.assertIs(type(caught.exception), UdioError)
            self.assertEqual(caught.exception.status, status)
        self.assertEqual(self.post.call_count, 3)

    def test_unknown_preflight_stops_legacy(self):
        self.client.legacy_payload = True
        self.get.return_value = response({}, 404)
        with self.assertRaises(UdioError):
            self.submit()
        self.post.assert_not_called()

    def test_status_query_escaped(self):
        self.get.return_value = response({"songs": []})
        self.client.check_song_status(["a&b", "c#d"])
        self.assertEqual(self.get.call_args.args[0], self.client.API_BASE_URL + "/songs?songIds=a%26b,c%23d")
