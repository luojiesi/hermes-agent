"""
Bilibili video casting to LG webOS TV.

Pipeline: yt-dlp extract URLs → ffmpeg remux to fragmented MP4 → HTTP serve → push to TV.
Supports "download while playing" via fragmented MP4 (no moov atom needed at EOF).

Usage (from Hermes tools):
    bilibili_cast("https://www.bilibili.com/video/BVxxxxx", tv_name="Game Room")
"""

import json
import logging
import os
import signal
import socket
import subprocess
import threading
import time
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import quote

logger = logging.getLogger(__name__)

CACHE_DIR = Path.home() / ".hermes/bilibili_cache"
COOKIE_FILE = Path.home() / ".hermes/bilibili_cookies.txt"
HTTP_PORT = 9234  # Port for serving video to TV

# --- Cookie management ---

def has_cookies() -> bool:
    """Check if Bilibili cookies file exists."""
    return COOKIE_FILE.exists() and COOKIE_FILE.stat().st_size > 100


def export_cookies_from_browser(browser: str = "chrome") -> bool:
    """Export Bilibili cookies from browser using yt-dlp."""
    try:
        r = subprocess.run(
            ["yt-dlp", "--cookies-from-browser", browser,
             "--cookies", str(COOKIE_FILE),
             "--skip-download", "https://www.bilibili.com"],
            capture_output=True, text=True, timeout=30,
        )
        return COOKIE_FILE.exists()
    except Exception as e:
        logger.error("Failed to export cookies: %s", e)
        return False


# --- Video extraction ---

def extract_streams(url: str) -> dict:
    """Extract video info and stream URLs from Bilibili.

    Returns dict with:
        title, duration, video_url, audio_url, thumbnail,
        format_note, width, height, fps, expire_time
    """
    cmd = [
        "yt-dlp",
        "--dump-json",
        "-f", "bestvideo+bestaudio/best",
    ]
    if has_cookies():
        cmd.extend(["--cookies", str(COOKIE_FILE)])
    cmd.append(url)

    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError(f"yt-dlp failed: {r.stderr[:500]}")

    info = json.loads(r.stdout)

    # Find video and audio URLs from requested_formats
    video_url = None
    audio_url = None
    format_note = ""
    width = height = fps = 0

    requested = info.get("requested_formats", [])
    if requested:
        for fmt in requested:
            if fmt.get("video_ext", "none") != "none" and fmt.get("vcodec", "none") != "none":
                video_url = fmt["url"]
                format_note = fmt.get("format_note", "")
                width = fmt.get("width", 0)
                height = fmt.get("height", 0)
                fps = fmt.get("fps", 0)
            elif fmt.get("audio_ext", "none") != "none" or fmt.get("acodec", "none") != "none":
                audio_url = fmt["url"]
    else:
        # Single format (already merged or non-DASH)
        video_url = info.get("url")

    # Try to extract CDN URL expiry (deadline param)
    expire_time = None
    if video_url and "deadline=" in video_url:
        try:
            deadline_str = video_url.split("deadline=")[1].split("&")[0]
            expire_time = int(deadline_str)
        except (ValueError, IndexError):
            pass

    return {
        "title": info.get("title", "Unknown"),
        "duration": info.get("duration", 0),
        "video_url": video_url,
        "audio_url": audio_url,
        "thumbnail": info.get("thumbnail"),
        "format_note": format_note,
        "width": width,
        "height": height,
        "fps": fps,
        "expire_time": expire_time,
        "webpage_url": info.get("webpage_url", url),
    }


# --- ffmpeg remux ---

def start_ffmpeg_remux(video_url: str, audio_url: str, output_path: str) -> subprocess.Popen:
    """Start ffmpeg to remux Bilibili DASH streams into fragmented MP4.

    Uses -movflags frag_keyframe+empty_moov so the file is playable
    from the start without needing the full file.

    Returns the Popen object (process runs in background).
    """
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "warning"]

    # Input: video stream with Referer header
    cmd.extend([
        "-headers", "Referer: https://www.bilibili.com/\r\nUser-Agent: Mozilla/5.0\r\n",
        "-i", video_url,
    ])

    # Input: audio stream with Referer header (if separate)
    if audio_url:
        cmd.extend([
            "-headers", "Referer: https://www.bilibili.com/\r\nUser-Agent: Mozilla/5.0\r\n",
            "-i", audio_url,
        ])

    # Output: fragmented MP4
    cmd.extend([
        "-c", "copy",  # No transcoding
        "-movflags", "frag_keyframe+empty_moov+default_base_moof",
        "-f", "mp4",
        output_path,
    ])

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return proc


# --- HTTP server for serving video to TV ---

class StreamingHandler(BaseHTTPRequestHandler):
    """HTTP handler that serves a file that may still be growing (being written by ffmpeg)."""

    video_path = None  # Set by the server before starting
    _file_complete = False  # Set to True when ffmpeg finishes

    def do_GET(self):
        if self.path == "/status":
            self._serve_status()
            return

        if not self.video_path or not os.path.exists(self.video_path):
            self.send_error(404, "No video available")
            return

        file_size = os.path.getsize(self.video_path)
        if file_size == 0:
            self.send_error(503, "Video not ready yet")
            return

        # Handle Range requests (for seeking in already-downloaded portion)
        range_header = self.headers.get("Range")
        if range_header and range_header.startswith("bytes="):
            self._serve_range(range_header, file_size)
        else:
            self._serve_full(file_size)

    def _serve_full(self, initial_size: int):
        """Serve the full file, following growth if ffmpeg is still writing."""
        self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        # Don't send Content-Length — file is still growing
        if self._file_complete:
            self.send_header("Content-Length", str(os.path.getsize(self.video_path)))
        else:
            self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

        self._stream_file(0)

    def _serve_range(self, range_header: str, file_size: int):
        """Handle HTTP Range request for seeking."""
        try:
            range_spec = range_header.replace("bytes=", "")
            start, end = range_spec.split("-")
            start = int(start) if start else 0
            # For growing file, use current size
            current_size = os.path.getsize(self.video_path)
            end = int(end) if end else current_size - 1
            end = min(end, current_size - 1)

            length = end - start + 1
            self.send_response(206)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Range", f"bytes {start}-{end}/{current_size}")
            self.send_header("Content-Length", str(length))
            self.end_headers()

            with open(self.video_path, "rb") as f:
                f.seek(start)
                remaining = length
                while remaining > 0:
                    chunk_size = min(65536, remaining)
                    data = f.read(chunk_size)
                    if not data:
                        break
                    self.wfile.write(data)
                    remaining -= len(data)
        except Exception as e:
            logger.error("Range request error: %s", e)
            self.send_error(500, str(e))

    def _stream_file(self, start_pos: int):
        """Stream file from start_pos, following growth until complete."""
        try:
            with open(self.video_path, "rb") as f:
                f.seek(start_pos)
                while True:
                    data = f.read(65536)
                    if data:
                        try:
                            if not self._file_complete:
                                # Chunked transfer
                                chunk_header = f"{len(data):x}\r\n".encode()
                                self.wfile.write(chunk_header)
                                self.wfile.write(data)
                                self.wfile.write(b"\r\n")
                            else:
                                self.wfile.write(data)
                            self.wfile.flush()
                        except (BrokenPipeError, ConnectionResetError):
                            return
                    elif self._file_complete:
                        # File done growing, send final chunk
                        if not self._file_complete:
                            pass
                        try:
                            self.wfile.write(b"0\r\n\r\n")
                            self.wfile.flush()
                        except (BrokenPipeError, ConnectionResetError):
                            pass
                        return
                    else:
                        # File still growing, wait for more data
                        time.sleep(0.3)
        except Exception as e:
            logger.error("Stream error: %s", e)

    def _serve_status(self):
        """Return JSON status of current cast session."""
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        status = {
            "video_path": str(self.video_path),
            "file_exists": os.path.exists(self.video_path) if self.video_path else False,
            "file_size": os.path.getsize(self.video_path) if self.video_path and os.path.exists(self.video_path) else 0,
            "complete": self._file_complete,
        }
        self.wfile.write(json.dumps(status).encode())

    def log_message(self, format, *args):
        """Suppress default request logging."""
        pass


def get_lan_ip() -> str:
    """Get the LAN IP address of this machine."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.168.1.1", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "192.168.1.155"


# --- Session management ---

_current_session = {
    "ffmpeg_proc": None,
    "http_server": None,
    "http_thread": None,
    "video_path": None,
    "info": None,
}


def stop_current_session():
    """Stop any running cast session."""
    if _current_session["ffmpeg_proc"]:
        try:
            _current_session["ffmpeg_proc"].terminate()
            _current_session["ffmpeg_proc"].wait(timeout=5)
        except Exception:
            try:
                _current_session["ffmpeg_proc"].kill()
            except Exception:
                pass
        _current_session["ffmpeg_proc"] = None

    if _current_session["http_server"]:
        try:
            _current_session["http_server"].shutdown()
        except Exception:
            pass
        _current_session["http_server"] = None

    _current_session["http_thread"] = None


def cast_to_tv(url: str, tv_name: str = "Game Room", tv_ip: str = None) -> dict:
    """Cast a Bilibili video to an LG webOS TV.

    Args:
        url: Bilibili video URL (BV/AV/ep/ss format)
        tv_name: TV name for display (used to find IP from device cache)
        tv_ip: Direct TV IP (overrides tv_name lookup)

    Returns:
        dict with status, title, quality info, stream URL
    """
    # Stop any existing session
    stop_current_session()

    # Resolve TV IP
    if not tv_ip:
        try:
            from tools.device_scanner import get_device_ip
            tv_ip = get_device_ip("lgtv", tv_name)
        except Exception:
            pass
        if not tv_ip:
            # Fallback to hardcoded
            tv_ip = "192.168.1.135"

    # Create cache dir
    CACHE_DIR.mkdir(parents=True, exist_ok=True)

    # Extract stream info
    info = extract_streams(url)
    if not info["video_url"]:
        return {"error": "Failed to extract video URL", "info": info}

    _current_session["info"] = info

    # Prepare output file
    safe_title = "".join(c if c.isalnum() or c in " -_" else "_" for c in info["title"])[:80]
    video_path = str(CACHE_DIR / f"{safe_title}.mp4")
    _current_session["video_path"] = video_path

    # Remove old file if exists
    if os.path.exists(video_path):
        os.remove(video_path)

    # Start ffmpeg remux
    ffmpeg_proc = start_ffmpeg_remux(info["video_url"], info["audio_url"], video_path)
    _current_session["ffmpeg_proc"] = ffmpeg_proc

    # Wait for ffmpeg to start writing
    for _ in range(30):  # Wait up to 15 seconds
        if os.path.exists(video_path) and os.path.getsize(video_path) > 0:
            break
        time.sleep(0.5)
        # Check if ffmpeg died
        if ffmpeg_proc.poll() is not None:
            stderr = ffmpeg_proc.stderr.read().decode() if ffmpeg_proc.stderr else ""
            return {"error": f"ffmpeg failed to start: {stderr[:500]}"}

    if not os.path.exists(video_path) or os.path.getsize(video_path) == 0:
        return {"error": "ffmpeg did not produce output in time"}

    # Start HTTP server
    StreamingHandler.video_path = video_path
    StreamingHandler._file_complete = False

    httpd = HTTPServer(("0.0.0.0", HTTP_PORT), StreamingHandler)
    _current_session["http_server"] = httpd

    server_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    server_thread.start()
    _current_session["http_thread"] = server_thread

    # Monitor ffmpeg completion in background
    def monitor_ffmpeg():
        ffmpeg_proc.wait()
        StreamingHandler._file_complete = True
        logger.info("ffmpeg finished, file complete: %s", video_path)

    threading.Thread(target=monitor_ffmpeg, daemon=True).start()

    # Build the stream URL
    lan_ip = get_lan_ip()
    stream_url = f"http://{lan_ip}:{HTTP_PORT}/stream.mp4"

    # Push to TV via SSAP
    try:
        from pywebostv.connection import WebOSClient

        key_path = Path.home() / ".hermes/smart_home/lgtv_keys.json"
        keys = json.loads(key_path.read_text()) if key_path.exists() else {}

        store = {}
        if tv_ip in keys:
            store = {"client_key": keys[tv_ip]}

        client = WebOSClient(tv_ip, secure=True)
        client.connect()
        for status in client.register(store):
            pass

        # Try media.viewer/open
        q = client.send_message("request", "ssap://media.viewer/open", {
            "target": stream_url,
            "title": info["title"],
            "mimeType": "video/mp4",
        }, get_queue=True)
        resp = q.get(timeout=10)

        tv_result = resp
    except Exception as e:
        tv_result = {"error": str(e)}

    # Build expire info
    expire_info = ""
    if info["expire_time"]:
        remaining_min = (info["expire_time"] - time.time()) / 60
        expire_info = f"{remaining_min:.0f} min"

    return {
        "success": True,
        "title": info["title"],
        "quality": f"{info['width']}x{info['height']} {info['format_note']} {info['fps']}fps",
        "duration": info["duration"],
        "stream_url": stream_url,
        "cdn_expires_in": expire_info,
        "tv_response": tv_result,
        "cookies_used": has_cookies(),
    }


def get_cast_status() -> dict:
    """Get status of current casting session."""
    if not _current_session["video_path"]:
        return {"active": False}

    video_path = _current_session["video_path"]
    ffmpeg_proc = _current_session["ffmpeg_proc"]

    return {
        "active": True,
        "title": _current_session["info"]["title"] if _current_session["info"] else None,
        "file_size_mb": round(os.path.getsize(video_path) / 1024 / 1024, 1) if os.path.exists(video_path) else 0,
        "ffmpeg_running": ffmpeg_proc.poll() is None if ffmpeg_proc else False,
        "complete": StreamingHandler._file_complete,
        "stream_url": f"http://{get_lan_ip()}:{HTTP_PORT}/stream.mp4",
    }


def stop_cast():
    """Stop the current cast session and clean up."""
    stop_current_session()
    return {"success": True, "message": "Cast session stopped"}


# --- CLI test ---

if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("Usage: python bilibili_cast.py <bilibili_url> [tv_ip]")
        sys.exit(1)

    url = sys.argv[1]
    tv_ip = sys.argv[2] if len(sys.argv) > 2 else None

    print("Extracting streams...")
    info = extract_streams(url)
    print(f"Title: {info['title']}")
    print(f"Quality: {info['width']}x{info['height']} {info['format_note']}")
    print(f"Duration: {info['duration']}s")
    print(f"Video URL: {info['video_url'][:100]}...")
    print(f"Audio URL: {info['audio_url'][:100] if info['audio_url'] else 'N/A'}...")

    if tv_ip:
        print(f"\nCasting to {tv_ip}...")
        result = cast_to_tv(url, tv_ip=tv_ip)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        print("\nPress Ctrl+C to stop")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            stop_cast()
    else:
        print("\nDry run (no TV IP provided). Use: python bilibili_cast.py <url> <tv_ip>")
