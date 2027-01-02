"""A copy of each video of a work that Instagram accepts: phones film in 4K, Instagram takes at most 1920 pixels and
25 Mbit/s, and the service can hand over at most 32 MB at once. Made once, in the background, right after the upload
(ig_muzayede.on_video), and kept beside the original as market/<work>/<video>.ig.mp4. The site keeps showing the original.
"""
import os, re, subprocess, tempfile, time

from google.api_core.exceptions import PreconditionFailed

MAX_SEC, MAX_BITS = 60, 28 * 1024 * 1024 * 8   # a video in a carousel: a minute at most; the copy always fits one answer
BUSY_SEC = 1700                                 # a copy begun longer ago than this was cut off: begun again


def path(lid, vid):
    return f"market/{lid}/{vid}.ig.mp4"


def busy_path(lid, vid):
    return f"market/{lid}/{vid}.ig.busy"


def ready(bucket, lid, vid):
    return bool(bucket.get_blob(path(lid, vid)))


def busy(bucket, lid, vid):
    b = bucket.get_blob(busy_path(lid, vid))
    return bool(b) and time.time() - float(b.download_as_bytes() or 0) < BUSY_SEC


def _claim(bucket, lid, vid):
    """True when this copy is ours to make: two requests never make the same one."""
    old = bucket.get_blob(busy_path(lid, vid))
    if old and busy(bucket, lid, vid):
        return False
    try:
        bucket.blob(busy_path(lid, vid)).upload_from_string(str(time.time()).encode(), content_type="text/plain",
                                                            if_generation_match=old.generation if old else 0)
        return True
    except PreconditionFailed:
        return False


def _ffmpeg():
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def probe(exe, src):
    """(seconds, filmed in HDR that looks grey elsewhere)."""
    e = subprocess.run([exe, "-hide_banner", "-nostdin", "-i", src], capture_output=True, text=True, errors="replace", timeout=60).stderr
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", e)
    return (int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else 0), "smpte2084" in e


def command(exe, src, out, sec, pq):
    rate = int(min(8_000_000, MAX_BITS / max(1, min(sec or MAX_SEC, MAX_SEC)) * .9 - 128_000))
    vf = "scale='if(gt(iw,ih),min(1920,iw),min(1080,iw))':-2:flags=fast_bilinear"
    vf += (",zscale=t=linear:npl=203,format=gbrpf32le,zscale=p=bt709,tonemap=mobius:desat=0,zscale=t=bt709:m=bt709:r=tv" if pq
           else ":out_color_matrix=bt709:out_range=tv") + ",format=yuv420p,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709"
    return [exe, "-y", "-v", "error", "-nostdin", "-threads", "2", "-t", str(MAX_SEC), "-i", src, "-map", "0:v:0", "-map", "0:a:0?",
            "-vf", vf, "-fpsmax", "30", "-c:v", "libx264", "-preset", "superfast", "-threads", "2", "-crf", "20",
            "-maxrate", str(rate), "-bufsize", str(rate), "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
            "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2", "-map_metadata", "-1", "-movflags", "+faststart", out]


def make(bucket, lid, vid):
    """Makes the copy if there is none. Answers "ready", "busy" (another request is at it) or "failed"."""
    if ready(bucket, lid, vid):
        return "ready"
    blob = bucket.get_blob(f"market/{lid}/{vid}.video")
    if not blob or not _claim(bucket, lid, vid):
        return "busy" if blob else "failed"
    t = time.time()
    try:
        with tempfile.TemporaryDirectory() as d:
            src, out = os.path.join(d, "in"), os.path.join(d, "out.mp4")
            with open(src, "wb") as f:
                for a in range(0, blob.size, 16 * 1024 * 1024):
                    f.write(blob.download_as_bytes(start=a, end=min(a + 16 * 1024 * 1024, blob.size) - 1))
            exe = _ffmpeg()
            r = subprocess.run(command(exe, src, out, *probe(exe, src)), capture_output=True, text=True, errors="replace", timeout=BUSY_SEC - 60)
            if r.returncode or not os.path.exists(out) or not os.path.getsize(out):
                raise RuntimeError(r.stderr[-300:] or "no output")
            with open(out, "rb") as f:
                raw = f.read()
        if not bucket.get_blob(f"market/{lid}/{vid}.video"):   # the video was deleted meanwhile
            return "failed"
        bucket.blob(path(lid, vid)).upload_from_string(raw, content_type="video/mp4")
        print("video copy:", lid, vid, f"{blob.size / 1e6:.0f} MB to {len(raw) / 1e6:.0f} MB in {time.time() - t:.0f} s", flush=True)
        return "ready"
    except Exception as e:
        print("video copy failed:", lid, vid, str(e)[:300], flush=True)
        return "failed"
    finally:
        b = bucket.blob(busy_path(lid, vid))
        if b.exists():
            b.delete()
