from unittest import mock

import requests

from udio_wrapper import UdioWrapper


def _response(json_data):
    response = mock.Mock()
    response.json.return_value = json_data
    response.raise_for_status.return_value = None
    return response


def _posted_json(post_mock):
    return post_mock.call_args.kwargs["json"]


@mock.patch("udio_wrapper.requests.post")
def test_generate_song_sends_manual_captcha_token(post):
    post.return_value = _response({"track_ids": ["a", "b"]})
    wrapper = UdioWrapper("auth", captcha_token="tok-1")

    result = wrapper.generate_song("prompt", 42, custom_lyrics="la la")

    assert result == {"track_ids": ["a", "b"]}
    assert post.call_args.args[0] == "https://www.udio.com/api/generate-proxy"
    assert _posted_json(post) == {
        "prompt": "prompt",
        "samplerOptions": {"seed": 42},
        "lyricInput": "la la",
        "captchaToken": "tok-1",
    }


@mock.patch("udio_wrapper.requests.post")
def test_manual_captcha_token_is_single_use(post):
    post.return_value = _response({"track_ids": []})
    wrapper = UdioWrapper("auth", captcha_token="tok-1")

    wrapper.generate_song("p", 1)
    wrapper.generate_song("p", 1)

    assert "captchaToken" not in _posted_json(post)
    assert wrapper.captcha_token is None


@mock.patch("udio_wrapper.requests.post")
def test_captcha_solver_called_for_each_request(post):
    post.return_value = _response({"track_ids": []})
    tokens = iter(["s1", "s2"])
    wrapper = UdioWrapper("auth", captcha_solver=lambda: next(tokens))

    wrapper.generate_extend_song("p", 1, "path", "song-id")
    assert _posted_json(post)["captchaToken"] == "s1"
    wrapper.generate_outro("p", 1, "path", "song-id")
    assert _posted_json(post)["captchaToken"] == "s2"


@mock.patch("udio_wrapper.requests.post")
def test_no_captcha_configured_omits_token(post):
    post.return_value = _response({"track_ids": []})
    wrapper = UdioWrapper("auth")

    wrapper.generate_song("p", 1)

    assert "captchaToken" not in _posted_json(post)


@mock.patch("udio_wrapper.requests.post")
def test_generate_returns_none_on_http_error(post):
    response = _response({})
    response.raise_for_status.side_effect = requests.exceptions.HTTPError("500 Server Error")
    post.return_value = response
    wrapper = UdioWrapper("auth", captcha_token="tok")

    assert wrapper.generate_song("p", 1) is None


@mock.patch("udio_wrapper.time.sleep", lambda s: None)
@mock.patch("udio_wrapper.requests.get")
@mock.patch("udio_wrapper.requests.post")
def test_solve_captcha_2captcha_polls_until_ready(post, get):
    post.return_value = _response({"status": 1, "request": "cap-id"})
    get.side_effect = [
        _response({"status": 0, "request": "CAPCHA_NOT_READY"}),
        _response({"status": 1, "request": "solved-token"}),
    ]
    wrapper = UdioWrapper("auth", twocaptcha_api_key="key", hcaptcha_sitekey="site")

    assert wrapper.solve_captcha_2captcha() == "solved-token"
    submitted = post.call_args.kwargs["data"]
    assert submitted["method"] == "hcaptcha"
    assert submitted["sitekey"] == "site"
    assert submitted["key"] == "key"
    assert get.call_args.kwargs["params"]["id"] == "cap-id"


@mock.patch("udio_wrapper.requests.post")
def test_solve_captcha_2captcha_submit_error_returns_none(post):
    post.return_value = _response({"status": 0, "request": "ERROR_WRONG_USER_KEY"})
    wrapper = UdioWrapper("auth", twocaptcha_api_key="bad")

    assert wrapper.solve_captcha_2captcha() is None


@mock.patch("udio_wrapper.time.sleep", lambda s: None)
@mock.patch("udio_wrapper.requests.get")
@mock.patch("udio_wrapper.requests.post")
def test_solve_captcha_2captcha_solve_error_returns_none(post, get):
    post.return_value = _response({"status": 1, "request": "cap-id"})
    get.return_value = _response({"status": 0, "request": "ERROR_CAPTCHA_UNSOLVABLE"})
    wrapper = UdioWrapper("auth", twocaptcha_api_key="key")

    assert wrapper.solve_captcha_2captcha() is None


def test_default_sitekey_used_when_not_overridden():
    assert UdioWrapper("auth").hcaptcha_sitekey == UdioWrapper.HCAPTCHA_SITEKEY
