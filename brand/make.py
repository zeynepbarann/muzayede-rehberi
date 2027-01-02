#!/usr/bin/env python3
"""16/22 Studio & Gallery: draws every logo file of the site from one place.

    pip install fonttools brotli cairosvg
    python brand/make.py

The numerals are Cinzel (16 in gold, 22 in black or off-white) with a long thin gold slash; the line under them is
Montserrat. Both fonts are in fonts/, cut down to Latin and Turkish; in cinzel.woff2 the small i is the dotted one, so
Turkish names keep their İ everywhere, pictures included. Palette: gold #D4AF37, black #000000, off-white #F7F6F2. Writes brand/logo*.svg, favicon.svg, icons/*.png,
brand/og.png, igsvc/logo*.png, and the header logo inside template.html, index.html and l/index.html (between the --lg marks).
"""
import os, re, urllib.parse

import cairosvg
from fontTools.misc.transform import Transform
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GOLD, BLACK, PAPER = "#D4AF37", "#000000", "#F7F6F2"


def font(name, wght):
    return instantiateVariableFont(TTFont(os.path.join(ROOT, "fonts", name)), {"wght": wght})


NUM, TXT = font("cinzel.woff2", 620), font("montserrat.woff2", 450)


def text(f, s, x, y, size, track=0):
    """Outlines of s with its left ink edge at x and its baseline at y. Returns (path, right ink edge)."""
    gs, cmap, k = f.getGlyphSet(), f.getBestCmap(), size / f["head"].unitsPerEm
    out, end, first = [], x, True
    for ch in s:
        g = cmap[ord(ch)]
        b = BoundsPen(gs)
        gs[g].draw(b)
        if first and b.bounds:
            x -= b.bounds[0] * k
            first = False
        p = SVGPathPen(gs, lambda v: f"{v:.1f}".rstrip("0").rstrip("."))
        gs[g].draw(TransformPen(p, Transform(k, 0, 0, -k, x, y)))
        out.append(p.getCommands())
        if b.bounds:
            end = x + b.bounds[2] * k
        x += gs[g].width * k + track
    return "".join(out), end


def mark():
    """The numerals, 100 units high: (gold path, ink path, slash polygon, width)."""
    k = 100 / 0.7
    one, r1 = text(NUM, "1", 0, 100, k)
    six, r6 = text(NUM, "6", r1 + 4, 100, k)
    bottom, top, run = 114, -24, 54                 # the slash rises above the numerals and drops below them
    x0 = r6 - 2
    w = 3.6
    slash = f"M{x0:.1f} {bottom}h{w}L{x0 + run + w:.1f} {top}h-{w}z"
    two, r2 = text(NUM, "2", x0 + run * .62 + 20, 100, k)
    last, r3 = text(NUM, "2", r2 + 3, 100, k)
    return one + six + slash, two + last, r3


G16, G22, WIDTH = mark()
GRAD = ('<linearGradient id="g" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#E2BF4B"/>'
        '<stop offset=".55" stop-color="#CFA52F"/><stop offset="1" stop-color="#B1851F"/></linearGradient>')


def svg(body, box, defs=GRAD):
    w, h = (float(v) for v in box.split()[2:])
    wh = f' width="{w * 2:.0f}" height="{h * 2:.0f}"'
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{box}"{wh}><defs>{defs}</defs>{body}</svg>'


def numerals(ink):
    return f'<path fill="url(#g)" d="{G16}"/><path fill="{ink}" d="{G22}"/>'


def lockup(ink, rule=True):
    """The numerals over STUDIO & GALLERY and the short gold rule, centred on x = 0."""
    d, r = text(TXT, "STUDIO & GALLERY", 0, 0, 25, 11.5)
    out = f'<g transform="translate({-WIDTH / 2:.1f} 0)">{numerals(ink)}</g><path fill="{ink}" transform="translate({-r / 2:.1f} 156)" d="{d}"/>'
    return out + (f'<path fill="url(#g)" d="M-50 181h100v4h-100z"/>' if rule else ""), r


def write(path, data):
    with open(os.path.join(ROOT, path), "w", newline="\n") as f:
        f.write(data)


def png(path, source, w, h=None):
    cairosvg.svg2png(bytestring=source.encode(), write_to=os.path.join(ROOT, path), output_width=w, output_height=h or w)


def icon(radius, share):
    """A black tile with the mark taking `share` of its width."""
    k = 512 * share / WIDTH
    return svg(f'<rect width="512" height="512" rx="{radius}" fill="{BLACK}"/><g transform="translate({256 - WIDTH * k / 2:.1f} {256 - 48 * k:.1f}) scale({k:.4f})">{numerals(PAPER)}</g>',
               "0 0 512 512")


def main():
    row = f"-1 -26 {WIDTH + 2:.1f} 142"
    light, dark = svg(numerals(BLACK), row), svg(numerals(PAPER), row)
    write("brand/logo.svg", light)
    write("brand/logo-dark.svg", dark)
    for name, src in (("logo", light), ("logo-dark", dark)):       # the service draws these on Instagram pictures
        cairosvg.svg2png(bytestring=src.encode(), write_to=os.path.join(ROOT, "igsvc", name + ".png"), output_height=320)
    full = {}
    for name, ink in (("logo-full", BLACK), ("logo-full-dark", PAPER)):
        body, r = lockup(ink)
        full[name] = svg(body, f"{-r / 2 - 2:.1f} -26 {r + 4:.1f} 214")
        write(f"brand/{name}.svg", full[name])
    write("favicon.svg", icon(96, .88))
    png("icons/icon-192.png", icon(0, .74), 192)
    png("icons/icon-512.png", icon(0, .74), 512)
    png("icons/icon-1024.png", icon(0, .74), 1024)
    png("icons/apple-touch-icon.png", icon(0, .74), 180)
    png("icons/icon-maskable-512.png", icon(0, .6), 512)
    day, _ = lockup(BLACK)
    night, _ = lockup(PAPER)
    png("brand/og.png", svg(f'<rect width="1200" height="630" fill="{PAPER}"/><path d="M664 0H1200V630H536z" fill="{BLACK}"/>'
                            f'<g transform="translate(300 232) scale(1.18)">{day}</g><g transform="translate(900 232) scale(1.18)">{night}</g>',
                            "0 0 1200 630"), 1200, 630)
    uri = lambda s: "url(\"data:image/svg+xml," + urllib.parse.quote(s.replace('"', "'"), safe=" ='/:;,.()-") + "\")"
    names = (("lg", light), ("lg-d", dark))
    css = "/*lg*/:root{" + ";".join(f"--{n}:{uri(s)}" for n, s in names) + "}/*lg-end*/"
    for page in ("template.html", "index.html", "l/index.html"):
        with open(os.path.join(ROOT, page), encoding="utf-8", newline="") as f:
            old = f.read()
        new = re.sub(r"/\*lg\*/.*?/\*lg-end\*/", lambda m: css, old, flags=re.S)
        if new != old:
            with open(os.path.join(ROOT, page), "w", encoding="utf-8", newline="") as f:
                f.write(new)
    print("logo", f"{WIDTH:.1f} x 100;", "css", len(css), "bytes")


if __name__ == "__main__":
    main()
