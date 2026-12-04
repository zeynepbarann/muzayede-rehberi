"""Picture embeddings for Görselle ara, shared by the indexing job and the search service.

DINOv2 (facebook/dinov2-small) turns a picture into 768 numbers that stay close for the same artwork across photographs:
another camera, glare, a colour cast, slight blur, a tilted phone, a frame or wall around it. Two pictures of the same
work score near 1, unrelated works much lower.

Stored in the bucket as state/vis/<parts>-<part>.bin: b"VIS1", the vector length (uint16), then for every picture its
8-byte name and the vector as float16. Each part holds the pictures whose name falls to it (name mod parts), so several
job tasks can fill the index side by side.
"""
import io, struct

import numpy as np
import torch
from PIL import Image, ImageFile, ImageFilter, ImageOps
from transformers import AutoModel

ImageFile.LOAD_TRUNCATED_IMAGES = True
Image.MAX_IMAGE_PIXELS = 120_000_000
MODEL = "facebook/dinov2-small"
SIDE = 224
DIM = 768
MEAN = np.array([0.485, 0.456, 0.406], np.float32)
STD = np.array([0.229, 0.224, 0.225], np.float32)
_model = None


def model():
    global _model
    if _model is None:
        _model = AutoModel.from_pretrained(MODEL).eval()
    return _model


def open_rgb(data, draft=SIDE * 2):
    im = Image.open(io.BytesIO(data))
    if im.format == "JPEG":
        im.draft("RGB", (draft, draft))   # decode a small copy straight from the file: much faster for big pictures
    im = ImageOps.exif_transpose(im)
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
        bg.alpha_composite(im)
        im = bg
    return im.convert("RGB")


def tensor(im):
    a = np.asarray(im.resize((SIDE, SIDE), Image.BICUBIC), np.float32) / 255.0
    return ((a - MEAN) / STD).transpose(2, 0, 1)


def embed(images):
    """L2-normalised float32 vectors, one per PIL picture."""
    x = torch.from_numpy(np.stack([tensor(im) for im in images]))
    with torch.inference_mode():
        h = model()(pixel_values=x).last_hidden_state
        cls = torch.nn.functional.normalize(h[:, 0], dim=-1)
        pat = torch.nn.functional.normalize(h[:, 1:].mean(1), dim=-1)
        v = torch.nn.functional.normalize(torch.cat([cls, pat], -1), dim=-1)
    return v.numpy()


def content_box(im):
    """Where the picture is inside a photo: trims the wall, page or screen around it (the area that differs from the
    border colour), keeping a small margin."""
    small = im.resize((160, int(160 * im.height / im.width) or 1)) if im.width >= im.height else im.resize((int(160 * im.width / im.height) or 1, 160))
    a = np.asarray(small.filter(ImageFilter.MedianFilter(3)), np.float32)
    h, w = a.shape[:2]
    edge = np.concatenate([a[:2].reshape(-1, 3), a[-2:].reshape(-1, 3), a[:, :2].reshape(-1, 3), a[:, -2:].reshape(-1, 3)])
    d = np.sqrt(((a - np.median(edge, 0)) ** 2).sum(2)) > 38
    rows, cols = np.where(d.mean(1) > 0.25)[0], np.where(d.mean(0) > 0.25)[0]
    if len(rows) < h * 0.2 or len(cols) < w * 0.2:
        return None
    y0, y1, x0, x1 = rows[0], rows[-1] + 1, cols[0], cols[-1] + 1
    if (y1 - y0) * (x1 - x0) > 0.92 * h * w:
        return None
    k = im.width / w
    m = 1
    return (max(0, int((x0 - m) * k)), max(0, int((y0 - m) * k)), min(im.width, int((x1 + m) * k)), min(im.height, int((y1 + m) * k)))


def balance(im):
    """Grey-world white balance: takes out the colour of the light (a warm lamp, blue daylight, a yellowed page)."""
    a = np.asarray(im, np.float32)
    m = a.reshape(-1, 3).mean(0)
    a = a * (m.mean() / np.maximum(m, 1))
    return ImageOps.autocontrast(Image.fromarray(np.clip(a, 0, 255).astype(np.uint8)), cutoff=1)


def views(im):
    """The visitor's photo as several crops: the whole photo, the picture inside it, and tighter centres of that, each
    also with levelled colours, and with the light's colour taken out. So a wall, a frame, a screen edge, a colour cast
    or a warm lamp does not hide the match."""
    base = [im]
    b = content_box(im)
    if b:
        base.append(im.crop(b))
    out = []
    for v in base:
        for k in (0, 0.06, 0.14):
            w, h = v.size
            c = v.crop((int(w * k), int(h * k), int(w * (1 - k)), int(h * (1 - k)))) if k else v
            out.append(c)
            out.append(ImageOps.autocontrast(c, cutoff=1))
        out.append(balance(v))
    return out


def more_views(im):
    """For a second, wider look: the photo turned on its side or upside down, and windows over it for a small work on
    a wall or a page."""
    b = content_box(im)
    main = im.crop(b) if b else im
    out = [main.rotate(a, expand=True) for a in (90, 180, 270)]
    w, h = main.size
    for n, k in ((2, .62), (3, .45)):
        for i in range(n):
            for j in range(n):
                x, y = (w - w * k) * i / (n - 1), (h - h * k) * j / (n - 1)
                out.append(main.crop((int(x), int(y), int(x + w * k), int(y + h * k))))
    return out


def pack(rows):
    """rows: {key_hex: float16 vector} → bytes."""
    body = [b"VIS1", struct.pack("<H", DIM)]
    for k in sorted(rows):
        body.append(bytes.fromhex(k))
        body.append(np.asarray(rows[k], np.float16).tobytes())
    return b"".join(body)


def unpack(b):
    if not b or b[:4] != b"VIS1":
        return {}
    dim = struct.unpack("<H", b[4:6])[0]
    step = 8 + dim * 2
    out = {}
    for i in range(6, len(b) - (len(b) - 6) % step, step):
        out[b[i:i + 8].hex()] = np.frombuffer(b[i + 8:i + step], np.float16)
    return out
