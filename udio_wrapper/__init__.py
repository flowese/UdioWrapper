"""
Udio Wrapper
Author: Flowese
Version: 0.0.3
Date: 2024-04-15
Description: Generates songs using the Udio API using textual prompts.
"""

import logging
import http.client
import math
from urllib.parse import quote
import time

import requests

from ._download import download, trusted_host

log = logging.getLogger(__name__)


class UdioError(Exception):
    """Safe diagnostics without the original request or response."""

    def __init__(self, message, status=None):
        self.status = status
        super().__init__(message if status is None else f"{message} (HTTP {status})")


class AuthenticationError(UdioError):
    pass


class AccessDeniedError(UdioError):
    pass


class CaptchaRequiredError(UdioError):
    pass


def _valid_ids(ids):
    return (isinstance(ids, (list, tuple)) and bool(ids)
            and all(isinstance(item, str) and item.strip() == item and item
                    and item.isprintable() and "," not in item for item in ids)
            and len(set(ids)) == len(ids))


def _challenge(body):
    if not isinstance(body, dict):
        return False
    return (body.get("captchaRequired") is True or
            any(body.get(key) in ("captcha_required", "hcaptcha_required",
                                  "invalid_captcha", "captcha_invalid")
                for key in ("code", "error")))


class UdioWrapper:
    API_BASE_URL = "https://www.udio.com/api"

    def __init__(self, auth_token, *, timeout=60, raise_on_error=False,
                 captcha_provider=None, legacy_payload=False, max_polls=120,
                 model_type="udio32-v1.5", download_hosts=("www.udio.com",),
                 max_download_bytes=64 * 1024 * 1024):
        if not isinstance(auth_token, str) or not auth_token or any(
                char in ";," or not 33 <= ord(char) <= 126 for char in auth_token):
            raise ValueError("Provide a single session cookie value")
        if (not isinstance(timeout, (float, int)) or not math.isfinite(timeout)
                or timeout <= 0 or type(max_polls) is not int or max_polls < 1):
            raise ValueError("timeout and max_polls must be positive")
        if not isinstance(model_type, str) or not model_type.strip():
            raise ValueError("Provide a nonempty model identifier")
        if type(max_download_bytes) is not int or max_download_bytes < 1:
            raise ValueError("Provide a positive download limit")
        if isinstance(download_hosts, str):
            raise ValueError("Provide a collection of trusted hostnames")
        hosts = tuple(download_hosts)
        if not all(trusted_host(host) for host in hosts):
            raise ValueError("Invalid download hostname")
        self.download_hosts = frozenset(host.lower() for host in hosts)
        self.max_download_bytes = max_download_bytes
        self.model_type = model_type
        self.auth_token = auth_token
        self.timeout = timeout
        self.max_polls = max_polls
        self.raise_on_error = raise_on_error
        self.captcha_provider = captcha_provider
        self.legacy_payload = legacy_payload
        self.all_track_ids = []

    def _fail(self, error):
        log.warning("%s", error)
        if self.raise_on_error:
            raise error from None
        return None

    def make_request(self, url, method, data=None, headers=None):
        operation = "POST" if method == "POST" else "GET"
        endpoint = url.split("?", 1)[0]
        for route in ("/generate-proxy/captcha", "/generate-proxy", "/songs"):
            if endpoint == self.API_BASE_URL + route:
                operation += " " + route
                break
        try:
            kwargs = dict(headers=headers, timeout=self.timeout, allow_redirects=False)
            if method == "POST":
                response = requests.post(url, json=data, **kwargs)
            else:
                response = requests.get(url, **kwargs)
        except requests.Timeout:
            return self._fail(UdioError(f"{operation} timed out"))
        except requests.RequestException:
            return self._fail(UdioError(f"{operation} request failed"))

        status = response.status_code
        if 200 <= status < 300:
            return response
        try:
            body = response.json()
        except ValueError:
            body = None
        if _challenge(body):
            error = CaptchaRequiredError("Complete verification in Udio", status)
        elif status == 403:
            error = AccessDeniedError("Access denied", status)
        elif status == 401:
            error = AuthenticationError("Check session and account access", status)
        else:
            error = UdioError(f"{operation} failed", status)
        return self._fail(error)

    def _json(self, path, data=None):
        response = self.make_request(
            self.API_BASE_URL + path, "GET" if data is None else "POST",
            data, self.get_headers(data is None))
        if response is None:
            return None
        try:
            body = response.json()
        except ValueError:
            return self._fail(UdioError("Expected JSON", response.status_code))
        if _challenge(body):
            return self._fail(CaptchaRequiredError("Complete verification in Udio"))
        if not isinstance(body, dict):
            return self._fail(UdioError("Expected a JSON object"))
        return body

    def get_headers(self, get_request=False):
        return {
            "Accept": "application/json, text/plain, */*" if get_request else "application/json",
            "Content-Type": "application/json",
            "Cookie": f"sb-api-auth-token={self.auth_token}",
            "Origin": "https://www.udio.com",
            "Referer": "https://www.udio.com/my-creations",
        }

    def create_complete_song(self, short_prompt, extend_prompts, outro_prompt, seed=-1, custom_lyrics_short=None, custom_lyrics_extend=None, custom_lyrics_outro=None, num_extensions=1):
        if num_extensions > 0 and not extend_prompts:
            return self._fail(UdioError("Provide an extension prompt"))

        # Generate the short song
        short_song_result = self.create_song(short_prompt, seed, custom_lyrics_short)
        if not short_song_result:
            return None

        last_song_result = short_song_result
        extend_song_results = []

        # Generate the extend songs
        for i in range(num_extensions):
            if i < len(extend_prompts):
                prompt = extend_prompts[i]
                lyrics = custom_lyrics_extend[i] if custom_lyrics_extend and i < len(custom_lyrics_extend) else None
            else:
                prompt = extend_prompts[-1]  # Reuse the last prompt if not enough are provided
                lyrics = custom_lyrics_extend[-1] if custom_lyrics_extend else None

            extend_song_result = self.extend(
                prompt,
                seed,
                audio_conditioning_path=last_song_result[0]['song_path'],
                audio_conditioning_song_id=last_song_result[0]['id'],
                custom_lyrics=lyrics
            )
            if not extend_song_result:
                return None

            extend_song_results.append(extend_song_result)
            last_song_result = extend_song_result

        # Generate the outro
        outro_song_result = self.add_outro(
            outro_prompt,
            seed,
            audio_conditioning_path=last_song_result[0]['song_path'],
            audio_conditioning_song_id=last_song_result[0]['id'],
            custom_lyrics=custom_lyrics_outro
        )
        if not outro_song_result:
            return None

        return {
            "short_song": short_song_result,
            "extend_songs": extend_song_results,
            "outro_song": outro_song_result
        }

    def create_song(self, prompt, seed=-1, custom_lyrics=None):
        song_result = self.generate_song(prompt, seed, custom_lyrics)
        if not song_result:
            return None
        track_ids = song_result.get('track_ids', [])
        self.all_track_ids.extend(track_ids)
        return self.process_songs(track_ids, "short_songs")

    def extend(self, prompt, seed=-1, audio_conditioning_path=None, audio_conditioning_song_id=None, custom_lyrics=None):
        extend_song_result = self.generate_extend_song(
            prompt, seed, audio_conditioning_path, audio_conditioning_song_id, custom_lyrics
        )
        if not extend_song_result:
            return None
        extend_track_ids = extend_song_result.get('track_ids', [])
        self.all_track_ids.extend(extend_track_ids)
        return self.process_songs(extend_track_ids, "extend_songs")

    def add_outro(self, prompt, seed=-1, audio_conditioning_path=None, audio_conditioning_song_id=None, custom_lyrics=None):
        outro_result = self.generate_outro(
            prompt, seed, audio_conditioning_path, audio_conditioning_song_id, custom_lyrics
        )
        if not outro_result:
            return None
        outro_track_ids = outro_result.get('track_ids', [])
        self.all_track_ids.extend(outro_track_ids)
        return self.process_songs(outro_track_ids, "outro_songs")

    def requires_captcha(self):
        body = self._json("/generate-proxy/captcha")
        if body is None:
            return None
        if not isinstance(body.get("required"), bool):
            return self._fail(UdioError("Unknown verification requirement"))
        return body["required"]

    def _generate(self, prompt, seed, lyrics, mode="regular", path=None, song_id=None):
        if mode != "regular" and not song_id:
            return self._fail(UdioError("A source song ID is required"))
        if self.legacy_payload:
            options = {"seed": seed}
            if mode != "regular":
                options.update(audio_conditioning_path=path, audio_conditioning_song_id=song_id,
                               audio_conditioning_type="continuation")
            if mode == "outro":
                options["crop_start_time"] = 0.9
            payload = {"prompt": prompt, "samplerOptions": options}
            if lyrics:
                payload["lyricInput"] = lyrics
        else:
            config = {"mode": "regular"}
            if mode != "regular":
                config = {"mode": "continuation",
                          "source": {"source_type": "song", "song_id": song_id}}
            params = dict(prompt=prompt, seed=seed, model_type=self.model_type,
                          lyrics=lyrics or "", lyrics_type="user" if lyrics else "generate",
                          config=config)
            if mode == "outro":
                params["song_section_start"] = 0.9
            payload = {"gen_params": params}

        required = self.requires_captcha()
        if required is None:
            return None
        if required:
            try:
                token = self.captcha_provider() if self.captcha_provider else None
            except Exception:
                # A caller's callback may include sensitive details in its error.
                return self._fail(CaptchaRequiredError("Verification provider failed"))
            if not isinstance(token, str) or not token.strip():
                return self._fail(CaptchaRequiredError("Complete verification in Udio"))
            payload["captchaToken"] = token.strip()

        result = self._json("/generate-proxy", payload)
        if result is None:
            return None
        ids = result.get("track_ids")
        if not _valid_ids(ids):
            return self._fail(UdioError("Missing or invalid track IDs"))
        return result

    def generate_song(self, prompt, seed, custom_lyrics=None):
        return self._generate(prompt, seed, custom_lyrics)

    def generate_extend_song(self, prompt, seed, audio_conditioning_path,
                             audio_conditioning_song_id, custom_lyrics=None):
        return self._generate(prompt, seed, custom_lyrics, "extend",
                              audio_conditioning_path, audio_conditioning_song_id)

    def generate_outro(self, prompt, seed, audio_conditioning_path,
                       audio_conditioning_song_id, custom_lyrics=None):
        return self._generate(prompt, seed, custom_lyrics, "outro",
                              audio_conditioning_path, audio_conditioning_song_id)

    def process_songs(self, track_ids, folder):
        for attempt in range(self.max_polls):
            if attempt:
                time.sleep(5)
            status = self.check_song_status(track_ids)
            if status is None:
                return None
            if status["all_finished"]:
                songs = status["data"]["songs"]
                for song in songs:
                    if self.download_song(song["song_path"], song["title"], folder) is False:
                        return None
                return songs
        return self._fail(UdioError("Song polling limit reached"))

    def check_song_status(self, song_ids):
        if not _valid_ids(song_ids):
            return self._fail(UdioError("Invalid or duplicate song IDs"))
        query = ",".join(quote(item, safe="") for item in song_ids)
        data = self._json("/songs?songIds=" + query)
        if data is None:
            return None
        songs = data.get("songs")
        if not isinstance(songs, list):
            return self._fail(UdioError("Invalid song status"))
        expected = set(song_ids)
        by_id = {}
        for song in songs:
            if not isinstance(song, dict) or not isinstance(song.get("finished"), bool):
                return self._fail(UdioError("Invalid song status"))
            key = song.get("id")
            if not isinstance(key, str) or key not in expected or key in by_id:
                return self._fail(UdioError("Unexpected or duplicate song ID"))
            by_id[key] = song
        ordered = [by_id[key] for key in song_ids if key in by_id]
        done = len(ordered) == len(expected) and all(song["finished"] for song in ordered)
        if done and not all(isinstance(song.get(key), str) and song[key].strip()
                            for song in ordered for key in ("song_path", "title")):
            return self._fail(UdioError("Incomplete song metadata"))
        return {"all_finished": done, "data": dict(data, songs=ordered)}

    def download_song(self, song_url, song_title, folder="downloaded_songs"):
        try:
            download(song_url, song_title, folder, self.download_hosts,
                     self.timeout, self.max_download_bytes)
        except (http.client.HTTPException, OSError, ValueError):
            self._fail(UdioError("Song download failed"))
            return False
