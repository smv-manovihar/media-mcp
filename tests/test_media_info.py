import struct
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from servers.images import get_media_info
from utils import exif_utils, media_info


def atom(kind, *parts):
    body = b"".join(parts)
    return struct.pack(">I", len(body) + 8) + kind + body


def movie(*details, created=3786912000):
    """The header of an MP4 or MOV file, which is where the details are."""
    header = struct.pack(">IIIII", 0, created, created, 1000, 0) + struct.pack(">IH", 0x10000, 0x100)
    header += b"\0" * 10 + struct.pack(">9I", 0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000) + b"\0" * 24 + struct.pack(">I", 2)
    return atom(b"ftyp", b"qt  ", b"\0\0\0\0", b"qt  ") + atom(b"moov", atom(b"mvhd", header), *details)


def iphone(**values):
    """Details the way iPhones store them, as com.apple.quicktime.* keys."""
    keys = [f"com.apple.quicktime.{k}".replace("_", ".").encode() for k in values]
    entries = [atom(struct.pack(">I", i), atom(b"data", struct.pack(">II", 1, 0), v.encode())) for i, v in enumerate(values.values(), 1)]
    return atom(
        b"meta",
        atom(b"hdlr", b"\0" * 8, b"mdta", b"\0" * 12, b"\0"),
        atom(b"keys", struct.pack(">II", 0, len(keys)), *(atom(b"mdta", k) for k in keys)),
        atom(b"ilst", *entries),
    )


class MediaInfoTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        place = {"location_display_name": "MG Road, Bengaluru", "location_city": "Bengaluru", "location_country": "India"}
        for patch in (
            mock.patch("servers.images.safe_path", Path),
            mock.patch.object(exif_utils, "reverse_geocode", return_value=place),
        ):
            started = patch.start()
            self.addCleanup(patch.stop)
        self.lookup = started

    def info(self, name, content=None):
        path = self.base / name
        if content is not None:
            path.write_bytes(content)
        return get_media_info(str(path))

    def test_an_iphone_video(self):
        details = iphone(make="Apple", model="iPhone 15", software="17.4",
                         creationdate="2024-03-09T18:20:11+0530",
                         location_ISO6709="+12.9716+077.5946+920.000/")
        info = self.info("clip.mov", movie(details))
        self.assertEqual(info["type"], "video", info)
        self.assertEqual((info["camera_make"], info["camera_model"]), ("Apple", "iPhone 15"), info)
        self.assertEqual(info["date"], "2024-03-09 18:20:11+05:30")
        self.assertEqual(info["gps"], {"latitude": 12.9716, "longitude": 77.5946}, info)
        self.assertEqual((info["city"], info["country"]), ("Bengaluru", "India"))

    def test_an_android_video(self):
        text = b"+12.9716+077.5946/"
        info = self.info("clip.mp4", movie(atom(b"udta", atom(b"\xa9xyz", struct.pack(">HH", len(text), 0x15C7), text))))
        self.assertEqual(info["gps"], {"latitude": 12.9716, "longitude": 77.5946}, info)

    def test_a_video_from_the_south_west(self):
        info = self.info("clip.mov", movie(iphone(location_ISO6709="-33.4489-070.6693/")))
        self.assertEqual(info["gps"], {"latitude": -33.4489, "longitude": -70.6693}, info)

    def test_missing_details_are_left_out(self):
        info = self.info("clip.mov", movie(created=0))
        for missing in ("gps", "camera_make", "date", "title"):
            self.assertNotIn(missing, info)
        self.lookup.assert_not_called()

    def test_an_upright_video(self):
        tracks = [
            {"track_type": "General", "duration": 3725000},
            {"track_type": "Video", "width": 1920, "height": 1080, "rotation": "90.000", "frame_rate": "29.970", "format": "HEVC"},
        ]
        parsed = mock.Mock(tracks=[mock.Mock(**{"to_data.return_value": t}) for t in tracks])
        with mock.patch.object(media_info.MediaInfo, "parse", return_value=parsed):
            info = self.info("clip.mp4", b"x")
        self.assertEqual((info["dimensions"], info["duration"], info["frame_rate"]), ("1080x1920", "1:02:05", 29.97))
        self.assertEqual((info["video_codec"], info["audio_codec"]), ("HEVC", "none (silent)"))

    def test_a_sound_file(self):
        with wave.open(str(self.base / "a.wav"), "wb") as sound:
            sound.setnchannels(2), sound.setsampwidth(2), sound.setframerate(8000)
            sound.writeframes(b"\0" * 8000 * 4 * 3)
        info = self.info("a.wav")
        self.assertEqual((info["type"], info["duration"], info["audio_channels"]), ("audio", "3.0 s", 2))

    def test_a_photo_with_a_location(self):
        exif = Image.Exif()
        exif[0x010F], exif[0x0110] = "Canon", "EOS R5"
        exif.get_ifd(0x8825).update({1: "N", 2: (12.0, 30.0, 0.0), 3: "E", 4: (77.0, 30.0, 0.0)})
        Image.new("RGB", (40, 30)).save(self.base / "a.jpg", exif=exif)
        info = self.info("a.jpg")
        self.assertEqual((info["type"], info["dimensions"]), ("photo", "40x30"))
        self.assertEqual(info["metadata"]["make"], "Canon", info)
        self.assertEqual((info["metadata"]["city"], info["metadata"]["gps"]["latitude"]), ("Bengaluru", 12.5), info)

    def test_other_files_are_explained(self):
        self.assertIn("not a photo, video or sound", self.info("a.txt", b"hello")["error"])
        self.assertIn("not a valid file", self.info("missing.mp4")["error"])
        self.assertIn("error", self.info("broken.jpg", b"not an image"))


if __name__ == "__main__":
    unittest.main()
