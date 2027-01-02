"""
Udio Wrapper
Author: Flowese
Version: 0.1.0
Description: Generates songs using the Udio API using textual prompts.

Udio's ``/api/generate-proxy`` endpoint now expects a ``gen_params`` body and
an hCaptcha token when human verification is requested. This wrapper follows
that contract while keeping the original public method signatures.
"""

import inspect
import os
import re
import time

import requests

__all__ = ["UdioWrapper", "HCaptchaSolver", "UdioCaptchaError"]

DEFAULT_MODEL = "udio32-v1.5"
DEFAULT_NUM_SONGS = 2
DEFAULT_TIMEOUT = 30
CAPTCHA_WORDS = ("captcha", "hcaptcha", "h-captcha", "human verification", "verify you are human")
# Known Udio hCaptcha site key; refreshed from the captcha preflight when available.
DEFAULT_HCAPTCHA_SITE_KEY = "2945592b-1928-43a9-8473-7e71d5342e1d"

# Default generation parameters used by Udio's front-end.
DEFAULT_SAMPLER = {
    "prompt_strength": 0.5,
    "clarity_strength": 0.25,
    "lyrics_strength": 0.5,
    "generation_quality": 0.75,
    "bypass_prompt_optimization": False,
}

_SITE_KEY_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)


class UdioCaptchaError(RuntimeError):
    """Raised when an hCaptcha token is required but cannot be obtained."""


def _find_site_key(value):
    """Look for an hCaptcha site key in a JSON payload or HTML/text body."""
    if isinstance(value, dict):
        for key in ("siteKey", "sitekey", "site_key", "hcaptchaSiteKey", "hcaptcha_site_key"):
            hit = _find_site_key(value.get(key))
            if hit:
                return hit
        for item in value.values():
            hit = _find_site_key(item)
            if hit:
                return hit
    elif isinstance(value, list):
        for item in value:
            hit = _find_site_key(item)
            if hit:
                return hit
    elif isinstance(value, str):
        match = re.search(r"data-sitekey\s*=\s*['\"]?", value, re.IGNORECASE)
        if match:
            hit = _SITE_KEY_RE.search(value[match.end():])
            if hit:
                return hit.group(0)
        hit = _SITE_KEY_RE.search(value)
        if hit:
            return hit.group(0)
    return None


class HCaptchaSolver:
    """
    Optional hCaptcha solver using a 2Captcha/CapMonster-compatible task API.

    Provide ``api_key`` and ``endpoint`` (for example
    ``https://api.2captcha.com``), or pass your own callable to
    ``UdioWrapper(captcha_solver=...)`` instead.
    """

    def __init__(self, api_key, endpoint, page_url="https://www.udio.com/create",
                 site_key=None, timeout=120, poll_interval=3, session=None):
        self.api_key = api_key
        self.endpoint = endpoint.rstrip("/")
        self.page_url = page_url
        self.site_key = site_key
        self.timeout = float(timeout)
        self.poll_interval = float(poll_interval)
        self.session = session or requests.Session()

    def solve(self, site_key=None, page_url=None):
        site_key = site_key or self.site_key
        page_url = page_url or self.page_url
        if not site_key:
            raise UdioCaptchaError("Could not determine the Udio hCaptcha site key.")

        task = {
            "type": "HCaptchaTaskProxyless",
            "websiteURL": page_url,
            "websiteKey": site_key,
        }
        created = self.session.post(
            f"{self.endpoint}/createTask",
            json={"clientKey": self.api_key, "task": task},
            timeout=30,
        ).json()
        if created.get("errorId", 0) != 0 or not created.get("taskId"):
            raise UdioCaptchaError(f"Solver createTask failed: {created}")

        task_id = created["taskId"]
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            time.sleep(self.poll_interval)
            result = self.session.post(
                f"{self.endpoint}/getTaskResult",
                json={"clientKey": self.api_key, "taskId": task_id},
                timeout=30,
            ).json()
            if result.get("errorId", 0) != 0:
                raise UdioCaptchaError(f"Solver getTaskResult failed: {result}")
            if result.get("status") == "ready":
                solution = result.get("solution") or {}
                token = solution.get("gRecaptchaResponse") or solution.get("token")
                if isinstance(token, str) and token.strip():
                    return token.strip()
                raise UdioCaptchaError(f"Solver returned no token: {result}")
        raise UdioCaptchaError("Timed out waiting for an hCaptcha solution.")


class UdioWrapper:
    API_BASE_URL = "https://www.udio.com/api"
    WEB_BASE_URL = "https://www.udio.com"

    def __init__(self, auth_token=None, captcha_token=None, captcha_solver=None,
                 captcha_api_key=None, captcha_endpoint=None, hcaptcha_site_key=None,
                 model_type=DEFAULT_MODEL, timeout=DEFAULT_TIMEOUT, verify_captcha=True,
                 sampler_defaults=None):
        """
        :param auth_token: ``sb-api-auth-token`` cookie value, or a full cookie
            string. Falls back to ``UDIO_AUTH_TOKEN`` when omitted.
        :param captcha_token: a pre-solved hCaptcha token; falls back to
            ``UDIO_CAPTCHA_TOKEN``.
        :param captcha_solver: callable ``() -> str`` returning a fresh token,
            or an :class:`HCaptchaSolver` instance. Used when Udio requests a
            token and to refresh once after a rejected generation.
        :param captcha_api_key: solver API key for the built-in task API solver
            (used with ``captcha_endpoint``).
        :param captcha_endpoint: task API base URL, e.g.
            ``https://api.2captcha.com``.
        :param hcaptcha_site_key: optional site key override.
        :param model_type: Udio model, default ``udio32-v1.5``.
        :param timeout: per-request timeout in seconds.
        :param verify_captcha: call ``GET /api/generate-proxy/captcha`` before
            generating. Set ``False`` to skip the preflight check.
        :param sampler_defaults: optional overrides for generation parameters.
        """
        self.auth_token = auth_token or os.environ.get("UDIO_AUTH_TOKEN", "")
        self.captcha_token = captcha_token or os.environ.get("UDIO_CAPTCHA_TOKEN")
        self.hcaptcha_site_key = (
            hcaptcha_site_key
            or os.environ.get("UDIO_HCAPTCHA_SITEKEY")
            or DEFAULT_HCAPTCHA_SITE_KEY
        )
        self.model_type = model_type
        self.timeout = timeout
        self.verify_captcha = verify_captcha
        self.sampler_defaults = dict(DEFAULT_SAMPLER)
        if sampler_defaults:
            self.sampler_defaults.update(sampler_defaults)
        self.all_track_ids = []
        self.last_error = None

        captcha_api_key = captcha_api_key or os.environ.get("UDIO_CAPTCHA_API_KEY")
        captcha_endpoint = captcha_endpoint or os.environ.get("UDIO_CAPTCHA_ENDPOINT")
        if isinstance(captcha_solver, HCaptchaSolver):
            self.captcha_solver = captcha_solver
        elif callable(captcha_solver):
            self.captcha_solver = captcha_solver
        elif captcha_api_key and captcha_endpoint:
            self.captcha_solver = HCaptchaSolver(
                api_key=captcha_api_key,
                endpoint=captcha_endpoint,
                page_url=f"{self.WEB_BASE_URL}/create",
                site_key=self.hcaptcha_site_key,
            )
        else:
            self.captcha_solver = None

    # ------------------------------------------------------------------ HTTP

    def _cookie_header(self):
        cleaned = str(self.auth_token or "").strip().strip(";").strip()
        if not cleaned:
            raise ValueError("auth_token must not be empty.")
        if "=" in cleaned:
            return "; ".join(part.strip() for part in cleaned.split(";") if part.strip())
        return f"sb-api-auth-token={cleaned}"

    def get_headers(self, get_request=False):
        headers = {
            "Accept": "application/json, text/plain, */*" if get_request else "application/json",
            "Content-Type": "application/json",
            "Cookie": self._cookie_header(),
            "Origin": self.WEB_BASE_URL,
            "Referer": f"{self.WEB_BASE_URL}/create",
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
        }
        if not get_request:
            headers.update({
                "sec-ch-ua": '"Google Chrome";v="123", "Not:A-Brand";v="8", "Chromium";v="123"',
                "sec-ch-ua-mobile": "?0",
                "sec-ch-ua-platform": '"macOS"',
            })
        return headers

    def make_request(self, url, method, data=None, headers=None):
        self.last_error = None
        try:
            if method.upper() == "POST":
                response = requests.post(url, headers=headers, json=data, timeout=self.timeout)
            else:
                response = requests.get(url, headers=headers, timeout=self.timeout)
            response.raise_for_status()
            return response
        except requests.exceptions.HTTPError as exc:
            response = getattr(exc, "response", None)
            status = getattr(response, "status_code", "?")
            body = str(getattr(response, "text", "") or "").strip()[:400]
            self.last_error = {"status": status, "body": body}
            print(f"Error making {method} request to {url}: {status} {exc}")
            if body:
                print(f"Server said: {body}")
            if self._error_needs_captcha():
                print("Hint: Udio requires hCaptcha verification. Pass captcha_token=..., "
                      "captcha_solver=..., or captcha_api_key=+captcha_endpoint=... to UdioWrapper.")
            return None
        except requests.exceptions.RequestException as exc:
            print(f"Error making {method} request to {url}: {exc}")
            return None

    def _error_needs_captcha(self):
        """True when the last HTTP failure is a 500 or mentions human verification."""
        if not self.last_error:
            return False
        body = str(self.last_error.get("body", "")).lower()
        return self.last_error.get("status") == 500 or any(word in body for word in CAPTCHA_WORDS)

    # --------------------------------------------------------------- captcha

    def requires_captcha(self):
        """Return True when Udio currently requires an hCaptcha token."""
        response = self.make_request(
            f"{self.API_BASE_URL}/generate-proxy/captcha",
            "GET", None, self.get_headers(True),
        )
        if response is None:
            return False
        try:
            payload = response.json()
        except ValueError:
            payload = str(getattr(response, "text", "") or "")
        site_key = _find_site_key(payload)
        if site_key:
            self.hcaptcha_site_key = site_key
        if isinstance(payload, dict):
            for key in ("required", "captchaRequired", "requiresCaptcha"):
                if key in payload:
                    return bool(payload[key])
        return False

    def _obtain_captcha_token(self, refresh=False):
        if not refresh and self.captcha_token:
            return self.captcha_token
        if self.captcha_solver is None:
            return None
        page_url = f"{self.WEB_BASE_URL}/create"
        if callable(self.captcha_solver):
            try:
                params = inspect.signature(self.captcha_solver).parameters
                accepts_args = any(
                    p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD,
                               inspect.Parameter.VAR_POSITIONAL)
                    for p in params.values()
                )
            except (TypeError, ValueError):
                accepts_args = False
            token = (self.captcha_solver(self.hcaptcha_site_key, page_url)
                     if accepts_args else self.captcha_solver())
        else:
            token = self.captcha_solver.solve(
                site_key=self.hcaptcha_site_key,
                page_url=page_url,
            )
        if not isinstance(token, str) or not token.strip():
            raise UdioCaptchaError("Captcha solver did not return a token.")
        self.captcha_token = token.strip()
        return self.captcha_token

    def _post_generate(self, gen_params, num_songs=DEFAULT_NUM_SONGS):
        payload = {"gen_params": gen_params, "num_songs": num_songs}
        needs_token = self.requires_captcha() if self.verify_captcha else True
        if needs_token:
            try:
                token = self._obtain_captcha_token()
            except UdioCaptchaError as exc:
                print(f"Error: {exc}")
                return None
            if token:
                payload["captchaToken"] = token
            elif self.verify_captcha:
                print("Error: Udio requires an hCaptcha token. Pass captcha_token=..., "
                      "captcha_solver=..., or captcha_api_key=+captcha_endpoint=... to UdioWrapper.")
                return None

        url = f"{self.API_BASE_URL}/generate-proxy"
        response = self.make_request(url, "POST", payload, self.get_headers())
        if response is not None or self.captcha_solver is None or not self._error_needs_captcha():
            return response.json() if response else None

        # A stale token can trigger a 500; solve once more and retry a single time.
        try:
            token = self._obtain_captcha_token(refresh=True)
        except UdioCaptchaError as exc:
            print(f"Error auto-solving hCaptcha: {exc}")
            return None
        if token:
            payload["captchaToken"] = token
            response = self.make_request(url, "POST", payload, self.get_headers())
            if response:
                return response.json()
        return None

    # ------------------------------------------------------------- generation

    def _gen_params(self, prompt, seed=-1, custom_lyrics=None, mode="regular",
                    audio_conditioning_path=None, audio_conditioning_song_id=None,
                    song_section_start=None, model_type=None, **overrides):
        model = model_type or self.model_type
        if mode in ("continuation", "precede") and "130" in model:
            print(f"{model} cannot continue a song; using {DEFAULT_MODEL} instead.")
            model = DEFAULT_MODEL

        if custom_lyrics is None:
            lyrics_type = "generate"
        elif custom_lyrics == "":
            lyrics_type = "instrumental"
        else:
            lyrics_type = "user"

        if song_section_start is None:
            song_section_start = 0 if mode == "regular" else 0.4

        params = {
            "prompt": prompt,
            "lyrics": custom_lyrics or "",
            "lyrics_type": lyrics_type,
            "seed": seed,
            "song_section_start": song_section_start,
            "model_type": model,
            "config": {"mode": mode},
        }
        params.update(self.sampler_defaults)

        if mode in ("continuation", "precede", "inpaint"):
            if audio_conditioning_song_id:
                source = {"source_type": "song", "song_id": audio_conditioning_song_id}
                if audio_conditioning_path:
                    source["song_path"] = audio_conditioning_path
            elif audio_conditioning_path:
                source = {"source_type": "file", "path": audio_conditioning_path}
            else:
                raise ValueError(
                    f"{mode} requires audio_conditioning_song_id or audio_conditioning_path."
                )
            params["config"].update({"source": source, "context_length": 130})

        params.update({key: value for key, value in overrides.items() if value is not None})
        return params

    def create_complete_song(self, short_prompt, extend_prompts, outro_prompt, seed=-1,
                             custom_lyrics_short=None, custom_lyrics_extend=None,
                             custom_lyrics_outro=None, num_extensions=1):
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
                lyrics = (custom_lyrics_extend[i]
                          if custom_lyrics_extend and i < len(custom_lyrics_extend) else None)
            else:
                prompt = extend_prompts[-1]
                lyrics = custom_lyrics_extend[-1] if custom_lyrics_extend else None

            print(f"Generating extend song {i + 1}...")
            extend_song_result = self.extend(
                prompt,
                seed,
                audio_conditioning_path=last_song_result[0]["song_path"],
                audio_conditioning_song_id=last_song_result[0]["id"],
                custom_lyrics=lyrics,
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
            audio_conditioning_path=last_song_result[0]["song_path"],
            audio_conditioning_song_id=last_song_result[0]["id"],
            custom_lyrics=custom_lyrics_outro,
        )
        if not outro_song_result:
            print("Error generating the outro.")
            return None

        print("Complete song sequence generated and processed successfully.")
        return {
            "short_song": short_song_result,
            "extend_songs": extend_song_results,
            "outro_song": outro_song_result,
        }

    def create_song(self, prompt, seed=-1, custom_lyrics=None, num_songs=DEFAULT_NUM_SONGS, **overrides):
        song_result = self.generate_song(prompt, seed, custom_lyrics, num_songs=num_songs, **overrides)
        if not song_result:
            return None
        track_ids = song_result.get("track_ids", [])
        self.all_track_ids.extend(track_ids)
        return self.process_songs(track_ids, "short_songs")

    def extend(self, prompt, seed=-1, audio_conditioning_path=None,
               audio_conditioning_song_id=None, custom_lyrics=None,
               num_songs=DEFAULT_NUM_SONGS, **overrides):
        extend_song_result = self.generate_extend_song(
            prompt, seed, audio_conditioning_path, audio_conditioning_song_id,
            custom_lyrics, num_songs=num_songs, **overrides,
        )
        if not extend_song_result:
            return None
        extend_track_ids = extend_song_result.get("track_ids", [])
        self.all_track_ids.extend(extend_track_ids)
        return self.process_songs(extend_track_ids, "extend_songs")

    def add_outro(self, prompt, seed=-1, audio_conditioning_path=None,
                  audio_conditioning_song_id=None, custom_lyrics=None,
                  num_songs=DEFAULT_NUM_SONGS, **overrides):
        outro_result = self.generate_outro(
            prompt, seed, audio_conditioning_path, audio_conditioning_song_id,
            custom_lyrics, num_songs=num_songs, **overrides,
        )
        if not outro_result:
            return None
        outro_track_ids = outro_result.get("track_ids", [])
        self.all_track_ids.extend(outro_track_ids)
        return self.process_songs(outro_track_ids, "outro_songs")

    def generate_song(self, prompt, seed=-1, custom_lyrics=None,
                      num_songs=DEFAULT_NUM_SONGS, **overrides):
        params = self._gen_params(prompt, seed, custom_lyrics, **overrides)
        return self._post_generate(params, num_songs)

    def generate_extend_song(self, prompt, seed, audio_conditioning_path,
                             audio_conditioning_song_id, custom_lyrics=None,
                             num_songs=DEFAULT_NUM_SONGS, **overrides):
        params = self._gen_params(
            prompt, seed, custom_lyrics, mode="continuation",
            audio_conditioning_path=audio_conditioning_path,
            audio_conditioning_song_id=audio_conditioning_song_id,
            **overrides,
        )
        return self._post_generate(params, num_songs)

    def generate_outro(self, prompt, seed, audio_conditioning_path,
                       audio_conditioning_song_id, custom_lyrics=None,
                       num_songs=DEFAULT_NUM_SONGS, **overrides):
        params = self._gen_params(
            prompt, seed, custom_lyrics, mode="continuation",
            audio_conditioning_path=audio_conditioning_path,
            audio_conditioning_song_id=audio_conditioning_song_id,
            song_section_start=0.9,
            **overrides,
        )
        return self._post_generate(params, num_songs)

    # -------------------------------------------------------------- downloads

    def process_songs(self, track_ids, folder):
        """Function to process generated songs, wait until they are ready, and download them."""
        print(f"Processing songs in {folder} with track_ids {track_ids}...")
        while True:
            status_result = self.check_song_status(track_ids)
            if status_result is None:
                print(f"Error checking song status for {folder}.")
                return None
            elif status_result.get("all_finished", False):
                songs = []
                for song in status_result["data"]["songs"]:
                    self.download_song(song["song_path"], song["title"], folder=folder)
                    songs.append(song)
                print(f"All songs in {folder} are ready and downloaded.")
                return songs
            else:
                time.sleep(5)

    def check_song_status(self, song_ids):
        url = f"{self.API_BASE_URL}/songs?songIds={','.join(song_ids)}"
        response = self.make_request(url, "GET", None, self.get_headers(True))
        if response:
            data = response.json()
            songs = data.get("songs", [])
            all_finished = bool(songs) and all(song.get("finished") for song in songs)
            return {"all_finished": all_finished, "data": data}
        return None

    @staticmethod
    def _sanitize_filename(name):
        cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(name or "")).strip(" ._")
        return cleaned[:120] or "udio_track"

    def download_song(self, song_url, song_title, folder="downloaded_songs"):
        os.makedirs(folder, exist_ok=True)
        file_path = os.path.join(folder, f"{self._sanitize_filename(song_title)}.mp3")
        try:
            response = requests.get(song_url, timeout=self.timeout)
            response.raise_for_status()
            with open(file_path, "wb") as file:
                file.write(response.content)
            print(f"Downloaded {song_title} with url {song_url} to {file_path}")
        except requests.exceptions.RequestException as e:
            print(f"Failed to download the song. Error: {e}")
