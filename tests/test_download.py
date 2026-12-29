import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from udio_wrapper import UdioError, UdioWrapper

# Synthetic headers and padding only, no recorded audio.
FRAME = bytes.fromhex("ff fb 90 00") + bytes(413)
DATA = FRAME * 2
URL = "https://media.example.org/song?signature=private"


class DownloadTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        mock = patch("udio_wrapper._download.http.client.HTTPSConnection")
        self.addCleanup(mock.stop)
        self.https = mock.start()
        self.conn = self.https.return_value
        self.response = self.conn.getresponse.return_value.__enter__.return_value
        self.client = UdioWrapper("secret", download_hosts=["media.example.org"],
                                  max_download_bytes=1024, raise_on_error=True)
        self.prepare()

    def prepare(self, content=DATA, media="audio/mpeg", status=200, **headers):
        self.response.status = status
        self.response.getheader.side_effect = {"Content-Type": media, **headers}.get
        self.response.read.side_effect = io.BytesIO(content).read

    def save(self, title="track", url=URL):
        return self.client.download_song(url, title, self.folder)

    def rejected(self, **kwargs):
        with self.assertLogs("udio_wrapper") as log, self.assertRaises(UdioError) as error:
            self.save(**kwargs)
        self.assertNotRegex(str(log.output) + str(error.exception), "private|secret")
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_exact_origin_no_credentials(self):
        self.prepare(b"ID3\x04" + bytes(6) + DATA, **{"Content-Length": "844"})
        self.assertIsNone(self.save("../track"))
        self.https.assert_called_once_with("media.example.org", timeout=60)
        self.conn.request.assert_called_once_with("GET", "/song?signature=private")
        self.conn.close.assert_called_once()
        self.assertEqual((self.folder / "track.mp3").read_bytes()[10:], DATA)

    def test_reject_untrusted_url(self):
        for url in ("http://media.example.org/a", "https://127.0.0.1/a", "https://[::1]/a",
                    "https://media.example.org.evil.invalid/a", "https://media.example.org:8080/a",
                    "https://user@media.example.org/a", "https://media.example.org//other",
                    URL + "#test", URL + "\n", URL + "\\x", "file:///etc/passwd", None):
            self.rejected(url=url)
        self.https.assert_not_called()

    def test_host_configuration(self):
        for host in ("*.example.org", "localhost", "127.0.0.1", "host.example:443"):
            with self.assertRaises(ValueError):
                UdioWrapper("cookie", download_hosts=[host])

    def test_redirects_and_errors(self):
        for status in (301, 302, 307, 308, 403, 206):
            self.prepare(status=status, Location="https://other.example.org/song")
            self.rejected()
        self.assertEqual(self.conn.request.call_count, 6)
        self.response.read.assert_not_called()

    def test_invalid_media(self):
        for data, media in ((DATA, "text/html"), (b"<html>login</html>", "audio/mpeg"),
                            (b"ID3" + bytes(10), "audio/mpeg"), (FRAME, "audio/mp3"),
                            (DATA[:-1], "audio/mpeg"), (b"", "audio/mpeg"),
                            (b"<html>", "application/octet-stream")):
            self.prepare(data, media)
            self.rejected()

    def test_length_and_encoding(self):
        for key, value in (("Content-Length", "1025"), ("Content-Length", "-1"),
                           ("Content-Length", "unknown"), ("Content-Encoding", "gzip")):
            self.prepare(**{key: value})
            self.rejected()
        self.response.read.assert_not_called()

    def test_stream_limit_and_truncation(self):
        self.prepare(DATA * 2)
        self.rejected()
        self.response.read.assert_called_once_with(1025)
        self.prepare(**{"Content-Length": "900"})
        self.rejected()

    def test_invalid_titles(self):
        for title in ("", ".", "..", "bad\0title", "bad\ntitle", "CON", None):
            self.rejected(title=title)
        self.https.assert_not_called()

    def test_collision_and_symlink(self):
        original = self.folder / "track.mp3"
        original.write_bytes(b"preserve")
        (self.folder / "track (1).mp3").symlink_to(original)
        self.save()
        self.assertEqual(original.read_bytes(), b"preserve")
        self.assertEqual((self.folder / "track (2).mp3").read_bytes(), DATA)

    def test_filesystem_errors(self):
        for target in ("os.link", "tempfile.NamedTemporaryFile", "pathlib.Path.mkdir"):
            self.prepare()
            with patch(target, side_effect=PermissionError("private")):
                self.rejected()

    def test_interrupted_download(self):
        self.response.read.side_effect = [FRAME, TimeoutError("private")]
        self.rejected()
        self.conn.close.assert_called_once()

    def test_default_failure_return(self):
        self.client = UdioWrapper("cookie")
        with self.assertLogs("udio_wrapper"):
            self.assertIs(self.save(), False)
        self.https.assert_not_called()

    def test_default_host_and_size_boundary(self):
        self.client = UdioWrapper("cookie", max_download_bytes=len(DATA))
        self.save(url="https://www.udio.com/track")
        self.assertEqual((self.folder / "track.mp3").read_bytes(), DATA)

    def test_long_filename(self):
        self.save(title="é" * 300)
        saved, = self.folder.iterdir()
        self.assertLess(len(saved.name.encode()), 256)
        self.assertEqual(saved.read_bytes(), DATA)
