"""Check installed Windows tools without PATH access to build dependencies."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import numpy
from PIL import Image
from pillow_heif import register_heif_opener

media = Path(sys.argv[1]).resolve()
baseline = Path(sys.argv[2]).resolve()
os.environ["PATH"] = str(Path(os.environ["SystemRoot"]) / "System32")


def run(tool, *args):
    return subprocess.check_output([tool, "-v", "error", *args], text=True, encoding="utf8")


def capabilities(tool, category):
    lines = run(tool, "-" + category).splitlines()
    if category in {"protocols", "hwaccels", "bsfs"}:
        section = ""
        for line in lines:
            if line.endswith(":"):
                section = line
            elif line.strip():
                yield section, line.strip()
    else:
        for line in lines:
            fields = line.split()
            if category == "pix_fmts" and len(fields) >= 3 and fields[2].isdigit():
                yield fields[0], fields[1]
            elif len(fields) >= 2 and fields[1] != "=" and line.startswith(" "):
                yield fields[0], fields[1]


ffmpeg = media / "ffmpeg.exe"
missing = {}
with tempfile.TemporaryDirectory() as tmp:
    os.chdir(tmp)
    Image.fromarray(numpy.zeros((96, 128, 3), dtype="uint8")).save("test.png")
    register_heif_opener()
    Image.new("RGB", (128, 96), "red").save("roundtrip.heic", quality=90)
    with Image.open("roundtrip.heic") as image:
        assert image.size == (128, 96) and image.convert("RGB").getpixel((64, 48))[0] > 230
    print("HEIF encode and decode passed")
    for category in "encoders decoders filters muxers demuxers protocols hwaccels bsfs pix_fmts".split():
        before = set(capabilities(baseline, category))
        after = set(capabilities(ffmpeg, category))
        print(category, len(before), "->", len(after), "missing", sorted(before - after))
        if not before or before - after:
            missing[category] = sorted(before - after)

    def check(file, codecs, pixel_format):
        streams = json.loads(run(media / "ffprobe.exe", "-show_streams", "-of", "json", file))["streams"]
        assert [s["codec_name"] for s in streams] == codecs, streams
        if pixel_format:
            assert streams[0]["pix_fmt"] == pixel_format, streams
        run(ffmpeg, "-xerror", "-i", file, "-f", "null", "-")

    run(ffmpeg, "-loop", "1", "-i", "test.png", "-f", "lavfi", "-i", "sine=frequency=440",
        "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "clip.mp4")
    check("clip.mp4", ["h264", "aac"], "yuv420p")
    run(ffmpeg, "-i", "clip.mp4", "-c:a", "libmp3lame", "clip.mp3")
    check("clip.mp3", ["mp3"], None)
    for fmt in ("yuv420p", "yuv420p10le", "yuv420p12le"):
        run(ffmpeg, "-f", "lavfi", "-i", "testsrc2=size=128x96:rate=4", "-frames:v", "4",
            "-pix_fmt", fmt, "-c:v", "libx265", "-preset", "ultrafast",
            "-x265-params", "pools=none:log-level=error", fmt + ".mp4")
        check(fmt + ".mp4", ["hevc"], fmt)
    os.chdir(media)
assert not missing, missing
