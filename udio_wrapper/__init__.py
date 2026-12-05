"""
Udio Wrapper
Author: Flowese
Version: 0.0.3
Date: 2024-04-15
Description: Generates songs using the Udio API using textual prompts.
"""

import requests
import os
import time

class UdioWrapper:
    API_BASE_URL = "https://www.udio.com/api"

    def __init__(self, auth_token, captcha_token=None, captcha_token_provider=None):
        self.auth_token = auth_token
        # Udio's /api/generate-proxy endpoint is protected by hCaptcha: calls
        # without a valid token are rejected with a 500 error (issue #7).
        # ``captcha_token`` is a single-use hCaptcha token obtained beforehand;
        # ``captcha_token_provider`` is a zero-argument callable returning a
        # fresh token on demand (e.g. backed by a solver service, see
        # ``two_captcha_provider`` below). The provider takes precedence
        # because hCaptcha tokens expire quickly and cannot be reused.
        self.captcha_token = captcha_token
        self.captcha_token_provider = captcha_token_provider
        self.all_track_ids = []

    def make_request(self, url, method, data=None, headers=None):
        try:
            if method == 'POST':
                response = requests.post(url, headers=headers, json=data)
            else:
                response = requests.get(url, headers=headers)
            response.raise_for_status()
            return response
        except requests.exceptions.RequestException as e:
            print(f"Error making {method} request to {url}: {e}")
            # Surface the response body: Udio's error payload (e.g. the
            # hCaptcha requirement behind the generate-proxy 500) is the only
            # place that explains *why* the request failed.
            if getattr(e, "response", None) is not None:
                body = (e.response.text or "").strip()
                if body:
                    print(f"Response body: {body[:500]}")
            return None

    def _resolve_captcha_token(self):
        """Return a fresh hCaptcha token, or None if none is configured."""
        if callable(self.captcha_token_provider):
            try:
                return self.captcha_token_provider()
            except Exception as e:
                print(f"Captcha token provider failed: {e}")
                return None
        return self.captcha_token

    def _post_generate(self, data):
        """POST a generation payload to /generate-proxy with hCaptcha handling.

        Attaches ``captchaToken`` when a token is available. If the call
        fails and a token provider is configured but its token was not used
        yet (e.g. only a stale static token was), fetch a fresh token and
        retry exactly once.
        """
        url = f"{self.API_BASE_URL}/generate-proxy"
        headers = self.get_headers()
        token = self.captcha_token
        used_provider_token = False
        if token is None and self.captcha_token_provider:
            token = self._resolve_captcha_token()
            used_provider_token = token is not None
        payload = dict(data)
        if token:
            payload["captchaToken"] = token
        response = self.make_request(url, 'POST', payload, headers)
        if response is None and not used_provider_token and self.captcha_token_provider:
            fresh = self._resolve_captcha_token()
            if fresh:
                payload["captchaToken"] = fresh
                response = self.make_request(url, 'POST', payload, headers)
        return response.json() if response else None

    def get_headers(self, get_request=False):
        headers = {
            "Accept": "application/json, text/plain, */*" if get_request else "application/json",
            "Content-Type": "application/json",
            "Cookie": f"; sb-api-auth-token={self.auth_token}",
            "Origin": "https://www.udio.com",
            "Referer": "https://www.udio.com/my-creations",
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty"
        }
        if not get_request:
            headers.update({
                "sec-ch-ua": '"Google Chrome";v="123", "Not:A-Brand";v="8", "Chromium";v="123"',
                "sec-ch-ua-mobile": "?0",
                "sec-ch-ua-platform": '"macOS"',
                "sec-fetch-dest": "empty"
            })
        return headers

    def create_complete_song(self, short_prompt, extend_prompts, outro_prompt, seed=-1, custom_lyrics_short=None, custom_lyrics_extend=None, custom_lyrics_outro=None, num_extensions=1):
        print("Starting the generation of the complete song sequence...")

        # Generate the short song
        print("Generating the short song...")
        short_song_result = self.create_song(short_prompt, seed, custom_lyrics_short)
        if not short_song_result:
            print("Error generating the short song.")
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

        # Generate the outro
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

    def generate_song(self, prompt, seed, custom_lyrics=None):
        data = {"prompt": prompt, "samplerOptions": {"seed": seed}}
        if custom_lyrics:
            data["lyricInput"] = custom_lyrics
        return self._post_generate(data)

    def generate_extend_song(self, prompt, seed, audio_conditioning_path, audio_conditioning_song_id, custom_lyrics=None):
        data = {
            "prompt": prompt,
            "samplerOptions": {
                "seed": seed,
                "audio_conditioning_path": audio_conditioning_path,
                "audio_conditioning_song_id": audio_conditioning_song_id,
                "audio_conditioning_type": "continuation"
            }
        }
        if custom_lyrics:
            data["lyricInput"] = custom_lyrics
        return self._post_generate(data)

    def generate_outro(self, prompt, seed, audio_conditioning_path, audio_conditioning_song_id, custom_lyrics=None):
        data = {
            "prompt": prompt,
            "samplerOptions": {
                "seed": seed,
                "audio_conditioning_path": audio_conditioning_path,
                "audio_conditioning_song_id": audio_conditioning_song_id,
                "audio_conditioning_type": "continuation",
                "crop_start_time": 0.9
            }
        }
        if custom_lyrics:
            data["lyricInput"] = custom_lyrics
        return self._post_generate(data)

    def process_songs(self, track_ids, folder):
        """Function to process generated songs, wait until they are ready, and download them."""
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
        url = f"{self.API_BASE_URL}/songs?songIds={','.join(song_ids)}"
        headers = self.get_headers(True)
        response = self.make_request(url, 'GET', None, headers)
        if response:
            data = response.json()
            all_finished = all(song['finished'] for song in data['songs'])
            return {'all_finished': all_finished, 'data': data}
        else:
            return None

    def download_song(self, song_url, song_title, folder="downloaded_songs"):
        os.makedirs(folder, exist_ok=True)
        file_path = os.path.join(folder, f"{song_title}.mp3")
        try:
            response = requests.get(song_url)
            response.raise_for_status()
            with open(file_path, 'wb') as file:
                file.write(response.content)
            print(f"Downloaded {song_title} with url {song_url} to {file_path}")
        except requests.exceptions.RequestException as e:
            print(f"Failed to download the song. Error: {e}")


def two_captcha_provider(api_key, sitekey, page_url="https://www.udio.com/create",
                         poll_interval=5, timeout=120):
    """Build a captcha_token_provider backed by the 2captcha solver service.

    Returns a zero-argument callable that requests a fresh hCaptcha token for
    Udio's challenge and blocks until the solver delivers it. ``sitekey`` is
    the hCaptcha sitekey of Udio's generation page (inspect the page's
    hCaptcha widget to find it). Usage::

        wrapper = UdioWrapper(auth_token, captcha_token_provider=two_captcha_provider(KEY, SITEKEY))
    """
    def _solve():
        created = requests.post(
            "https://api.2captcha.com/createTask",
            json={
                "clientKey": api_key,
                "task": {
                    "type": "HCaptchaTaskProxyless",
                    "websiteURL": page_url,
                    "websiteKey": sitekey,
                },
            },
            timeout=30,
        ).json()
        if created.get("errorId"):
            raise RuntimeError(f"2captcha createTask failed: {created}")
        task_id = created["taskId"]
        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(poll_interval)
            result = requests.post(
                "https://api.2captcha.com/getTaskResult",
                json={"clientKey": api_key, "taskId": task_id},
                timeout=30,
            ).json()
            if result.get("errorId"):
                raise RuntimeError(f"2captcha getTaskResult failed: {result}")
            if result.get("status") == "ready":
                return result["solution"]["gRecaptchaResponse"]
        raise TimeoutError("2captcha did not solve the hCaptcha in time")

    return _solve

