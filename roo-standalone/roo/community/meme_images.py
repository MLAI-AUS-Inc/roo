"""Read bounded Slack-hosted images from an authenticated, current Slack message."""

import base64
from io import BytesIO
from urllib.parse import urlsplit

import httpx
from PIL import Image, ImageOps


FORMATS = {"image/jpeg": "JPEG", "image/png": "PNG", "image/gif": "GIF", "image/webp": "WEBP"}
MAX_BYTES = 8 * 1024 * 1024
MAX_PIXELS = 12_000_000


def frames(data, mime):
    """Render a still or a short sequence without filenames, EXIF or private URLs."""
    with Image.open(BytesIO(data), formats=[FORMATS[mime]]) as image:
        pixels = image.width * image.height
        if pixels > MAX_PIXELS:
            raise ValueError("image too large")
        # Bound animation decoding even for a tiny file with many large frames.
        last = 0
        if getattr(image, "is_animated", False):
            for pos in range(1, min(60, 36_000_000 // pixels)):
                try:
                    image.seek(pos)
                except EOFError:
                    break
                last = pos
        rendered = []
        for pos in sorted({0, last // 2, last}):
            image.seek(pos)
            frame = ImageOps.exif_transpose(image)
            frame.thumbnail((1024, 1024))
            rgba = frame.convert("RGBA")
            rgb = Image.new("RGB", frame.size, "white")
            rgb.paste(rgba, mask=rgba.getchannel("A"))
            output = BytesIO()
            rgb.save(output, "JPEG", quality=86)
            rendered.append(output.getvalue())
        return rendered


def read_images(token, files):
    """Re-encode before inference. Only Slack's file origin can receive the bot token."""
    images = []
    remaining = MAX_BYTES
    with httpx.Client(timeout=6, follow_redirects=False) as client:
        for file in files:
            url = file.get("url_private") or file.get("url_private_download") or ""
            parts = urlsplit(url)
            if (
                parts.scheme != "https" or parts.netloc != "files.slack.com"
                or not parts.path.startswith("/files-pri/") or parts.fragment
                or file["id"] not in parts.path.split("/")[2].split("-")
            ):
                raise ValueError("invalid Slack file")
            if not 0 < file.get("size", 0) <= remaining:
                raise ValueError("invalid size")
            data = bytearray()
            with client.stream("GET", url, headers={"Authorization": f"Bearer {token}"}) as response:
                response.raise_for_status()
                for chunk in response.iter_bytes(chunk_size=65536):
                    remaining -= len(chunk)
                    if remaining < 0:
                        raise ValueError("size limit")
                    data.extend(chunk)
            if len(data) != file["size"]:
                raise ValueError("incomplete file")
            images.extend(frames(data, file["mimetype"]))
    return images


def image_part(image):
    encoded = base64.b64encode(image).decode("ascii")
    return {"type": "input_image", "image_url": "data:image/jpeg;base64," + encoded, "detail": "high"}
