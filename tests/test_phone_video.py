"""Recordings turned into H.264 for the phone. Uses a made-up clip in a temp
folder; no real recording is opened."""
import os
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from obsauto import phone_video
from obsauto.phone_video import PIECE, Refused, Videos, playlist

failed = 0


def check(name, ok):
    global failed
    print(("PASS " if ok else "FAIL ") + name)
    failed += 0 if ok else 1


text = playlist(20)
check("20 s is three whole pieces and a short one", text.count("#EXTINF:6.000") == 3 and "#EXTINF:2.000" in text)
check("the playlist is finished, so the phone can jump", text.rstrip().endswith("#EXT-X-ENDLIST"))
check("exact multiples have no empty last piece", playlist(12).count("#EXTINF") == 2)

root = tempfile.mkdtemp(prefix="nebula-video-test-")
try:
    try:
        Videos(folder=os.path.join(root, "none"), ffmpeg="").piece("clip-0", "x", 0, 20) if not shutil.which("ffmpeg") else None
        check("without ffmpeg it says so (skipped when installed)", bool(shutil.which("ffmpeg")))
    except Refused:
        check("without ffmpeg it says so", True)

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        print("SKIP ffmpeg is not installed")
    else:
        source = os.path.join(root, "run.mkv")
        subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=20",
                        "-f", "lavfi", "-i", "sine=d=20", "-c:v", "libx264", "-preset", "ultrafast",
                        "-c:a", "aac", source], check=True)
        before = (os.path.getsize(source), os.path.getmtime(source))
        now = [0.0]
        videos = Videos(folder=os.path.join(root, "out"), clock=lambda: now[0])

        def start_of(path):
            out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                  "packet=pts_time", "-of", "csv=p=0", path], capture_output=True, text=True).stdout
            return float(out.split()[0].strip(","))

        for index in (0, 1, 3):
            path = videos.piece("clip-a", source, index, 20)
            check("piece %d is made" % index, bool(path) and os.path.getsize(path) > 0)
            check("piece %d starts at its own time" % index, bool(path) and abs(start_of(path) - index * PIECE) < 0.3)
        codec = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "csv=p=0",
                                path], capture_output=True, text=True).stdout
        check("a piece is H.264 with AAC", "h264" in codec and "aac" in codec)
        started = time.monotonic()
        check("a piece past the end is refused, not waited for",
              videos.piece("clip-a", source, 90, 20) is None and time.monotonic() - started < 1)
        now[0] = phone_video.IDLE + 1
        videos.sweep()
        check("an idle stream is dropped with its files", not os.path.exists(os.path.join(root, "out", "clip-a")))
        done = videos.export("clip-a", source, 20)
        check("the export is one MP4", done.endswith("clip-a.mp4") and os.path.getsize(done) > 0)
        stamp = os.path.getsize(done)
        check("asking again reuses it", videos.export("clip-a", source, 20) == done and os.path.getsize(done) == stamp)
        part = videos.export("clip-a", source, 20, (5000, 9000))
        seconds = float(subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", part]))
        check("a part is only that stretch", 3.7 < seconds < 4.4 and part != done)
        check("a part of a long recording is allowed",
              os.path.exists(videos.export("clip-c", source, 3 * 3600, (1000, 2000))))
        for bad in ((9000, 5000), (30000, 31000)):
            try:
                videos.export("clip-a", source, 20, bad)
                check("a part outside the recording is refused", False)
            except Refused:
                check("a part outside the recording is refused", True)
        for name, length in (("a long recording", 3 * 3600), ("an unknown length", None)):
            try:
                videos.export("clip-b", source, length)
                check(name + " is refused", False)
            except Refused:
                check(name + " is refused", True)
        videos.close()
        check("the recording itself is untouched", before == (os.path.getsize(source), os.path.getmtime(source)))
finally:
    shutil.rmtree(root, ignore_errors=True)

print("ALL PASS" if not failed else "%d FAILED" % failed)
sys.exit(1 if failed else 0)
