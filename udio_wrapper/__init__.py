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

class CaptchaRequiredError(Exception):
    """Raised when Udio asks for an hCaptcha token and none was given."""


class UdioWrapper:
    API_BASE_URL = "https://www.udio.com/api"
    DEFAULT_MODEL = "udio32-v1.5"
    OUTRO_SECTION_START = 0.9

    def __init__(self, auth_token, captcha_token=None, model_type=DEFAULT_MODEL, timeout=60):
        self.auth_token = auth_token
        self.captcha_token = captcha_token
        self.model_type = model_type
        self.timeout = timeout
        self.all_track_ids = []

    def set_captcha_token(self, token):
        """Set the hCaptcha token for the next generation request.

        Udio accepts each token once, so set a new one before each generation
        when Udio asks for it.
        """
        self.captcha_token = token

    def make_request(self, url, method, data=None, headers=None):
        try:
            if method == 'POST':
                response = requests.post(url, headers=headers, json=data, timeout=self.timeout)
            else:
                response = requests.get(url, headers=headers, timeout=self.timeout)
            response.raise_for_status()
            return response
        except requests.exceptions.HTTPError as e:
            body = (e.response.text or "").strip()[:500] if e.response is not None else ""
            print(f"Error making {method} request to {url}: {e}" + (f" | Response: {body}" if body else ""))
            return None
        except requests.exceptions.RequestException as e:
            print(f"Error making {method} request to {url}: {e}")
            return None

    def get_headers(self, get_request=False):
        headers = {
            "Accept": "application/json, text/plain, */*" if get_request else "application/json",
            "Content-Type": "application/json",
            "Cookie": f"sb-api-auth-token={self.auth_token}",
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

    def requires_captcha(self):
        """Ask Udio whether the next generation needs an hCaptcha token."""
        url = f"{self.API_BASE_URL}/generate-proxy/captcha"
        response = self.make_request(url, 'GET', None, self.get_headers(True))
        if response is None:
            return False
        try:
            return bool(response.json().get("required", False))
        except ValueError:
            return False

    def build_gen_params(self, prompt, seed=-1, custom_lyrics=None, config=None, **extra):
        """Build the `gen_params` object that /api/generate-proxy expects."""
        gen_params = {
            "prompt": prompt,
            "seed": seed,
            "model_type": self.model_type,
            "lyrics": custom_lyrics or "",
            "lyrics_type": "user" if custom_lyrics else "generate",
            "config": config or {"mode": "regular"},
        }
        gen_params.update(extra)
        return gen_params

    def submit_generation(self, gen_params):
        """POST a generation to Udio, adding the hCaptcha token when Udio asks for one."""
        data = {"gen_params": gen_params}
        if self.requires_captcha():
            if not self.captcha_token:
                raise CaptchaRequiredError(
                    "Udio requires an hCaptcha token for this generation. "
                    "Pass captcha_token=... to UdioWrapper or call set_captcha_token() first."
                )
            data["captchaToken"] = self.captcha_token
            self.captcha_token = None  # Udio accepts each token only once.

        url = f"{self.API_BASE_URL}/generate-proxy"
        response = self.make_request(url, 'POST', data, self.get_headers())
        return response.json() if response else None

    @staticmethod
    def continuation_config(audio_conditioning_song_id):
        if not audio_conditioning_song_id:
            raise ValueError("audio_conditioning_song_id is required to extend a song or add an outro.")
        return {
            "mode": "continuation",
            "source": {"source_type": "song", "song_id": audio_conditioning_song_id},
        }

    def generate_song(self, prompt, seed, custom_lyrics=None):
        return self.submit_generation(self.build_gen_params(prompt, seed, custom_lyrics))

    def generate_extend_song(self, prompt, seed, audio_conditioning_path, audio_conditioning_song_id, custom_lyrics=None):
        # audio_conditioning_path is kept for backwards compatibility; Udio now
        # identifies the source song by its id only.
        gen_params = self.build_gen_params(
            prompt, seed, custom_lyrics,
            config=self.continuation_config(audio_conditioning_song_id),
        )
        return self.submit_generation(gen_params)

    def generate_outro(self, prompt, seed, audio_conditioning_path, audio_conditioning_song_id, custom_lyrics=None):
        gen_params = self.build_gen_params(
            prompt, seed, custom_lyrics,
            config=self.continuation_config(audio_conditioning_song_id),
            song_section_start=self.OUTRO_SECTION_START,
        )
        return self.submit_generation(gen_params)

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

