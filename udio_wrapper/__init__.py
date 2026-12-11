"""
Udio Wrapper
Author: Flowese
Version: 0.1.0
Date: 2026-12-11
Description: Generates songs using the Udio API using textual prompts.

Udio's front-end now posts a ``gen_params`` body to ``/api/generate-proxy``
(plus a ``captchaToken`` when ``GET /api/generate-proxy/captcha`` reports that
one is required). This release follows that contract.
"""

import os
import time

import requests

DEFAULT_MODEL = "udio32-v1.5"
DEFAULT_NUM_SONGS = 2
# Sampler defaults used by Udio's own front-end.
DEFAULT_SAMPLER = {
    "prompt_strength": 0.5,
    "clarity_strength": 0.25,
    "lyrics_strength": 0.5,
    "generation_quality": 0.75,
    "bypass_prompt_optimization": True,
}


class UdioWrapper:
    API_BASE_URL = "https://www.udio.com/api"

    def __init__(
        self,
        auth_token,
        captcha_token=None,
        captcha_solver=None,
        model_type=DEFAULT_MODEL,
        timeout=60,
        verify_captcha=True,
    ):
        """
        :param auth_token: value of the ``sb-api-auth-token`` cookie, or a full
            ``name=value; name2=value2`` cookie string.
        :param captcha_token: a static hCaptcha token.
        :param captcha_solver: callable returning a fresh hCaptcha token. Used
            when a token is required, and to refresh it once after a failure.
        :param model_type: Udio model, e.g. ``udio32-v1.5`` or ``udio130-v1.5``.
        :param timeout: per-request timeout in seconds.
        :param verify_captcha: ask Udio whether a captcha is required before
            generating. Set False to skip the extra GET.
        """
        if not auth_token:
            auth_token = os.environ.get("UDIO_AUTH_TOKEN", "")
        if not captcha_token:
            captcha_token = os.environ.get("UDIO_CAPTCHA_TOKEN") or None
        self.auth_token = auth_token
        self.captcha_token = captcha_token
        self.captcha_solver = captcha_solver
        self.model_type = model_type
        self.timeout = timeout
        self.verify_captcha = verify_captcha
        self.all_track_ids = []

    # ------------------------------------------------------------------ HTTP

    def _cookie_header(self):
        if "=" in self.auth_token:
            return self.auth_token
        return f"sb-api-auth-token={self.auth_token}"

    def make_request(self, url, method, data=None, headers=None):
        try:
            if method == "POST":
                response = requests.post(
                    url, headers=headers, json=data, timeout=self.timeout
                )
            else:
                response = requests.get(url, headers=headers, timeout=self.timeout)
            response.raise_for_status()
            return response
        except requests.exceptions.HTTPError as e:
            self._report_http_error(method, url, e)
            return None
        except requests.exceptions.RequestException as e:
            print(f"Error making {method} request to {url}: {e}")
            return None

    @staticmethod
    def _report_http_error(method, url, error):
        response = getattr(error, "response", None)
        if response is None:
            print(f"Error making {method} request to {url}: {error}")
            return
        print(
            f"Error making {method} request to {url}: "
            f"{response.status_code} {response.reason or ''}".rstrip()
        )
        body = (response.text or "").strip()
        if body:
            print(f"Server said: {body[:500]}")
        if response.status_code == 500 and "captcha" in body.lower():
            print(
                "Hint: Udio asked for human verification. Pass captcha_token=... "
                "or captcha_solver=<callable returning a token> to UdioWrapper."
            )

    def get_headers(self, get_request=False):
        headers = {
            "Accept": "application/json, text/plain, */*" if get_request else "application/json",
            "Content-Type": "application/json",
            "Cookie": self._cookie_header(),
            "Origin": "https://www.udio.com",
            "Referer": "https://www.udio.com/create",
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
        }
        if not get_request:
            headers.update({
                "sec-ch-ua": '"Google Chrome";v="123", "Not:A-Brand";v="8", "Chromium";v="123"',
                "sec-ch-ua-mobile": "?0",
                "sec-ch-ua-platform": '"macOS"',
                "sec-fetch-dest": "empty",
            })
        return headers

    # --------------------------------------------------------------- captcha

    def requires_captcha(self):
        """True when Udio currently wants an hCaptcha token for generation."""
        url = f"{self.API_BASE_URL}/generate-proxy/captcha"
        response = self.make_request(url, "GET", None, self.get_headers(True))
        if not response:
            return False
        try:
            return bool(response.json().get("required"))
        except ValueError:
            return False

    def _fresh_captcha_token(self):
        if self.captcha_solver:
            token = self.captcha_solver()
            if token:
                self.captcha_token = token
                return token
        return self.captcha_token

    def _post_generate(self, gen_params, num_songs=DEFAULT_NUM_SONGS):
        """POST one generation request, refreshing the captcha token once if
        Udio rejects it."""
        needs_token = not self.verify_captcha or self.requires_captcha()
        payload = {"gen_params": gen_params, "num_songs": num_songs}
        if needs_token:
            token = self.captcha_token or self._fresh_captcha_token()
            if token:
                payload["captchaToken"] = token

        url = f"{self.API_BASE_URL}/generate-proxy"
        response = self.make_request(url, "POST", payload, self.get_headers())
        if response is not None or not self.captcha_solver:
            return response.json() if response else None

        # Rejected, and a solver can supply a fresh token: retry exactly once.
        token = self._fresh_captcha_token()
        if token:
            payload["captchaToken"] = token
        response = self.make_request(url, "POST", payload, self.get_headers())
        return response.json() if response else None

    # ------------------------------------------------------------- generation

    def _gen_params(
        self,
        prompt,
        seed,
        custom_lyrics,
        mode="regular",
        song_id=None,
        audio_path=None,
        context_length=130,
        song_section_start=0.4,
        model_type=None,
        **overrides,
    ):
        model = model_type or self.model_type
        if mode in ("continuation", "precede") and "130" in model:
            # Udio does not allow continuing on the 130 models.
            print(f"{model} cannot continue; using {DEFAULT_MODEL} instead.")
            model = DEFAULT_MODEL
        params = {
            "prompt": prompt,
            "lyrics": custom_lyrics or "",
            "lyrics_type": "user" if custom_lyrics else "generate",
            "seed": seed,
            "song_section_start": song_section_start,
            "model_type": model,
            "config": {"mode": mode},
        }
        params.update(DEFAULT_SAMPLER)
        if mode in ("continuation", "precede", "inpaint"):
            if song_id:
                source = {"source_type": "song", "song_id": song_id}
            elif audio_path:
                source = {"source_type": "file", "path": audio_path}
            else:
                raise ValueError(
                    f"{mode} needs audio_conditioning_song_id or "
                    "audio_conditioning_path"
                )
            params["config"].update({
                "source": source,
                "context_length": context_length,
            })
        params.update({k: v for k, v in overrides.items() if v is not None})
        return params

    def create_complete_song(self, short_prompt, extend_prompts, outro_prompt, seed=-1, custom_lyrics_short=None, custom_lyrics_extend=None, custom_lyrics_outro=None, num_extensions=1):
        print("Starting the generation of the complete song sequence...")

        print("Generating the short song...")
        short_song_result = self.create_song(short_prompt, seed, custom_lyrics_short)
        if not short_song_result:
            print("Error generating the short song.")
            return None

        last_song_result = short_song_result
        extend_song_results = []

        for i in range(num_extensions):
            if i < len(extend_prompts):
                prompt = extend_prompts[i]
                lyrics = custom_lyrics_extend[i] if custom_lyrics_extend and i < len(custom_lyrics_extend) else None
            else:
                prompt = extend_prompts[-1]
                lyrics = custom_lyrics_extend[-1] if custom_lyrics_extend else None

            print(f"Generating extend song {i + 1}...")
            extend_song_result = self.extend(
                prompt,
                seed,
                audio_conditioning_path=last_song_result[0]['song_path'],
                audio_conditioning_song_id=last_song_result[0]['id'],
                custom_lyrics=lyrics
            )
            if not extend_song_result:
                print(f"Error generating extend song {i + 1}.")
                return None

            extend_song_results.append(extend_song_result)
            last_song_result = extend_song_result

        print("Generating the outro...")
        outro_song_result = self.add_outro(
            outro_prompt,
            seed,
            audio_conditioning_path=last_song_result[0]['song_path'],
            audio_conditioning_song_id=last_song_result[0]['id'],
            custom_lyrics=custom_lyrics_outro
        )
        if not outro_song_result:
            print("Error generating the outro.")
            return None

        print("Complete song sequence generated and processed successfully.")
        return {
            "short_song": short_song_result,
            "extend_songs": extend_song_results,
            "outro_song": outro_song_result
        }

    def create_song(self, prompt, seed=-1, custom_lyrics=None, **kwargs):
        song_result = self.generate_song(prompt, seed, custom_lyrics, **kwargs)
        if not song_result:
            return None
        track_ids = song_result.get('track_ids', [])
        self.all_track_ids.extend(track_ids)
        return self.process_songs(track_ids, "short_songs")

    def extend(self, prompt, seed=-1, audio_conditioning_path=None, audio_conditioning_song_id=None, custom_lyrics=None, **kwargs):
        extend_song_result = self.generate_extend_song(
            prompt, seed, audio_conditioning_path, audio_conditioning_song_id,
            custom_lyrics, **kwargs
        )
        if not extend_song_result:
            return None
        extend_track_ids = extend_song_result.get('track_ids', [])
        self.all_track_ids.extend(extend_track_ids)
        return self.process_songs(extend_track_ids, "extend_songs")

    def add_outro(self, prompt, seed=-1, audio_conditioning_path=None, audio_conditioning_song_id=None, custom_lyrics=None, **kwargs):
        outro_result = self.generate_outro(
            prompt, seed, audio_conditioning_path, audio_conditioning_song_id,
            custom_lyrics, **kwargs
        )
        if not outro_result:
            return None
        outro_track_ids = outro_result.get('track_ids', [])
        self.all_track_ids.extend(outro_track_ids)
        return self.process_songs(outro_track_ids, "outro_songs")

    def generate_song(self, prompt, seed=-1, custom_lyrics=None, num_songs=DEFAULT_NUM_SONGS, model_type=None, **overrides):
        params = self._gen_params(
            prompt, seed, custom_lyrics, model_type=model_type, **overrides
        )
        return self._post_generate(params, num_songs)

    def generate_extend_song(self, prompt, seed, audio_conditioning_path, audio_conditioning_song_id, custom_lyrics=None, num_songs=DEFAULT_NUM_SONGS, model_type=None, context_length=130, **overrides):
        params = self._gen_params(
            prompt,
            seed,
            custom_lyrics,
            mode="continuation",
            song_id=audio_conditioning_song_id,
            audio_path=audio_conditioning_path,
            context_length=context_length,
            song_section_start=0.4,
            model_type=model_type,
            **overrides,
        )
        return self._post_generate(params, num_songs)

    def generate_outro(self, prompt, seed, audio_conditioning_path, audio_conditioning_song_id, custom_lyrics=None, num_songs=DEFAULT_NUM_SONGS, model_type=None, context_length=130, **overrides):
        params = self._gen_params(
            prompt,
            seed,
            custom_lyrics,
            mode="continuation",
            song_id=audio_conditioning_song_id,
            audio_path=audio_conditioning_path,
            context_length=context_length,
            song_section_start=0.9,
            model_type=model_type,
            **overrides,
        )
        return self._post_generate(params, num_songs)

    # -------------------------------------------------------------- downloads

    def process_songs(self, track_ids, folder):
        """Wait until the generated songs are ready, then download them."""
        print(f"Processing songs in {folder} with track_ids {track_ids}...")
        while True:
            status_result = self.check_song_status(track_ids)
            if status_result is None:
                print(f"Error checking song status for {folder}.")
                return None
            elif status_result.get('all_finished', False):
                songs = []
                for song in status_result['data']['songs']:
                    self.download_song(song['song_path'], song['title'], folder=folder)
                    songs.append(song)
                print(f"All songs in {folder} are ready and downloaded.")
                return songs
            else:
                time.sleep(5)

    def check_song_status(self, song_ids):
        url = f"{self.API_BASE_URL}/songs"
        headers = self.get_headers(True)
        response = self.make_request(
            f"{url}?songIds={','.join(song_ids)}&readOnly=true", "GET", None, headers
        )
        if response:
            data = response.json()
            all_finished = all(song.get('finished') for song in data.get('songs', []))
            return {'all_finished': all_finished, 'data': data}
        else:
            return None

    def download_song(self, song_url, song_title, folder="downloaded_songs"):
        os.makedirs(folder, exist_ok=True)
        file_path = os.path.join(folder, f"{song_title}.mp3")
        try:
            response = requests.get(song_url, timeout=self.timeout)
            response.raise_for_status()
            with open(file_path, 'wb') as file:
                file.write(response.content)
            print(f"Downloaded {song_title} with url {song_url} to {file_path}")
        except requests.exceptions.RequestException as e:
            print(f"Failed to download the song. Error: {e}")
