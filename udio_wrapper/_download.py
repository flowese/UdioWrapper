"""Bounded, credential-free downloads from explicitly trusted HTTPS origins."""
import http.client
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import urlsplit


class InvalidDownload(ValueError):
    pass


def trusted_host(host):
    if not isinstance(host, str) or len(host) > 253:
        return False
    labels = host.split(".")
    return (len(labels) > 1 and labels[-1].isascii() and labels[-1].isalpha()
            and all(re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
                    for label in labels))


def _destination(url, hosts):
    if (not isinstance(url, str) or not url.isascii() or "\\" in url
            or any(ord(c) <= 32 or ord(c) == 127 for c in url)):
        raise InvalidDownload
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.netloc.lower() not in hosts
            or not parts.path.startswith("/") or parts.path.startswith("//")
            or parts.fragment):
        raise InvalidDownload
    return parts.hostname, parts.path + ("?" + parts.query if parts.query else "")


def _check_mp3(file, size):
    """Check two consecutive MPEG Layer III frames, skipping a bounded ID3v2 tag."""
    file.seek(0)
    tag = file.read(10)
    offset = 0
    if tag.startswith(b"ID3"):
        if len(tag) != 10 or tag[3] not in (2, 3, 4) or max(tag[6:]) > 127:
            raise InvalidDownload
        for byte in tag[6:]:
            offset = offset * 128 + byte
        offset += 10
        if tag[3] == 4 and tag[5] & 16:
            offset += 10
    for _ in range(2):
        file.seek(offset)
        header = file.read(4)
        if len(header) != 4 or header[0] != 255 or header[1] & 0xE6 != 0xE2:
            raise InvalidDownload
        version = (header[1] >> 3) & 3
        rate_index = (header[2] >> 2) & 3
        bitrate_index = header[2] >> 4
        if version == 1 or rate_index == 3 or bitrate_index in (0, 15):
            raise InvalidDownload
        rates = ((32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
                 if version == 3 else (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160))
        sample_rate = (44100, 48000, 32000)[rate_index] >> {3: 0, 2: 1, 0: 2}[version]
        scale = 144000 if version == 3 else 72000
        offset += scale * rates[bitrate_index - 1] // sample_rate + ((header[2] >> 1) & 1)
        if offset > size:
            raise InvalidDownload


def _save(response, title, folder, limit):
    if response.status != 200 or response.getheader("Content-Encoding", "identity") != "identity":
        raise InvalidDownload
    media = response.getheader("Content-Type", "").partition(";")[0].strip().lower()
    if media not in ("audio/mpeg", "audio/mp3", "application/octet-stream"):
        raise InvalidDownload
    length = response.getheader("Content-Length")
    if length is not None and (not length.isdecimal() or not 0 < int(length) <= limit):
        raise InvalidDownload

    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    # Publish a complete file atomically. link() never replaces a file or symlink.
    with tempfile.NamedTemporaryFile(dir=folder) as file:
        size = 0
        while chunk := response.read(min(65536, limit + 1 - size)):
            size += len(chunk)
            if size > limit:
                raise InvalidDownload
            file.write(chunk)
        if length is not None and size != int(length):
            raise InvalidDownload
        _check_mp3(file, size)
        for index in range(1000):
            suffix = f" ({index})" if index else ""
            try:
                os.link(file.name, folder / f"{title}{suffix}.mp3")
                return
            except FileExistsError:
                continue
        raise InvalidDownload


def download(url, title, folder, hosts, timeout, limit):
    host, target = _destination(url, hosts)
    if not isinstance(title, str) or not title.isprintable():
        raise InvalidDownload
    name = re.sub(r'[<>:"/\\|?*]', "_", re.split(r"[/\\]", title)[-1]).strip(" .")
    if not name or re.fullmatch(r"(?i:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", name):
        raise InvalidDownload
    name = name.encode()[:180].decode(errors="ignore")
    # A separate HTTPS connection has no ambient netrc, cookies or redirect handling.
    connection = http.client.HTTPSConnection(host, timeout=timeout)
    try:
        connection.request("GET", target)
        with connection.getresponse() as response:
            _save(response, name, folder, limit)
    finally:
        connection.close()
