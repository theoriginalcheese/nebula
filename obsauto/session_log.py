"""The session log - `sessions.jsonl`, spec 7b's data layer and 7g's step 1.

    "Write the log first. The ribbon is only a rendering of sessions.jsonl.
     Emit those five event types from the existing monitor and OBS handlers
     before building any of this UI - then 7c's forecast and 7e's clip search
     read from the same file for free."

Five event types, appended one JSON object per line:

    rec_start  a recording began          {game, appid}
    rec_stop   it ended                   {game, appid, path, duration, size, culled}
    idle_in    recording paused on idle   {game, reason}
    idle_out   it resumed                 {game}
    mark       a chapter/clip mark        {game, path, offset}

Append-only and line-oriented on purpose: two processes can write to it without
coordinating, a partial write costs one line rather than the file, and reading
"today" never needs the whole history parsed. Nothing here raises - a telemetry
file must never be able to stop a recording.

The stat tiles in 6.3 (Auto-culled, Idle pauses, Recorded) are the first
readers; the ribbon (7b), the storage forecast (7c) and the palette's recent
clips (7e) are the rest.
"""

import json
import os
import threading
import time

from .paths import APP_DIR

LOG_NAME = "sessions.jsonl"

EVENT_TYPES = ("rec_start", "rec_stop", "idle_in", "idle_out", "mark")

# One process, one lock. Appends are small and rare (a handful an hour), so the
# cost of holding it is irrelevant next to the cost of interleaved lines.
_lock = threading.Lock()


def log_path():
    """Read APP_DIR live rather than binding it at import: main.py repoints the
    data directory for sync *after* this module is first imported."""
    return os.path.join(APP_DIR, LOG_NAME)


def append(event_type, game=None, appid=None, path=None, **fields):
    """Record one event. Returns the row written, or None if it couldn't be.

    Never raises. A full disk or a locked file is not a reason to interrupt a
    recording, and the callers are the monitor's own hot handlers.
    """
    if event_type not in EVENT_TYPES:
        raise ValueError(f"unknown session event {event_type!r}")
    row = {"ts": time.time(), "type": event_type}
    if game:
        row["game"] = game
    if appid:
        row["appid"] = appid
    if path:
        row["path"] = path
    row.update({k: v for k, v in fields.items() if v is not None})
    line = json.dumps(row, separators=(",", ":")) + "\n"
    try:
        with _lock:
            with open(log_path(), "a", encoding="utf-8") as f:
                f.write(line)
    except OSError:
        return None
    return row


# The file is append-only and never rotated, so it grows for the life of the
# install - and the ribbon re-reads it on every refresh. Reading only the tail
# bounds that: nothing here looks further back than the forecast's 14 days, and
# a year of heavy use is far below this many events.
MAX_READ_BYTES = 4 * 1024 * 1024

# Api.snapshot() reads this file several times a poll (today(), spans() and
# spans() again from inside today()), and every read re-parsed up to 4 MB of
# JSON. The file is append-only, so the parsed rows are kept and only the bytes
# appended since are parsed on the next call. Each row carries the byte offset
# its line starts at, which is what lets the cache reproduce the MAX_READ_BYTES
# window exactly instead of approximating it.
_ANCHOR_BYTES = 64
_cache_lock = threading.Lock()
_cache = {"path": None, "end": 0, "mtime": None, "anchor": b"", "rows": []}


def _parse_line(raw):
    try:
        line = raw.decode("utf-8").strip()
    except UnicodeDecodeError:
        return None
    if not line:
        return None
    try:
        row = json.loads(line)
    except ValueError:
        return None
    if not isinstance(row, dict) or "ts" not in row:
        return None
    return row


def _parse_from(f, start, size):
    """Parse complete lines in [start, size). Returns (rows, end, tail).

    `end` is the offset after the last newline; `tail` holds whatever follows
    it - a line still being appended, parsed per call but never cached, just
    as the old line iterator yielded a final line with no newline.
    """
    f.seek(start)
    data = f.read(size - start)
    rows, pos = [], 0
    while True:
        nl = data.find(b"\n", pos)
        if nl < 0:
            break
        row = _parse_line(data[pos:nl])
        if row is not None:
            rows.append((start + pos, row))
        pos = nl + 1
    fragment = _parse_line(data[pos:]) if pos < len(data) else None
    tail = [(start + pos, fragment)] if fragment is not None else []
    return rows, start + pos, tail


def _rows():
    """Every row in the read window, oldest-first, shared with the cache.

    Internal: callers here only read the dicts. read() hands out copies.
    """
    p = log_path()
    try:
        st = os.stat(p)
    except OSError:
        return []
    size = st.st_size
    window = size - MAX_READ_BYTES if size > MAX_READ_BYTES else None
    try:
        with _cache_lock, open(p, "rb") as f:
            c = _cache
            reuse = (c["path"] == p and c["end"] <= size
                     and (c["end"] < size or c["mtime"] == st.st_mtime_ns))
            if reuse and c["anchor"]:
                # Same path, not shorter - but was it rewritten rather than
                # appended to? The bytes just before the old end must match.
                f.seek(c["end"] - len(c["anchor"]))
                reuse = f.read(len(c["anchor"])) == c["anchor"]
            if not reuse:
                c.update(path=p, end=0, mtime=None, anchor=b"", rows=[])
            start = c["end"]
            if window is not None and start <= window:
                # The window start falls inside unparsed bytes: drop the line
                # the old seek landed in, exactly as before.
                f.seek(window)
                f.readline()
                start = f.tell()
            new, end, tail = _parse_from(f, start, size)
            anchor_start = max(0, end - _ANCHOR_BYTES)
            f.seek(anchor_start)
            anchor = f.read(end - anchor_start)
            # Every read has succeeded; only now is the cache advanced, so an
            # OSError above can never leave rows counted twice.
            rows = c["rows"]
            if window is not None:
                rows = [r for r in rows if r[0] > window]
            rows = rows + new
            c.update(end=end, mtime=st.st_mtime_ns, anchor=anchor, rows=rows)
            return [r for _, r in rows] + [r for _, r in tail]
    except OSError:
        return []


def read(since=None, limit=None):
    """Events oldest-first, optionally only those at or after `since` (epoch).

    Skips malformed lines rather than failing on them: an append interrupted by
    a power cut leaves a partial last line, and losing one event is much better
    than losing the reader.

    Only the last MAX_READ_BYTES are parsed. Events are appended in time order,
    so the tail is the recent history every caller actually wants, and the cost
    of a refresh stops growing with the age of the install. Repeated calls only
    parse what was appended since the last one.
    """
    rows = _rows()
    if since is not None:
        rows = [r for r in rows if not r["ts"] < since]
    if limit:
        rows = rows[-limit:]
    return [dict(r) for r in rows]


def day_start(when=None):
    """Midnight local time for the day containing `when`."""
    t = time.localtime(when if when is not None else time.time())
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))


def _stop_duration(row):
    """Elapsed seconds, or None if the field cannot describe an OBS take."""
    try:
        duration = float(row["duration"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    # No real OBS take began before 2012. An epoch stored as elapsed time
    # would put its start around 1970. Keep relative-time event streams valid.
    obs_epoch = 1325376000  # 2012-01-01 UTC
    stop = row["ts"]
    earliest = obs_epoch if stop >= obs_epoch else 0
    return duration if 0 <= duration <= stop - earliest else None


def spans(rows=None, now=None):
    """Fold the event stream into recording spans - the ribbon's whole model.

    7b: "Write the log first. The ribbon is only a rendering of
    sessions.jsonl." So this is the rendering-independent half: each span is
    one recording, carrying the idle gaps inside it and the marks on it.

        {game, start, end, live, gaps: [(s, e)], marks: [ts], path, size}

    A span with no rec_stop is `live` and ends at `now` - that's the block the
    ribbon glows. A rec_stop with no matching rec_start still produces a span
    (the log can begin mid-recording, e.g. after a crash); it just starts at
    the stop minus its recorded duration rather than being thrown away.
    """
    rows = _rows() if rows is None else rows
    now = time.time() if now is None else now
    out, current = [], None
    for row in sorted(rows, key=lambda r: r.get("ts", 0)):
        kind, ts = row.get("type"), row.get("ts", 0)
        if kind == "rec_start":
            if current:                       # a start with no stop before it
                current["end"] = ts
                out.append(current)
            current = {"game": row.get("game") or "Unknown", "start": ts,
                       "end": None, "live": True, "gaps": [], "marks": [],
                       "path": None, "size": None, "_idle": None}
        elif kind == "rec_stop" and row.get("replay"):
            # A replay save is its own clip. While a recording is open it must
            # not close that span — the real rec_stop is still coming, and
            # closing here made the ribbon end the session at the replay and
            # then count the same time again when the recording actually stopped.
            if current is None:
                duration = _stop_duration(row) or 0.0
                out.append({"game": row.get("game") or "Unknown",
                            "start": ts - duration, "end": ts, "live": False,
                            "gaps": [], "marks": [], "path": row.get("path"),
                            "size": row.get("size")})
            continue
        elif kind == "rec_stop":
            if current is None:
                duration = _stop_duration(row) or 0.0
                current = {"game": row.get("game") or "Unknown",
                           "start": ts - duration, "end": None, "live": True,
                           "gaps": [], "marks": [], "path": None, "size": None,
                           "_idle": None}
            current.update(end=ts, live=False, path=row.get("path"),
                           size=row.get("size"))
            if current["_idle"] is not None:  # idle when the recording ended
                current["gaps"].append((current["_idle"], ts))
                current["_idle"] = None
            out.append(current)
            current = None
        elif kind == "idle_in" and current is not None:
            current["_idle"] = ts
        elif kind == "idle_out" and current is not None:
            if current["_idle"] is not None:
                current["gaps"].append((current["_idle"], ts))
                current["_idle"] = None
        elif kind == "mark" and current is not None:
            current["marks"].append(ts)
    if current is not None:
        current["end"] = now
        if current["_idle"] is not None:
            current["gaps"].append((current["_idle"], now))
        out.append(current)
    for span in out:
        span.pop("_idle", None)
    return out


def span_recorded_seconds(span, now=None, window=None):
    """Seconds OBS actually wrote in this span: its extent minus idle gaps.

    A span's extent is wall clock, and it contains every idle pause inside
    the recording - time when the file is not growing at all. Anything that
    answers "how long did I record" has to take those out, or a session left
    paused over lunch reads back as an hour of footage that does not exist.

    `window` clips the answer to a (start, end) pair - the ribbon needs "of
    this span, how much landed inside today".
    """
    now = time.time() if now is None else now
    start = span.get("start") or 0
    end = span.get("end") or now
    if window:
        start = max(start, window[0])
        end = min(end, window[1])
    seconds = max(0.0, end - start)
    for gap_start, gap_end in span.get("gaps") or ():
        overlap = min(end, gap_end or now) - max(start, gap_start)
        if overlap > 0:
            seconds -= overlap
    return max(0.0, seconds)


def summarise(span_list):
    """"4h 12m recorded · 3 games · 7 marks" - the ribbon's header line.

    Idle gaps come out: this line used to read the span's wall-clock extent,
    so it counted every pause as footage.
    """
    recorded = sum(span_recorded_seconds(s) for s in span_list)
    return {"seconds": recorded,
            "games": len({s["game"] for s in span_list}),
            "marks": sum(len(s["marks"]) for s in span_list)}


def _stop_seconds_today(row, duration, span_list, window_start):
    """Seconds of a finished take that belong on today's Recorded tile.

    ``duration`` is the whole take. When the ``rec_start`` is already inside
    today's window, that whole take is today's. When it isn't, the start
    fell before midnight (or the log has no start at all) and adding
    ``duration`` raw counts yesterday's writing as today's — the tile then
    jumps the moment an overnight recording stops.
    """
    stop_ts = float(row.get("ts") or 0)
    if stop_ts <= window_start:
        return 0.0
    path = (row.get("path") or "").strip()
    match = None
    for span in span_list:
        if span.get("live"):
            continue
        if path and span.get("path") == path:
            match = span
            break
        if match is None and abs(float(span.get("end") or 0) - stop_ts) < 1.0:
            match = span
    if match is None:
        return 0.0
    if duration is not None and match["start"] >= window_start:
        # Began today (or we cannot find a span). The logged duration is
        # the figure the tile already used; a second rec_stop for the same
        # path often carries it, and that stop no longer has `started` set.
        return duration
    seconds = span_recorded_seconds(match, window=(window_start, stop_ts))
    return seconds if duration is None else min(duration, seconds)


def today():
    """The four figures the dashboard's stat tiles show (6.3).

    Every one is counted from events that were actually emitted - there is no
    fallback that invents a plausible number, so a fresh install shows zeros
    because zero is true, not because the source is missing.
    """
    since = day_start()
    rows = [r for r in _rows() if not r["ts"] < since]
    clips = culled = idle_pauses = 0
    recorded = 0.0
    bytes_written = 0
    started = None
    live_gaps = 0.0        # idle time inside the recording still in progress
    idle_since = None
    kept_by_path = {}
    kept_anon = []
    culled_paths = set()
    # spans() reads the whole log. today() only calls it when a stop has no
    # rec_start in the window, and a single call pays that once.
    span_cache = []

    def seconds_for(row, prior_start):
        duration = _stop_duration(row)
        if duration is not None and prior_start is not None and prior_start >= since:
            return duration
        if not span_cache:
            span_cache.append(spans())
        return _stop_seconds_today(row, duration, span_cache[0], since)

    def _replay_inside_take(row):
        """True when this replay save sits inside a recording, not on its own.

        ``spans()`` gives a nested replay no span of its own. An orphan
        replay (nothing was recording) becomes its own finished span, and
        that one should count its duration like any other clip.
        """
        if started is not None:
            return True
        path = (row.get("path") or "").strip()
        ts = float(row.get("ts") or 0)
        if not span_cache:
            span_cache.append(spans())
        for span in span_cache[0]:
            if (path and span.get("path") == path and not span.get("live")
                    and abs(float(span.get("end") or 0) - ts) < 1.0):
                return False
        return True

    for row in rows:
        kind = row.get("type")
        if kind == "rec_start":
            started = row.get("ts")
            live_gaps = 0.0
            idle_since = None
        elif kind == "rec_stop" and row.get("replay") and _replay_inside_take(row):
            # Inside a recording that is still going. Count the file, but not
            # its duration: that time is already in the parent take, and
            # clearing `started` here made the Recorded tile show only the
            # replay's length. A take that began before midnight has no
            # rec_start in today's rows, so `started` stays None — the replay
            # still must not be added again on top of the parent.
            clips += 1
            bytes_written += int(row.get("size") or 0)
            continue
        elif kind == "rec_stop":
            prior_start = started
            started = None
            live_gaps = 0.0
            idle_since = None
            path = (row.get("path") or "").strip()
            if row.get("culled"):
                if path:
                    if path in culled_paths:
                        continue
                    culled_paths.add(path)
                culled += 1
                # A culled clip still records time: the Recorded tile answers
                # "how long did OBS write today", not "how much survived".
                # Bytes stay kept-only so storage figures never double-count.
                recorded += seconds_for(row, prior_start)
                continue
            if path:
                kept_by_path[path] = (row, prior_start)  # last wins — later stop often has duration
            else:
                kept_anon.append((row, prior_start))
        elif kind == "idle_in":
            idle_pauses += 1
            if started is not None and idle_since is None:
                idle_since = row.get("ts")
        elif kind == "idle_out":
            if idle_since is not None:
                live_gaps += max(0.0, float(row.get("ts") or 0) - idle_since)
                idle_since = None
    for row, prior_start in list(kept_by_path.values()) + kept_anon:
        clips += 1
        recorded += seconds_for(row, prior_start)
        bytes_written += int(row.get("size") or 0)
    # A recording still in progress counts too. Without this the Recorded tile
    # read "0m today" beside "2 clips · 7.3 GB" an hour into a session, because
    # the duration only lands on rec_stop - which looked like a broken tile
    # rather than the honest "nothing has *finished* today".
    if started:
        now = time.time()
        live = now - started - live_gaps
        if idle_since is not None:   # still paused right now
            live -= max(0.0, now - idle_since)
        recorded += max(0.0, live)
    # An unclosed rec_start from before midnight is not counted up to now.
    # A crash leaves the same row as a recording that is genuinely still
    # going, and treating it as live made the tile climb all day with
    # nothing writing. The minutes since midnight land when the rec_stop
    # does, clipped so yesterday stays out.
    return {"clips": clips, "recorded_seconds": recorded, "bytes": bytes_written,
            "culled": culled, "idle_pauses": idle_pauses}
