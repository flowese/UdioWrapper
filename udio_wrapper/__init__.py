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
    HCAPTCHA_SITEKEY = "2945592b-1928-43a9-8473-7e7fed3d752e"
    HCAPTCHA_PAGE_URL = "https://www.udio.com/"
    TWOCAPTCHA_URL = "https://2captcha.com"

    def __init__(self, auth_token, captcha_token=None, captcha_solver=None, twocaptcha_api_key=None, hcaptcha_sitekey=None):
        """
        Udio requires an hCaptcha token on every generation request, otherwise
        /api/generate-proxy answers with "500 Internal Server Error".
        Provide one of:
          - captcha_token: a token solved manually (single use).
          - captcha_solver: a callable returning a fresh hCaptcha token.
          - twocaptcha_api_key: a 2Captcha API key to solve the hCaptcha automatically.
        """
        self.auth_token = auth_token
        self.captcha_token = captcha_token
        self.captcha_solver = captcha_solver
        self.twocaptcha_api_key = twocaptcha_api_key
        self.hcaptcha_sitekey = hcaptcha_sitekey or self.HCAPTCHA_SITEKEY
        self.all_track_ids = []

    def solve_captcha_2captcha(self, timeout=180):
        """Solves Udio's hCaptcha with the 2Captcha service and returns the token."""
        try:
            response = requests.post(f"{self.TWOCAPTCHA_URL}/in.php", data={
                "key": self.twocaptcha_api_key,
                "method": "hcaptcha",
                "sitekey": self.hcaptcha_sitekey,
                "pageurl": self.HCAPTCHA_PAGE_URL,
                "json": 1
            })
            response.raise_for_status()
            result = response.json()
            if result.get("status") != 1:
                print(f"Error submitting hCaptcha to 2Captcha: {result.get('request')}")
                return None
            captcha_id = result["request"]
            deadline = time.time() + timeout
            while time.time() < deadline:
                time.sleep(5)
                response = requests.get(f"{self.TWOCAPTCHA_URL}/res.php", params={
                    "key": self.twocaptcha_api_key,
                    "action": "get",
                    "id": captcha_id,
                    "json": 1
                })
                response.raise_for_status()
                result = response.json()
                if result.get("status") == 1:
                    return result["request"]
                if result.get("request") != "CAPCHA_NOT_READY":
                    print(f"Error solving hCaptcha with 2Captcha: {result.get('request')}")
                    return None
            print("Timed out waiting for 2Captcha to solve the hCaptcha.")
            return None
        except (requests.exceptions.RequestException, ValueError) as e:
            print(f"Error solving hCaptcha with 2Captcha: {e}")
            return None

    def get_captcha_token(self):
        """Returns an hCaptcha token for a generation request, or None if none is available."""
        if self.captcha_solver:
            return self.captcha_solver()
        if self.twocaptcha_api_key:
            print("Solving hCaptcha with 2Captcha...")
            return self.solve_captcha_2captcha()
        if self.captcha_token:
            token, self.captcha_token = self.captcha_token, None  # tokens are single use
            return token
        print("Warning: no hCaptcha token configured; Udio will likely reject the request with a 500 error. "
              "Pass captcha_token, captcha_solver or twocaptcha_api_key to UdioWrapper.")
        return None

    def generate_request(self, data):
        url = f"{self.API_BASE_URL}/generate-proxy"
        headers = self.get_headers()
        captcha_token = self.get_captcha_token()
        if captcha_token:
            data["captchaToken"] = captcha_token
        response = self.make_request(url, 'POST', data, headers)
        return response.json() if response else None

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
            return None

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
        return self.generate_request(data)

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
        return self.generate_request(data)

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
        return self.generate_request(data)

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

