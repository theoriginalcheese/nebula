"""Recordings as something an iPhone can play.

OBS writes AV1 in Matroska with several sound tracks. iOS opens neither the
container nor, on most iPhones, the codec, so the phone gets H.264: an HLS
playlist whose pieces are made as the player asks for them, or one MP4 to save
or share. Recordings are only ever read. Everything written goes under one
temp folder, which this module empties itself.
"""
import os
import shutil
import subprocess
import tempfile
import threading
import time

PIECE = 6            # seconds in one HLS piece
RUN = 40             # pieces one ffmpeg run makes, so an orphan soon ends
AHEAD = 8            # a piece this close to the front is worth waiting for
KEEP_BEHIND = 30     # pieces kept behind the player, for a short skip back
IDLE = 300.0         # seconds without a request before a stream is dropped
WAIT = 25.0
LONGEST_EXPORT = 20 * 60
SPARE_BYTES = 5 * 10 ** 9
ENCODERS = (["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "25", "-forced-idr", "1"],
            ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23"])


class Refused(Exception):
    """Said to the person as written."""


def playlist(duration):
    """A complete playlist up front, so the phone can jump anywhere at once."""
    whole, rest = divmod(max(0.0, float(duration)), PIECE)
    lengths = [float(PIECE)] * int(whole) + ([rest] if rest > 0.05 else [])
    lines = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-TARGETDURATION:%d" % PIECE,
             "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:VOD"]
    for index, length in enumerate(lengths):
        lines += ["#EXTINF:%.3f," % length, "seg%05d.ts" % index]
    return "\n".join(lines + ["#EXT-X-ENDLIST", ""])


def _spawn(args):
    flags = 0
    if os.name == "nt":
        flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
    return subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, creationflags=flags)


class _Stream:
    def __init__(self, folder):
        self.folder, self.lock = folder, threading.Lock()
        self.process, self.first, self.seen = None, 0, 0.0
        self.wanted = 0

    def piece(self, index):
        return os.path.join(self.folder, "seg%05d.ts" % index)

    def running(self):
        return self.process is not None and self.process.poll() is None

    def end(self):
        if self.running():
            self.process.kill()
            self.process.wait(5)
        self.process = None


class Videos:
    def __init__(self, folder=None, spawn=_spawn, clock=time.monotonic, ffmpeg=None):
        self.folder = folder or os.path.join(tempfile.gettempdir(), "nebula-phone-video")
        self._spawn, self._clock = spawn, clock
        self._ffmpeg = ffmpeg or shutil.which("ffmpeg")
        self._streams, self._lock = {}, threading.Lock()
        self._export_lock = threading.Lock()
        self._encoder = 0
        self._swept = False

    # -- streaming ---------------------------------------------------------

    def piece(self, clip_id, source, index, duration):
        """The path of one finished piece, or None when it cannot be made."""
        if not duration or index * PIECE >= duration:
            return None
        self._need_ffmpeg()
        self.sweep()
        with self._lock:
            stream = self._streams.get(clip_id)
            if stream is None:
                folder = os.path.join(self.folder, clip_id)
                os.makedirs(folder, exist_ok=True)
                stream = self._streams[clip_id] = _Stream(folder)
            stream.seen = self._clock()
        path = stream.piece(index)
        give_up = time.monotonic() + WAIT
        tries, asked = 0, False
        while time.monotonic() < give_up:
            with stream.lock:
                if not asked:
                    stream.wanted, asked = index, True
                if os.path.exists(path):
                    self._prune(stream, index)
                    return path
                if not self._coming(stream, index):
                    if not index <= stream.wanted <= index + AHEAD:
                        return None                   # the player has moved on
                    if tries and not stream.running() and self._encoder + 1 < len(ENCODERS):
                        self._encoder += 1            # no NVENC here
                    elif tries > 1:
                        return None
                    tries += 1
                    stream.end()
                    stream.first = index
                    stream.process = self._spawn(self._stream_args(source, index, stream.folder))
            time.sleep(0.05)
        return None

    def _coming(self, stream, index):
        if not stream.running() or not stream.first <= index < stream.first + RUN:
            return False
        done = stream.first
        while os.path.exists(stream.piece(done)):
            done += 1
        return index - done <= AHEAD

    @staticmethod
    def _prune(stream, index):
        for name in os.listdir(stream.folder):
            if name.startswith("seg") and name.endswith(".ts") and int(name[3:8]) < index - KEEP_BEHIND:
                _forget(os.path.join(stream.folder, name))

    def _stream_args(self, source, index, folder):
        start = index * PIECE
        return ([self._ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                 "-readrate", "4", "-readrate_initial_burst", "24", "-hwaccel", "auto",
                 "-ss", str(start), "-t", str(RUN * PIECE), "-i", source]
                + self._picture()
                + ["-force_key_frames", "expr:gte(t,n_forced*%d)" % PIECE, "-g", "600",
                   "-output_ts_offset", str(start), "-muxdelay", "0", "-muxpreload", "0",
                   "-f", "hls", "-hls_time", str(PIECE), "-hls_list_size", "0",
                   "-hls_segment_type", "mpegts", "-hls_flags", "temp_file",
                   "-start_number", str(index),
                   "-hls_segment_filename", os.path.join(folder, "seg%05d.ts"),
                   os.path.join(folder, "made.m3u8")])

    def _picture(self):
        # The first sound track is the game. The others are there for editing.
        return (["-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn",
                 "-vf", "scale=-2:'min(1080,ih)'", "-pix_fmt", "yuv420p"]
                + ENCODERS[self._encoder]
                + ["-b:v", "8M", "-maxrate", "10M", "-bufsize", "16M",
                   "-c:a", "aac", "-b:a", "160k", "-ac", "2"])

    # -- one file ----------------------------------------------------------

    def export(self, clip_id, source, duration, part=None):
        """The clip, or the `(first, last)` milliseconds of it, as one MP4 in
        the temp folder, made once."""
        self._need_ffmpeg()
        self.sweep()
        name, cut = clip_id, []
        if part is not None and duration is not None:
            first, last = part
            if not 0 <= first < last or first / 1000.0 >= duration:
                raise Refused("That part isn't in the recording.")
            name += "-%d-%d" % part
            cut = ["-ss", "%.3f" % (first / 1000.0), "-t", "%.3f" % ((last - first) / 1000.0)]
            duration = min(duration, last / 1000.0) - first / 1000.0
        if duration is None or duration > LONGEST_EXPORT:
            raise Refused("That's over 20 minutes. Use Save part and pick a shorter stretch.")
        os.makedirs(self.folder, exist_ok=True)
        done = os.path.join(self.folder, name + ".mp4")
        with self._export_lock:
            if os.path.exists(done):
                os.utime(done)
                return done
            if shutil.disk_usage(self.folder).free < SPARE_BYTES:
                raise Refused("The PC's system drive is too full to prepare the video.")
            unfinished = os.path.join(self.folder, name + ".part.mp4")
            while True:
                process = self._spawn(
                    [self._ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-hwaccel", "auto"]
                    + cut + ["-i", source] + self._picture()
                    + ["-tag:v", "avc1", "-movflags", "+faststart", unfinished])
                try:
                    code = process.wait(600)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(5)
                    code = None
                if code == 0 and os.path.exists(unfinished):
                    os.replace(unfinished, done)
                    return done
                _forget(unfinished)
                if code is None or self._encoder + 1 >= len(ENCODERS):
                    raise Refused("The PC couldn't convert that recording.")
                self._encoder += 1

    # -- housekeeping ------------------------------------------------------

    def sweep(self):
        """Drop idle streams and old exports. Only this module's own folder."""
        now = self._clock()
        with self._lock:
            first, self._swept = not self._swept, True
            idle = [key for key, stream in self._streams.items() if now - stream.seen > IDLE]
            gone = [self._streams.pop(key) for key in idle]
            live = set(self._streams)
        for stream in gone:
            with stream.lock:
                stream.end()
            shutil.rmtree(stream.folder, ignore_errors=True)
        try:
            names = os.listdir(self.folder)
        except OSError:
            return
        for name in names:
            path = os.path.join(self.folder, name)
            if name.endswith(".mp4") and not name.endswith(".part.mp4"):
                try:
                    if time.time() - os.path.getmtime(path) > 1800:
                        _forget(path)
                except OSError:
                    pass
            elif first and name.startswith("clip-") and name not in live and os.path.isdir(path):
                shutil.rmtree(path, ignore_errors=True)       # left by an earlier run

    def close(self):
        with self._lock:
            streams, self._streams = list(self._streams.values()), {}
        for stream in streams:
            with stream.lock:
                stream.end()
            shutil.rmtree(stream.folder, ignore_errors=True)

    def _need_ffmpeg(self):
        if not self._ffmpeg:
            raise Refused("ffmpeg isn't installed on the PC, so clips can't play here.")


def _forget(path):
    try:
        os.remove(path)
    except OSError:
        pass
