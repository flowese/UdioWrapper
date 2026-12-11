import time
import logging

import requests

logger = logging.getLogger(__name__)

DEFAULT_RETRIES = 5
BACKOFF_FACTOR = 1.5


class UdioError(Exception):
    """Raised when the Udio API cannot be reached or returns an error."""


class Udio:
    """Minimal client for the Udio API.

    The official API is not documented and occasionally returns transient
    5xx errors (especially 500 from ``/api/generate-proxy``).  This client
    retries those requests with an exponential backoff so callers do not
    have to deal with spurious failures.
    """

    def __init__(self, cookie, session=None):
        self.session = session or requests.Session()
        self.session.headers.update(
            {
                "accept": "application/json, text/plain, */*",
                "content-type": "application/json",
                "cookie": cookie,
                "user-agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/122.0.0.0 Safari/537.36"
                ),
            }
        )
        self.base_url = "https://www.udio.com/api"

    def _post(self, endpoint, payload, retries=DEFAULT_RETRIES):
        url = f"{self.base_url}/{endpoint}"
        last_error = None

        for attempt in range(retries):
            try:
                response = self.session.post(url, json=payload, timeout=60)
                if response.status_code == 200:
                    return response.json()

                # 5xx errors are usually transient on the Udio side; retry.
                if response.status_code >= 500:
                    logger.warning(
                        "Udio returned %s on attempt %s/%s; retrying…",
                        response.status_code,
                        attempt + 1,
                        retries,
                    )
                    last_error = UdioError(
                        f"Udio server error ({response.status_code})"
                    )
                    time.sleep(BACKOFF_FACTOR ** attempt)
                    continue

                # 4xx errors are not going to succeed on retry.
                response.raise_for_status()
            except requests.RequestException as exc:
                last_error = UdioError(f"Request failed: {exc}")
                logger.warning("Request error: %s (attempt %s/%s)", exc, attempt + 1, retries)
                if attempt < retries - 1:
                    time.sleep(BACKOFF_FACTOR ** attempt)

        raise last_error or UdioError("Unknown failure while calling Udio")

    def generate(self, prompt, **kwargs):
        """Generate a track from a prompt.

        Returns the parsed JSON response from the generate-proxy endpoint.
        """
        payload = {"prompt": prompt}
        # Merge any additional parameters the caller wants to send.
        payload.update(kwargs)
        return self._post("generate-proxy", payload)

    def get_track(self, track_id, **kwargs):
        """Fetch details for a previously generated track."""
        payload = {"trackId": track_id}
        payload.update(kwargs)
        return self._post("track", payload)
