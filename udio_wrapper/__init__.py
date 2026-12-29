"""
Udio Wrapper
Author: Flowese
Version: 0.0.4
Date: 2024-04-15
Description: Generates songs using the Udio API using textual prompts.
"""

import os
import re
import time
import requests

__all__ = ["UdioWrapper", "HCaptchaSolver", "UdioCaptchaError"]

SITEKEY_RE = re.compile(r"\b([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})\b")
HTML_SITEKEY_RE = re.compile(
    r'(?:data-sitekey|site[Kk]ey|hcaptcha[_-]?site[_-]?key)\s*[:=]\s*["\']'
    r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})[\"']",
    re.IGNORECASE,
)
CAPTCHA_WORDS = ("captcha", "hcaptcha", "h-captcha", "human verification", "verify you are human", "captchatoken")


class UdioCaptchaError(RuntimeError):
    """Raised when hCaptcha resolution fails or is misconfigured."""


def _extract_sitekey(payload):
    if not payload:
        return None
    if isinstance(payload, dict):
        for k in ("siteKey", "sitekey", "site_key", "hcaptchaSiteKey", "hcaptcha_site_key"):
            if isinstance(payload.get(k), str) and SITEKEY_RE.search(payload[k]):
                return SITEKEY_RE.search(payload[k]).group(1)
        for v in payload.values():
            if isinstance(v, (dict, list, str)):
                found = _extract_sitekey(v)
                if found:
                    return found
    elif isinstance(payload, list):
        for item in payload:
            found = _extract_sitekey(item)
            if found:
                return found
    elif isinstance(payload, str):
        m = HTML_SITEKEY_RE.search(payload)
        return m.group(1) if m else None
    return None


def _needs_captcha(response):
    if response is None:
        return False
    try:
        text = str(response.json()).lower()
    except ValueError:
        text = (response.text or "").lower()
    return any(w in text for w in CAPTCHA_WORDS)


class HCaptchaSolver:
    """
    Pluggable hCaptcha solver supporting custom callbacks and task-based
    solving endpoints configured via `solve_endpoint` + `api_key`.
    """

    def __init__(self, api_key=None, site_key=None, page_url=None, solve_endpoint=None,
                 user_agent=None, callback=None, timeout=120.0, poll_interval=3.0, session=None):
        self.callback = callback
        self.api_key = api_key or os.environ.get("UDIO_CAPTCHA_API_KEY")
        self.site_key = site_key or os.environ.get("UDIO_HCAPTCHA_SITEKEY")
        self.page_url = page_url or ""
        endpoint = solve_endpoint or os.environ.get("UDIO_CAPTCHA_ENDPOINT") or ""
        self.solve_endpoint = endpoint.rstrip("/") if endpoint else None
        self.user_agent = user_agent
        self.timeout = float(timeout)
        self.poll_interval = float(poll_interval)
        self.session = session or requests.Session()

    @property
    def is_configured(self):
        return bool(self.callback is not None or (self.solve_endpoint and self.api_key))

    def solve(self, site_key=None, page_url=None):
        sk = site_key or self.site_key
        url = page_url or self.page_url
        if self.callback is not None:
            tok = self.callback(sk or "", url)
            if not tok or not isinstance(tok, str):
                raise UdioCaptchaError("Custom captcha_solver callback returned an empty token.")
            return tok.strip()
        if not self.solve_endpoint or not self.api_key:
            raise UdioCaptchaError("hCaptcha solver requires a callback or solve_endpoint + api_key.")
        if not sk:
            raise UdioCaptchaError("Could not determine Udio hCaptcha sitekey.")
        return self._solve_task_api(sk, url)

    def _solve_task_api(self, site_key, page_url):
        task = {"type": "HCaptchaTaskProxyless", "websiteURL": page_url, "websiteKey": site_key}
        if self.user_agent:
            task["userAgent"] = self.user_agent
        try:
            created = self.session.post(
                f"{self.solve_endpoint}/createTask",
                json={"clientKey": self.api_key, "task": task},
                timeout=30,
            ).json()
        except (requests.exceptions.RequestException, ValueError) as exc:
            raise UdioCaptchaError(f"Solver createTask failed: {exc}") from exc
        if created.get("errorId", 0) != 0 or not created.get("taskId"):
            raise UdioCaptchaError(f"Solver createTask error: {created}")
        task_id, deadline = created["taskId"], time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            time.sleep(self.poll_interval)
            try:
                res = self.session.post(
                    f"{self.solve_endpoint}/getTaskResult",
                    json={"clientKey": self.api_key, "taskId": task_id},
                    timeout=30,
                ).json()
            except (requests.exceptions.RequestException, ValueError) as exc:
                raise UdioCaptchaError(f"Solver getTaskResult failed: {exc}") from exc
            if res.get("errorId", 0) != 0:
                raise UdioCaptchaError(f"Solver error: {res}")
            if res.get("status") == "ready":
                sol = res.get("solution") or {}
                tok = sol.get("gRecaptchaResponse") or sol.get("token") or sol.get("text")
                if isinstance(tok, str) and tok:
                    return tok
                raise UdioCaptchaError(f"Solver missing token: {res}")
        raise UdioCaptchaError("Timed out waiting for hCaptcha token.")


class UdioWrapper:
    API_BASE_URL = "https://www.udio.com/api"
    DEFAULT_USER_AGENT = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )

    def __init__(self, auth_token, captcha_token=None, captcha_solver=None,
                 captcha_api_key=None, captcha_endpoint=None, hcaptcha_site_key=None,
                 model_type="udio32-v1.5", request_timeout=30.0, max_retries=2,
                 use_legacy_payload=False):
        self.auth_token = auth_token
        self.all_track_ids = []
        self.captcha_token = captcha_token or os.environ.get("UDIO_CAPTCHA_TOKEN")
        self.hcaptcha_site_key = hcaptcha_site_key or os.environ.get("UDIO_HCAPTCHA_SITEKEY")
        self.model_type = model_type
        self.request_timeout = request_timeout
        self.max_retries = max(0, int(max_retries))
        self.use_legacy_payload = use_legacy_payload
        self.user_agent = self.DEFAULT_USER_AGENT
        self.session = requests.Session()

        if isinstance(captcha_solver, HCaptchaSolver):
            self.solver = captcha_solver
        elif callable(captcha_solver):
            self.solver = HCaptchaSolver(
                site_key=self.hcaptcha_site_key, page_url=self.web_base_url,
                user_agent=self.user_agent, callback=captcha_solver, session=self.session
            )
        else:
            self.solver = HCaptchaSolver(
                api_key=captcha_api_key, site_key=self.hcaptcha_site_key,
                page_url=self.web_base_url, solve_endpoint=captcha_endpoint,
                user_agent=self.user_agent, session=self.session
            )

    @property
    def web_base_url(self):
        return self.API_BASE_URL.rsplit("/api", 1)[0]

    @staticmethod
    def _format_cookie_header(auth_token):
        if isinstance(auth_token, dict):
            return "; ".join(f"{str(k).strip()}={str(v).strip()}" for k, v in auth_token.items() if str(k).strip())
        cleaned = str(auth_token or "").strip().strip(";").strip()
        if not cleaned:
            raise ValueError("auth_token must not be empty.")
        if cleaned.startswith("sb-") or "; " in cleaned or "sb-api-auth-token" in cleaned:
            return "; ".join(p.strip() for p in cleaned.split(";") if p.strip())
        return f"sb-api-auth-token={cleaned}"

    def get_headers(self, get_request=False):
        headers = {
            "Accept": "application/json, text/plain, */*" if get_request else "application/json",
            "Cookie": self._format_cookie_header(self.auth_token),
            "Origin": self.web_base_url,
            "Referer": f"{self.web_base_url}/create",
            "User-Agent": self.user_agent,
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
        }
        if not get_request:
            headers.update({
                "Content-Type": "application/json",
                "sec-ch-ua": '"Google Chrome";v="131", "Not_A Brand";v="24", "Chromium";v="131"',
                "sec-ch-ua-mobile": "?0",
                "sec-ch-ua-platform": '"macOS"',
            })
        return headers

    def _cache_sitekey(self, sitekey):
        self.hcaptcha_site_key = sitekey
        if self.solver and not self.solver.site_key:
            self.solver.site_key = sitekey

    def _check_captcha_requirement(self):
        try:
            resp = self.session.get(
                f"{self.API_BASE_URL}/generate-proxy/captcha",
                headers=self.get_headers(True), timeout=self.request_timeout
            )
        except requests.exceptions.RequestException:
            return False, self.hcaptcha_site_key
        if resp.status_code != 200:
            return False, self.hcaptcha_site_key
        try:
            payload = resp.json()
        except ValueError:
            sk = _extract_sitekey(resp.text)
            if sk:
                self._cache_sitekey(sk)
            return False, self.hcaptcha_site_key
        sk = _extract_sitekey(payload)
        if sk:
            self._cache_sitekey(sk)
        req = payload if isinstance(payload, bool) else False
        if isinstance(payload, dict):
            for k in ("required", "captchaRequired", "captcha_required", "requiresCaptcha"):
                if k in payload:
                    req = bool(payload[k])
                    break
        return req, self.hcaptcha_site_key

    def resolve_captcha_token(self, force_refresh=False, failed_response=None):
        if self.captcha_token and not force_refresh:
            return self.captcha_token
        if not self.solver or not self.solver.is_configured:
            return None
        sk = self.hcaptcha_site_key
        if not sk and failed_response is not None:
            try:
                sk = _extract_sitekey(failed_response.json())
            except ValueError:
                sk = _extract_sitekey(failed_response.text)
            if sk:
                self._cache_sitekey(sk)
        if not sk:
            _, sk = self._check_captcha_requirement()
        if not sk:
            try:
                page = self.session.get(f"{self.web_base_url}/create", headers=self.get_headers(True), timeout=self.request_timeout)
                sk = _extract_sitekey(page.text)
                if sk:
                    self._cache_sitekey(sk)
            except requests.exceptions.RequestException:
                pass
        return self.solver.solve(site_key=sk, page_url=self.web_base_url)

    def make_request(self, url, method, data=None, headers=None):
        is_gen = url.rstrip("/").endswith("/generate-proxy") and method.upper() == "POST"
        payload = dict(data) if isinstance(data, dict) else data
        req_headers = headers if headers is not None else self.get_headers(method.upper() == "GET")

        if is_gen and isinstance(payload, dict) and "captchaToken" not in payload:
            if self.captcha_token:
                payload["captchaToken"] = self.captcha_token
            elif self.solver.is_configured and self._check_captcha_requirement()[0]:
                try:
                    tok = self.resolve_captcha_token(force_refresh=True)
                    if tok:
                        payload["captchaToken"] = tok
                except UdioCaptchaError as err:
                    print(f"Warning: proactive hCaptcha solve failed: {err}")

        captcha_attempted = bool(isinstance(payload, dict) and payload.get("captchaToken"))
        captcha_refreshed, attempt = False, 0

        while attempt <= self.max_retries:
            response = None
            try:
                if method.upper() == "POST":
                    response = self.session.post(url, headers=req_headers, json=payload, timeout=self.request_timeout)
                else:
                    response = self.session.get(url, headers=req_headers, timeout=self.request_timeout)
                if response.ok:
                    return response

                if is_gen and isinstance(payload, dict) and not captcha_refreshed and self.solver.is_configured:
                    if _needs_captcha(response) or (response.status_code == 500 and not captcha_attempted):
                        self.captcha_token = None
                        try:
                            fresh = self.resolve_captcha_token(force_refresh=True, failed_response=response)
                            if fresh:
                                payload["captchaToken"] = fresh
                                captcha_attempted = captcha_refreshed = True
                                continue
                        except UdioCaptchaError as err:
                            print(f"Error auto-solving hCaptcha for {url}: {err}")

                if response.status_code in (500, 502, 503, 504) and attempt < self.max_retries:
                    time.sleep(min(2 ** attempt, 8))
                    attempt += 1
                    continue

                response.raise_for_status()
                return response
            except requests.exceptions.HTTPError as e:
                resp = e.response if e.response is not None else response
                detail = (resp.text or "").strip()[:300] if resp is not None else ""
                hint = " | Hint: Configure captcha_solver, captcha_endpoint + captcha_api_key, or captcha_token." if (
                    is_gen and not (self.captcha_token or self.solver.is_configured)
                ) else ""
                print(f"Error making {method} request to {url}: {e}" + (f" | Response: {detail}" if detail else "") + hint)
                return None
            except requests.exceptions.RequestException as e:
                if attempt < self.max_retries:
                    time.sleep(min(2 ** attempt, 8))
                    attempt += 1
                    continue
                print(f"Error making {method} request to {url}: {e}")
                return None
        return None

    def _build_generate_payload(self, prompt, seed=-1, custom_lyrics=None, mode="regular",
                                audio_conditioning_path=None, audio_conditioning_song_id=None,
                                song_section_start=None, captcha_token=None):
        if self.use_legacy_payload:
            opts = {"seed": seed}
            if mode != "regular":
                opts.update({"audio_conditioning_path": audio_conditioning_path,
                             "audio_conditioning_song_id": audio_conditioning_song_id,
                             "audio_conditioning_type": "continuation"})
                if song_section_start is not None:
                    opts["crop_start_time"] = song_section_start
            data = {"prompt": prompt, "samplerOptions": opts}
            if custom_lyrics is not None:
                data["lyricInput"] = custom_lyrics
            if captcha_token:
                data["captchaToken"] = captcha_token
            return data

        lyrics_type = "generate" if custom_lyrics is None else ("instrumental" if custom_lyrics == "" else "user")
        config = {"mode": mode}
        if mode in ("continuation", "precede"):
            src = {"source_type": "song", "song_id": audio_conditioning_song_id}
            if audio_conditioning_path:
                src["song_path"] = audio_conditioning_path
            config.update({"context_length": 130, "source": src})

        sec_start = (0 if mode == "regular" else 0.4) if song_section_start is None else song_section_start
        body = {"gen_params": {
            "prompt": prompt, "lyrics": custom_lyrics or "", "lyrics_type": lyrics_type,
            "bypass_prompt_optimization": False, "seed": seed, "song_section_start": sec_start,
            "prompt_strength": 0.5, "clarity_strength": 0.25, "lyrics_strength": 0.5,
            "generation_quality": 0.75, "negative_prompt": "", "model_type": self.model_type, "config": config,
        }}
        if captcha_token:
            body["captchaToken"] = captcha_token
        return body

    @staticmethod
    def _extract_track_ids(result):
        if not isinstance(result, dict):
            return []
        if isinstance(result.get("track_ids"), list):
            return [str(t) for t in result["track_ids"] if t]
        data = result.get("data")
        if isinstance(data, str) and data:
            return [t.strip() for t in data.split(",") if t.strip()]
        if isinstance(data, dict) and isinstance(data.get("track_ids"), list):
            return [str(t) for t in data["track_ids"] if t]
        return []

    def create_complete_song(self, short_prompt, extend_prompts, outro_prompt, seed=-1,
                             custom_lyrics_short=None, custom_lyrics_extend=None, custom_lyrics_outro=None, num_extensions=1):
        short_res = self.create_song(short_prompt, seed, custom_lyrics_short)
        if not short_res:
            return None
        last_res, ext_results = short_res, []
        for i in range(num_extensions):
            prompt = extend_prompts[i] if (extend_prompts and i < len(extend_prompts)) else (extend_prompts[-1] if extend_prompts else short_prompt)
            lyrics = (custom_lyrics_extend[i] if i < len(custom_lyrics_extend) else custom_lyrics_extend[-1]) if custom_lyrics_extend else None
            ext_res = self.extend(prompt, seed, last_res[0]["song_path"], last_res[0]["id"], custom_lyrics=lyrics)
            if not ext_res:
                return None
            ext_results.append(ext_res)
            last_res = ext_res
        outro_res = self.add_outro(outro_prompt, seed, last_res[0]["song_path"], last_res[0]["id"], custom_lyrics=custom_lyrics_outro)
        if not outro_res:
            return None
        return {"short_song": short_res, "extend_songs": ext_results, "outro_song": outro_res}

    def create_song(self, prompt, seed=-1, custom_lyrics=None, captcha_token=None):
        tids = self._extract_track_ids(self.generate_song(prompt, seed, custom_lyrics, captcha_token=captcha_token) or {})
        if not tids:
            return None
        self.all_track_ids.extend(tids)
        return self.process_songs(tids, "short_songs")

    def extend(self, prompt, seed=-1, audio_conditioning_path=None, audio_conditioning_song_id=None, custom_lyrics=None, captcha_token=None):
        res = self.generate_extend_song(prompt, seed, audio_conditioning_path, audio_conditioning_song_id, custom_lyrics, captcha_token=captcha_token)
        tids = self._extract_track_ids(res or {})
        if not tids:
            return None
        self.all_track_ids.extend(tids)
        return self.process_songs(tids, "extend_songs")

    def add_outro(self, prompt, seed=-1, audio_conditioning_path=None, audio_conditioning_song_id=None, custom_lyrics=None, captcha_token=None):
        res = self.generate_outro(prompt, seed, audio_conditioning_path, audio_conditioning_song_id, custom_lyrics, captcha_token=captcha_token)
        tids = self._extract_track_ids(res or {})
        if not tids:
            return None
        self.all_track_ids.extend(tids)
        return self.process_songs(tids, "outro_songs")

    def generate_song(self, prompt, seed=-1, custom_lyrics=None, captcha_token=None):
        data = self._build_generate_payload(prompt, seed, custom_lyrics, mode="regular", captcha_token=captcha_token)
        resp = self.make_request(f"{self.API_BASE_URL}/generate-proxy", "POST", data, self.get_headers())
        return resp.json() if resp else None

    def generate_extend_song(self, prompt, seed=-1, audio_conditioning_path=None, audio_conditioning_song_id=None, custom_lyrics=None, captcha_token=None):
        data = self._build_generate_payload(prompt, seed, custom_lyrics, "continuation", audio_conditioning_path, audio_conditioning_song_id, captcha_token=captcha_token)
        resp = self.make_request(f"{self.API_BASE_URL}/generate-proxy", "POST", data, self.get_headers())
        return resp.json() if resp else None

    def generate_outro(self, prompt, seed=-1, audio_conditioning_path=None, audio_conditioning_song_id=None, custom_lyrics=None, captcha_token=None):
        data = self._build_generate_payload(prompt, seed, custom_lyrics, "continuation", audio_conditioning_path, audio_conditioning_song_id, 0.9, captcha_token=captcha_token)
        resp = self.make_request(f"{self.API_BASE_URL}/generate-proxy", "POST", data, self.get_headers())
        return resp.json() if resp else None

    def process_songs(self, track_ids, folder, poll_interval=5, max_wait_seconds=600):
        deadline = time.monotonic() + max_wait_seconds
        while True:
            status_result = self.check_song_status(track_ids)
            if status_result is None or status_result.get("failed_songs"):
                return None
            if status_result.get("all_finished", False):
                songs = []
                for song in status_result["data"].get("songs", []):
                    if song.get("song_path"):
                        self.download_song(song["song_path"], song.get("title") or song.get("id") or "untitled", folder=folder, song_id=song.get("id"))
                    songs.append(song)
                return songs
            if time.monotonic() >= deadline:
                return None
            time.sleep(poll_interval)

    def check_song_status(self, song_ids):
        resp = self.make_request(f"{self.API_BASE_URL}/songs?songIds={','.join(song_ids)}", "GET", None, self.get_headers(True))
        if resp:
            data = resp.json()
            songs = data.get("songs", [])
            failed = [s.get("id") for s in songs if s.get("error_type") or s.get("error_detail") or s.get("error_code")]
            return {"all_finished": bool(songs) and all(s.get("finished") for s in songs), "failed_songs": failed, "data": data}
        return None

    @staticmethod
    def _sanitize_filename(name, fallback="udio_track"):
        s = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(name or "")).strip(" ._")
        return s[:120] if s else fallback

    def download_song(self, song_url, song_title, folder="downloaded_songs", song_id=None):
        os.makedirs(folder, exist_ok=True)
        file_path = os.path.join(folder, f"{self._sanitize_filename(song_title, str(song_id or 'udio_track'))}.mp3")
        try:
            resp = self.session.get(song_url, timeout=self.request_timeout)
            resp.raise_for_status()
            with open(file_path, "wb") as f:
                f.write(resp.content)
        except requests.exceptions.RequestException as e:
            print(f"Failed to download the song. Error: {e}")
