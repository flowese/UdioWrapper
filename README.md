
# Udio Wrapper

![Udio Wrapper](banner.jpeg)

Written by @Flowese

An unofficial Python client for Udio song generation, continuation and status polling.
[Udio does not offer a public API](https://help.udio.com/en/articles/10756277-udio-public-api).
Its private endpoints, cookie names and payloads can change without notice.
Use only your own authorized account and material you have rights to use. Follow Udio's terms.
For normal sign-in and human verification, use Udio in your browser.

## Installation

Use Python 3.10 or newer and a virtual environment. The published package can be
installed with `python -m pip install udio_wrapper`. It may differ from this branch.
To install and test this checkout, run these commands at the repository root.

```sh
python -m pip install -e .
python -m unittest discover -v
```

## Authentication and verification

The wrapper accepts the value of a single existing `sb-api-auth-token` session cookie.
Supply it through a local secret manager as `UDIO_AUTH_TOKEN`. Never paste credentials into
code, shared notebooks, screenshots or issue reports. Do not supply a full Cookie header.
No login, token refresh or multi-cookie session support is provided.

Before each submission, the client checks `GET /api/generate-proxy/captcha`.
A failed or unrecognized check stops submission, even with the legacy payload.
When verification is required, the default behavior is to stop. Complete the challenge
and continue in Udio. Completing it in a browser may have no effect on a Python request.

If an authorized integration already provides a human-completed response for this
specific request and session, pass a zero-argument function as `captcha_provider`.
It must return a fresh response string or None to cancel. The wrapper calls it only
when required and sends the result once as `captchaToken`. It never solves a challenge
or retries a POST. [hCaptcha responses expire quickly and are single-use](https://docs.hcaptcha.com/).
Udio documents no public handoff for this feature.

## Usage

```python
import os
from udio_wrapper import (AccessDeniedError, AuthenticationError, CaptchaRequiredError,
                          UdioError, UdioWrapper)

udio_wrapper = UdioWrapper(os.environ["UDIO_AUTH_TOKEN"], raise_on_error=True)
try:
    result = udio_wrapper.generate_song("Original acoustic jazz instrumental", seed=-1)
except CaptchaRequiredError:
    print("Continue in Udio to complete verification.")
except (AuthenticationError, AccessDeniedError):
    print("Check your session and account permissions.")
except UdioError as error:
    print(error)
else:
    print("Submitted", len(result["track_ids"]), "tracks.")
```

`generate_song`, `generate_extend_song` and `generate_outro` return submission data.
The higher-level examples below poll and attempt downloads, which may be unavailable
for your account. Each submission may consume credits. Check your creations before
resubmitting after a timeout, a 500 or a later failure in a sequence.

By default, request failures log a warning and return None (False for a failed
direct download). Set `raise_on_error=True` for `UdioError` with an optional
`status` attribute. A bare 500 cannot identify a verification failure. Wrapper
logs omit raw bodies, URLs with query strings, credentials and request content.
The defaults are a Requests timeout of 60 seconds and 120 status checks at
five-second intervals. Configure these with `timeout` and `max_polls`.

### Migration and limitations

Existing positional arguments remain available. The default request uses the
experimental `gen_params` structure. The `model_type` constructor option defaults
to `"udio32-v1.5"` based on [PR #91](https://github.com/flowese/UdioWrapper/pull/91).
Override it only with an identifier you have independently verified. No model,
request format or verification handoff has been confirmed against a live account here.

`legacy_payload=True` restores the older `samplerOptions` body and ignores
`model_type`. Both formats require the preflight and a source ID for continuations.
Only legacy requests send the source path. Polling now has a limit. Missing songs
remain pending, duplicate and unexpected IDs fail, and completed results follow
the requested ID order. HTTP 401 raises `AuthenticationError` in strict mode and
403 raises `AccessDeniedError` unless the server explicitly signals verification.

### Downloads

Download only material you own or have permission to use. The default
`download_hosts=("www.udio.com",)` is a conservative local policy. It does not
identify a verified media endpoint. If an authorized track uses another host,
set `download_hosts` to the exact trusted DNS names you have independently
verified. Never populate it from response data. An empty tuple blocks all downloads.
Only direct HTTPS on the default port is allowed. The downloader uses standard
TLS verification without redirects, environment proxies, netrc or session cookies.

The default `max_download_bytes` is 64 MiB per file. The client checks the media
type and two MP3 frame headers, allowing a leading ID3v2 tag. This is a format
check, not full decoding. Choose a trusted local directory with hard-link support.
Duplicate titles receive numeric suffixes. Files are published only after validation.
A failed download stops high-level processing even if generation succeeded.
Use the low-level generation methods if you only need track IDs.

### Examples

Each high-level call below submits a separate request or sequence. Run only
the examples you intend to use, after initializing `udio_wrapper` as above.

```python
songs = udio_wrapper.create_song("Relaxing jazz and soulful music", seed=-1)
source_id = songs[0]["id"]
extensions = udio_wrapper.extend("Add a quiet bridge", audio_conditioning_song_id=source_id)
outro = udio_wrapper.add_outro("A gentle ending", audio_conditioning_song_id=extensions[0]["id"])
```

For a complete sequence, the last extension prompt repeats if more extensions
are requested than prompts supplied.

```python
sequence = udio_wrapper.create_complete_song(
    short_prompt="On a full moon night",
    extend_prompts=["Soft saxophone fills the air", "A mysterious interlude"],
    outro_prompt="A quiet final chord",
    num_extensions=2,
)
```

## License

This project is licensed under the MIT License.

## Contributing

If you'd like to contribute to this project, feel free to fork the repository and send a pull request, or open an issue to discuss what you'd like to change. All contributions are welcome!
