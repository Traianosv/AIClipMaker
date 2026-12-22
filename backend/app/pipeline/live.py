"""Record a stream that is still running, piece by piece (YouTube from its start, Twitch/Kick through HLS).

Each piece is a small MP4 (stream copy, no re-encode) and live.ffconcat lists them in order. ffmpeg reads that list
like one ordinary video, so previews, Studio and exports work while the stream is still being recorded."""
from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urljoin

import httpx

from ..settings import FFMPEG, FFPROBE

log = logging.getLogger("live")

URL_RE = re.compile(r"https?://((www\.|m\.)?youtube\.com/(watch\?v=|live/|@[^/\s]+(/live)?/?$|channel/[^/\s]+/live)|youtu\.be/[\w\-]{6,}"
                    r"|(www\.|m\.)?twitch\.tv/\w+|(www\.)?kick\.com/[\w\-]+)", re.I)
LIST = "live.ffconcat"
PIECE_S = 24.0            # at the live edge: one piece about every 24 s
CATCH_UP_S = 120.0        # while catching up with the past: bigger pieces, 8 parallel downloads
MAX_BACK_S = 6 * 3600     # how far back "from the start" reaches
MAX_TOTAL_S = 12 * 3600
MIN_FREE = 3 * 1024**3    # stop recording before the disk fills up


class LiveError(RuntimeError):
    pass


def _extract(url: str, from_start: bool) -> dict:
    import yt_dlp
    opts = {"quiet": True, "no_warnings": True, "noplaylist": True, "js_runtimes": {"node": {}},
            "live_from_start": from_start, "format": "b[height<=1080][vcodec^=avc1]/b[height<=1080]/b/bv*+ba"}
    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(url, download=False)


def open_stream(url: str, from_start: bool) -> dict:
    """Stream details from yt-dlp. YouTube always comes as numbered fragments, which can be fetched from any moment."""
    import yt_dlp
    youtube = "youtu" in url.split("/")[2].lower()
    try:
        info = _extract(url, from_start or youtube)
    except yt_dlp.utils.DownloadError as e:
        msg = str(e).replace("ERROR: ", "")
        if from_start and not youtube and "from the start" in msg:      # the streamer keeps no VOD
            return {**open_stream(url, False), "no_past": True}
        if any(k in msg for k in ("not currently live", "will begin", "offline", "Premieres")):
            raise LiveError("This channel is not live right now.") from e
        if "403" in msg:
            raise LiveError(f"{url.split('/')[2]} refused the connection. It sometimes blocks apps for a while: try again later.") from e
        raise LiveError("Could not open this stream: " + msg[:300]) from e
    if not info.get("is_live"):
        raise LiveError("This video is not live. Use the YouTube URL tab for videos that have finished.")
    return info


def parse_playlist(text: str, base: str) -> dict:
    """The parts of an HLS media playlist we need: [(sequence, url, seconds)], init segment, ended."""
    seq, dur, ad, init, segs = 0, 0.0, False, None, []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            seq = int(line.split(":")[1])
        elif line.startswith("#EXTINF:"):
            length, _, title = line[8:].partition(",")
            dur, ad = float(length), title.startswith("Amazon")         # Twitch marks its ad segments like this
        elif line.startswith("#EXT-X-MAP:"):
            m = re.search(r'URI="([^"]+)"', line)
            init = urljoin(base, m.group(1)) if m else None
        elif line.startswith("#EXT-X-KEY:") and "METHOD=NONE" not in line:
            raise LiveError("This stream is encrypted and cannot be recorded.")
        elif line and not line.startswith("#"):
            if not ad:
                segs.append((seq, urljoin(base, line), dur))
            seq += 1
    return {"segments": segs, "init": init, "ended": "#EXT-X-ENDLIST" in text}


class Recorder:
    """Records in its own thread until stop(), the end of the stream, or a limit. `reason` says why it ended."""

    def __init__(self, url: str, out: Path, from_start: bool):
        self.url, self.out, self.from_start = url, out, from_start
        self.pieces: list[dict] = []          # {"file", "start", "dur"}
        self.behind = 0.0                     # seconds of the stream not downloaded yet
        self.reason: str | None = None        # stopped | ended | disk | limit | error | interrupted
        self.error = ""
        self.info: dict = {}
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        out.mkdir(parents=True, exist_ok=True)

    # ---------------------------------------------------------------- state
    @property
    def path(self) -> Path:
        return self.out / LIST

    @property
    def duration(self) -> float:
        with self._lock:
            return self.pieces[-1]["start"] + self.pieces[-1]["dur"] if self.pieces else 0.0

    @property
    def running(self) -> bool:
        return self.reason is None

    def load(self) -> bool:
        """Pick up what an earlier, interrupted run recorded (nothing more is recorded)."""
        f = self.out / "pieces.json"
        if not f.exists():
            return False
        self.pieces = [p for p in json.loads(f.read_text()) if (self.out / p["file"]).exists()]
        if self.pieces:
            self.reason = "interrupted"
        return bool(self.pieces)

    def start(self) -> None:
        self.info = open_stream(self.url, self.from_start)
        if self._fragment_formats():           # a channel link can point to another stream later: stay with this one
            self.url = f"https://www.youtube.com/watch?v={self.info['id']}"
        self._thread = threading.Thread(target=self._run, daemon=True, name="live-recorder")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _write_list(self, path: Path, pieces: list[dict]) -> None:
        tmp = path.with_suffix(".tmp")
        tmp.write_text("ffconcat version 1.0\n" + "".join(f"file {p['file']}\nduration {p['dur']:.6f}\n" for p in pieces))
        tmp.replace(path)

    def window(self, a: float, b: float) -> tuple[Path, float, float]:
        """A list with only the pieces that cover a..b: (path, where it starts, its length)."""
        with self._lock:
            sel = [p for p in self.pieces if p["start"] + p["dur"] > a and p["start"] < b]
        path = self.out / "window.ffconcat"
        self._write_list(path, sel)
        return path, sel[0]["start"], sel[-1]["start"] + sel[-1]["dur"] - sel[0]["start"]

    # ---------------------------------------------------------------- recording
    def _run(self) -> None:
        awake = subprocess.Popen(["caffeinate", "-i"]) if shutil.which("caffeinate") else None    # a sleeping Mac records nothing
        try:
            with httpx.Client(timeout=30, follow_redirects=True, headers=self.info.get("http_headers")) as http, \
                 ThreadPoolExecutor(8) as pool:
                self.http, self.pool = http, pool
                reason = self._fragments() if self._fragment_formats() else self._hls()
            self.reason = reason
        except Exception as e:
            log.exception("recording failed")
            self.error, self.reason = str(e)[:300], "error"
        finally:
            if awake:
                awake.terminate()
        log.info("recording ended: %s, %.0f s", self.reason, self.duration)

    def _limit(self) -> str | None:
        if self._stop.is_set():
            return "stopped"
        if shutil.disk_usage(self.out).free < MIN_FREE:
            return "disk"
        return "limit" if self.duration >= MAX_TOTAL_S else None

    def _add(self, *tracks: bytes) -> None:
        """Write one piece from raw media bytes (one muxed track, or video and audio)."""
        name = f"p{len(self.pieces):05d}.mp4"
        raws = [self.out / f"raw{n}.bin" for n in range(len(tracks))]
        try:
            args = []
            for f, data in zip(raws, tracks):
                f.write_bytes(data)
                args += ["-i", str(f)]
            maps = ["-map", "0:v:0", "-map", "1:a:0"] if len(tracks) > 1 else ["-map", "0:v:0", "-map", "0:a:0?"]
            r = subprocess.run([FFMPEG, "-y", "-nostdin", "-v", "error", *args, *maps, "-c", "copy", "-movflags", "+faststart",
                                str(self.out / name)], capture_output=True)
            p = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=duration", "-of", "csv=p=0",
                                str(self.out / name)], capture_output=True, text=True)
            dur = float((p.stdout.strip().rstrip(",") or "0").replace("N/A", "0"))
        finally:
            for f in raws:
                f.unlink(missing_ok=True)
        if dur <= 0.2:
            log.warning("skipped a broken piece: %s", r.stderr.decode("utf-8", "replace")[-200:])
            (self.out / name).unlink(missing_ok=True)
            return
        start = self.duration
        with self._lock:
            self.pieces.append({"file": name, "start": start, "dur": dur})
            pieces = list(self.pieces)
        self._write_list(self.path, pieces)
        tmp = self.out / "pieces.tmp"
        tmp.write_text(json.dumps(pieces))
        tmp.replace(self.out / "pieces.json")

    def _get(self, url: str) -> bytes | None:
        for wait in (0.5, 2, 4):
            try:
                r = self.http.get(url)
                if r.status_code == 200 and r.content:
                    return r.content
                if r.status_code in (403, 410):
                    return None
            except httpx.HTTPError:
                pass
            if self._stop.wait(wait):
                return None
        return None

    def _still_live(self) -> bool:
        """Ask again: fresh links while the stream is on, False once it has ended."""
        for wait in (0, 10, 30):          # a short network drop must not end the recording
            if self._stop.wait(wait):
                return True
            try:
                self.info = open_stream(self.url, self.from_start and not self.info.get("no_past"))
                return True
            except LiveError as e:
                last = str(e)
                if "not live" in last:
                    return False
        raise LiveError(last)

    # YouTube: numbered fragments, any of them can be fetched at any time
    def _fragment_formats(self) -> tuple[dict, dict] | None:
        fs = [f for f in self.info.get("formats") or [] if f.get("is_from_start") and f.get("target_duration") and f.get("url")]
        video = [f for f in fs if str(f.get("vcodec")).startswith("avc1") and (f.get("height") or 0) <= 1080]
        audio = [f for f in fs if str(f.get("acodec")).startswith("mp4a") and f.get("vcodec") == "none"]
        if not video or not audio:
            return None
        return max(video, key=lambda f: (f.get("height") or 0, f.get("tbr") or 0)), max(audio, key=lambda f: f.get("tbr") or f.get("abr") or 0)

    def _fragments(self) -> str:
        v, a = self._fragment_formats()
        step = float(v["target_duration"])
        nxt: int | None = None
        quiet = time.time()
        misses = 0
        while True:
            if why := self._limit():
                return why
            try:
                head = int(self.http.head(v["url"]).headers["x-head-seqnum"])
            except (httpx.HTTPError, KeyError, ValueError):
                head = -1
            if nxt is None and head >= 0:
                back = MAX_BACK_S if self.from_start else 60
                nxt = max(0, head - int(back / step))
            have = head - (nxt or 0)           # the newest fragment may still be filling: leave it for the next round
            self.behind = max(0.0, have * step)
            if head < 0 or have * step < PIECE_S:
                if time.time() - quiet > 75:
                    if not self._still_live():
                        if have > 0:
                            self._fetch(v, a, range(nxt, head + 1))
                        return "ended"
                    v, a = self._fragment_formats() or (v, a)
                    quiet = time.time()
                self._stop.wait(4)
                continue
            quiet = time.time()
            n = max(1, min(have, int(CATCH_UP_S / step)))
            if self._fetch(v, a, range(nxt, nxt + n)):
                nxt, misses = nxt + n, 0
                continue
            misses += 1                        # links expire after some hours: get new ones, then give up on this part
            if not self._still_live():
                return "ended"
            v, a = self._fragment_formats() or (v, a)
            if misses >= 3:
                nxt, misses = nxt + n, 0

    def _fetch(self, v: dict, a: dict, seqs: range) -> bool:
        def one(job: tuple[str, int]) -> bytes | None:
            return self._get(f"{job[0]}&sq={job[1]}")
        got = list(self.pool.map(one, [(f["url"], s) for f in (v, a) for s in seqs]))
        n = len(seqs)
        pairs = [(x, y) for x, y in zip(got[:n], got[n:]) if x and y]
        if len(pairs) < n * 0.8:
            return False
        self._add(b"".join(x for x, _ in pairs), b"".join(y for _, y in pairs))
        return True

    # Twitch, Kick: a playlist that keeps growing (or sliding)
    def _hls(self) -> str:
        if self.info.get("requested_formats") or not self.info.get("url"):
            raise LiveError("This stream has no format that can be recorded.")
        done = -1
        quiet = time.time()
        while True:
            if why := self._limit():
                return why
            try:
                r = self.http.get(self.info["url"])
                pl = parse_playlist(r.text, str(r.url)) if r.status_code == 200 else None
            except httpx.HTTPError:
                pl = None
            if pl and pl["segments"] and pl["segments"][-1][0] < done:
                done = -1                      # a new session numbers its segments from the beginning
            segs = [s for s in pl["segments"] if s[0] > done] if pl else []
            if done < 0 and segs:
                left = MAX_BACK_S
                keep = []
                for s in reversed(segs):
                    left -= s[2]
                    if left < 0:
                        break
                    keep.append(s)
                segs = keep[::-1]
            total = sum(s[2] for s in segs)
            self.behind = total
            if total < PIECE_S and not (pl and pl["ended"] and segs):
                if (pl and pl["ended"]) or time.time() - quiet > 60:
                    if not self._still_live():
                        return "ended"
                    quiet = time.time()
                self._stop.wait(4)
                continue
            quiet = time.time()
            batch, length = [], 0.0
            for s in segs:
                if batch and length >= CATCH_UP_S:
                    break
                batch.append(s)
                length += s[2]
            parts = [p for p in self.pool.map(self._get, [s[1] for s in batch]) if p]
            done = batch[-1][0]
            if parts:
                init = (self._get(pl["init"]) or b"") if pl["init"] else b""
                self._add(init + b"".join(parts))
