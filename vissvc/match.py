"""The exact check behind Görselle ara: is this archive picture the very work in the visitor's photo?

The picture model (vis.py) finds the closest archive pictures; this then compares the photo with each of them point by
point. SIFT finds small distinctive spots (brush marks, edges, a signature) in both pictures, and a perspective fit
(RANSAC homography) counts how many of them sit in the same places. Two photographs of the same work agree on dozens or
hundreds of spots, whatever the light, colour cast, tilt, turn, frame or wall; two different works, even by the same
artist in the same style, agree on almost none. Both pictures are compared in grey with local contrast levelled
(CLAHE), so a warm lamp, a blue daylight cast, glare or a dim room does not matter.
"""
import io

import cv2
import numpy as np

cv2.setNumThreads(1)   # the service runs several checks side by side in threads; each makes its own tools (not shareable)
SURE = 30   # agree() at or above this: the same work
LOOK = 0.35  # and looks() at least this
# Measured on 128 bad photos (lamp light, wall, turned, tilted, cropped, screenshot, book page): the right picture had at
# least 208 spots fitting, 59% or more of its candidate pairs; a different work at most 44, with 52% or less fitting.


def prep(im, side):
    """PIL RGB → levelled grey array with the longest side `side`."""
    a = np.asarray(im.convert("L"))
    h, w = a.shape
    k = side / max(h, w)
    if k < 1:
        a = cv2.resize(a, (max(1, int(w * k)), max(1, int(h * k))), interpolation=cv2.INTER_AREA)
    return cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8)).apply(a)


def features(im, side=1100):
    """The picture's spots (positions, SIFT descriptors) and a small levelled grey copy for the look-alike check."""
    g = prep(im, side)
    kp, des = cv2.SIFT_create(nfeatures=2500, contrastThreshold=0.02).detectAndCompute(g, None)
    if des is None or len(kp) < 8:
        return None
    k = 200 / max(g.shape)
    small = cv2.GaussianBlur(cv2.resize(g, (max(1, int(g.shape[1] * k)), max(1, int(g.shape[0] * k))), interpolation=cv2.INTER_AREA), (3, 3), 0)
    return np.float32([p.pt for p in kp]), des.astype(np.uint8), small, k   # SIFT's numbers are whole, 0–255: nothing is lost


# An archive picture's spots are worked out once and kept in the bucket (SPOTS + name): finding them is most of a search's
# work. Raise the number in SPOTS when features() changes, so old ones are not read.
SPOTS = "state/spots/1/"


def pack(f):
    b = io.BytesIO()
    np.savez(b, p=f[0], d=f[1], s=f[2], k=f[3]) if f else np.savez(b)
    return b.getvalue()


def unpack(b):
    z = np.load(io.BytesIO(b))
    return (z["p"], z["d"], z["s"], float(z["k"])) if "p" in z else None


def pairs(a, b):
    """For each spot of a, its closest spot in b, kept when clearly closer than the second closest (distance under 0.78 of
    it). The same pairs as OpenCV's brute-force matcher, about six times faster."""
    a, b = a.astype(np.float32), b.astype(np.float32)
    g = a @ b.T
    g *= -2
    g += (b * b).sum(1)
    n, r = (a * a).sum(1), np.arange(len(a))
    i = g.argmin(1)
    x = g[r, i] + n
    g[r, i] = np.inf
    y = g.min(1) + n
    keep = np.flatnonzero(np.sqrt(np.maximum(x, 0)) < 0.78 * np.sqrt(np.maximum(y, 0)))
    return keep, i[keep]


def looks(q, c, h):
    """After lining the photo up on the archive picture (homography h), how alike the two are inside the picture, away
    from its edges (a frame, a mat): correlation of the levelled grey, 1 = identical, around 0 = unrelated."""
    S = lambda k: np.diag([k, k, 1.0])
    hs = S(c[3]) @ h @ np.linalg.inv(S(q[3]))
    ch, cw = c[2].shape
    w = cv2.warpPerspective(q[2], hs, (cw, ch))
    m = cv2.warpPerspective(np.full(q[2].shape, 255, np.uint8), hs, (cw, ch)) > 0
    m = cv2.erode(m.astype(np.uint8), np.ones((5, 5), np.uint8)).astype(bool)
    inner = np.zeros_like(m)
    inner[int(ch * .15):int(ch * .85), int(cw * .15):int(cw * .85)] = True
    m &= inner
    if m.sum() < 0.1 * ch * cw:
        return 0.0
    a, b = w[m].astype(np.float32), c[2][m].astype(np.float32)
    a, b = a - a.mean(), b - b.mean()
    return float((a * b).sum() / (np.sqrt((a * a).sum() * (b * b).sum()) + 1e-6))


def agree(q, c, detail=False):
    """How many spots of the photo (q) and an archive picture (c), both from features(), sit in the same places; held
    below SURE unless the two also look alike once lined up."""
    if q is None or c is None:
        return (0, 0, 0.0) if detail else 0
    good, to = pairs(q[1], c[1])
    if len(good) < 8:
        return (0, len(good), 0.0) if detail else 0
    a, b = q[0][good], c[0][to]
    h, mask = cv2.findHomography(a, b, cv2.RANSAC, 6.0, maxIters=2000, confidence=0.995)
    if mask is None or h is None:
        return (0, len(good), 0.0) if detail else 0
    inl = mask.ravel().astype(bool)
    n = int(inl.sum())
    pts = b[inl]
    # spots bunched in one tiny place (a logo, a frame corner, a text block) do not count as the same work
    if len(pts) >= 4 and ((pts.max(0) - pts.min(0)) / np.maximum(c[0].max(0) - c[0].min(0), 1)).min() < 0.12:
        n = 0
    r = looks(q, c, h) if n >= SURE else 0.0
    # the same work: many fitting spots, or a fair number that are most of the candidate pairs, and the pictures alike
    # inside once lined up (not just a frame or mat in the same place); anything else is held below SURE
    ok = (n >= 60 or n >= 0.6 * len(good)) and r >= LOOK
    v = n if ok else min(n, SURE - 1)
    return (v, len(good), r) if detail else v
