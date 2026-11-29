import unittest
from unittest.mock import patch, MagicMock
from udio_wrapper import UdioWrapper

class TestUdioWrapper(unittest.TestCase):
    def setUp(self):
        self.auth_token = "test-token"
        self.wrapper = UdioWrapper(self.auth_token)

    def test_get_headers(self):
        headers = self.wrapper.get_headers()
        self.assertEqual(headers["Cookie"], f"sb-api-auth-token={self.auth_token}")
        self.assertIn("User-Agent", headers)
        self.assertIn("sec-ch-ua", headers)
        self.assertNotIn("x-hcaptcha-response", headers)

    def test_get_headers_with_captcha(self):
        wrapper = UdioWrapper(self.auth_token, hcaptcha_token="test-captcha")
        headers = wrapper.get_headers()
        self.assertEqual(headers["x-hcaptcha-response"], "test-captcha")

    @patch('requests.post')
    def test_generate_song_payload(self, mock_post):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"track_ids": ["123"]}
        mock_post.return_value = mock_response

        self.wrapper.generate_song("test prompt", 1234)
        
        args, kwargs = mock_post.call_args
        data = kwargs['json']
        self.assertEqual(data['prompt'], "test prompt")
        self.assertEqual(data['samplerOptions']['seed'], 1234)
        self.assertEqual(data['model_version'], "model-v1")

    @patch('requests.post')
    def test_generate_extend_song_payload(self, mock_post):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"track_ids": ["456"]}
        mock_post.return_value = mock_response

        self.wrapper.generate_extend_song("extend prompt", 1234, "path/to/audio", "song-id")
        
        args, kwargs = mock_post.call_args
        data = kwargs['json']
        self.assertEqual(data['prompt'], "extend prompt")
        self.assertEqual(data['samplerOptions']['audio_conditioning_path'], "path/to/audio")
        self.assertEqual(data['samplerOptions']['audio_conditioning_song_id'], "song-id")
        self.assertEqual(data['model_version'], "model-v1")

if __name__ == '__main__':
    unittest.main()