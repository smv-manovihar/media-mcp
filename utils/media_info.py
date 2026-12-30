"""Read the details stored in photos, videos and sound files."""
import re
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from PIL import Image
from pymediainfo import MediaInfo

from helpers.helpers import IMAGE_EXTENSIONS, get_file_type
from utils import exif_utils


class MediaInfoError(Exception):
    """The file has no media details to read; the message says why."""


def get_media_details(file_path: Path) -> Dict[str, Any]:
    """Everything known about the file, leaving out what it doesn't say."""
    if file_path.suffix.lower() in IMAGE_EXTENSIONS:
        details = _photo_details(file_path)
    else:
        details = _recording_details(file_path)
    return {
        "path": file_path.as_posix(),
        "file_size_bytes": file_path.stat().st_size,
        **{key: value for key, value in details.items() if value not in (None, "", {})},
    }


def photo_metadata(file_path: Path) -> Dict[str, Any]:
    """Camera, date and location details stored in a photo."""
    exif = exif_utils.get_exif_data(file_path)
    metadata = {k: v for k, v in exif_utils.get_camera_metadata(exif).items() if v}
    if exif.get("latitude") is not None and exif.get("longitude") is not None:
        # get_exif_data has already looked up the name of the place.
        metadata.update(_place(exif["latitude"], exif["longitude"], exif))
    return metadata


def _photo_details(file_path: Path) -> Dict[str, Any]:
    with Image.open(file_path) as img:
        image_format, (width, height) = img.format, img.size
    return {
        "type": "photo",
        "format": image_format,
        "dimensions": f"{width}x{height}",
        "metadata": photo_metadata(file_path),
    }


def _recording_details(file_path: Path) -> Dict[str, Any]:
    tracks = [track.to_data() for track in MediaInfo.parse(str(file_path)).tracks]

    def first(kind: str) -> dict:
        return next((t for t in tracks if t["track_type"] == kind), {})

    general, video, audio = first("General"), first("Video"), first("Audio")
    kind = "video" if video else "audio" if audio else get_file_type(str(file_path))
    if kind not in ("video", "audio"):
        raise MediaInfoError(f"'{file_path.name}' is not a photo, video or sound file")

    details = {
        "type": kind,
        "format": general.get("format"),
        "duration": _duration(general.get("duration")),
        "bit_rate_kbps": _thousands(general.get("overall_bit_rate")),
        "title": general.get("title") or general.get("track_name"),
        "artist": general.get("performer"),
        "album": general.get("album"),
        "date": _date(general),
        "camera_make": general.get("encoded_hardware_companyname"),
        "camera_model": general.get("encoded_hardware_name"),
        "software": general.get("writing_application"),
    }
    if video:
        width, height = video.get("width"), video.get("height")
        if round(float(video.get("rotation") or 0)) % 180 == 90:
            width, height = height, width  # Filmed upright, stored sideways.
        details["dimensions"] = f"{width}x{height}" if width and height else None
        details["frame_rate"] = float(video["frame_rate"]) if video.get("frame_rate") else None
        details["video_codec"] = video.get("format")
        details["hdr"] = video.get("hdr_format")
    if audio:
        details["audio_codec"] = audio.get("format")
        details["audio_channels"] = audio.get("channel_s")
        details["audio_sample_rate_hz"] = audio.get("sampling_rate")
    elif video:
        details["audio_codec"] = "none (silent)"
    position = _position(general.get("recorded_location"))
    if position:
        details.update(_place(*position, exif_utils.reverse_geocode(*position) or {}))
    return details


def _thousands(value: Any) -> Optional[int]:
    return round(float(value) / 1000) if value else None


def _duration(milliseconds: Any) -> Optional[str]:
    """Hours, minutes and seconds, e.g. 1:02:05 or 2:37, or 0.8 s for short clips."""
    if not milliseconds:
        return None
    total = float(milliseconds) / 1000
    if total < 59.95:
        return f"{total:.1f} s"
    minutes, seconds = divmod(round(total), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes}:{seconds:02}"


def _date(track: dict) -> Optional[str]:
    """
    When it was recorded, or else when the file was made. Skips a bare year, and
    the 1904 or 1970 dates that cameras write when their clock isn't set.
    """
    for date in (track.get("recorded_date"), track.get("encoded_date")):
        if date and re.match(r"(?!1904|1970)\d{4}-\d\d-\d\d", str(date)):
            return str(date)
    return None


def _position(location: Optional[str]) -> Optional[Tuple[float, float]]:
    """Latitude and longitude from text like "12.9716°N 77.5946°E 920.000m"."""
    match = re.match(r"([\d.]+)\W*([NS])\W+([\d.]+)\W*([EW])", location or "")
    if not match:
        return None
    latitude, north_south, longitude, east_west = match.groups()
    return (
        float(latitude) * (1 if north_south == "N" else -1),
        float(longitude) * (1 if east_west == "E" else -1),
    )


def _place(latitude: float, longitude: float, place: dict) -> Dict[str, Any]:
    """The position and, when it could be looked up, the name of the place."""
    details = {
        "gps": {"latitude": latitude, "longitude": longitude},
        "location_display_name": place.get("location_display_name"),
        "city": place.get("location_city"),
        "country": place.get("location_country"),
    }
    return {key: value for key, value in details.items() if value}
