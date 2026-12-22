"""Преобразование WebP, TGS и WebM в отдельном процессе."""
import gzip
import io
import json
import sys

from PIL import Image

LIMIT = 256 * 1024


def encode(frames, duration):
    stream = io.BytesIO()
    if len(frames) > 1:
        frames[0].save(stream, "GIF", save_all=True, append_images=frames[1:],
                       loop=0, disposal=2, duration=duration)
        if stream.tell() <= LIMIT:
            return stream.getvalue()
    stream = io.BytesIO()
    frames[0].save(stream, "PNG")
    return stream.getvalue()


def convert(data):
    if data.startswith(b"\x1f\x8b"):
        from rlottie_python import LottieAnimation
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as compressed:
            raw = compressed.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError
        doc = json.loads(raw)
        if any("p" in asset for asset in doc.get("assets", [])):
            raise ValueError
        animation = LottieAnimation.from_data(raw.decode())
        count = animation.lottie_animation_get_totalframe()
        fps = animation.lottie_animation_get_framerate()
        if not (0 < count <= 300 and 0 < fps <= 120):
            raise ValueError
        step = max(1, round(fps / 15), (count + 44) // 45)
        frames = [animation.render_pillow_frame(i, width=96, height=96)
                  for i in range(0, count, step)]
        return encode(frames, round(1000 * step / fps))
    with Image.open(io.BytesIO(data)) as img:
        if max(img.size) > 1024:
            raise ValueError
        frame = img.convert("RGBA")
        frame.thumbnail((128, 128))
        return encode([frame], 0)


if __name__ == "__main__":
    sys.stdout.buffer.write(convert(sys.stdin.buffer.read()))
