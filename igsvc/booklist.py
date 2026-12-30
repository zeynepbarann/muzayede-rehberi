"""The book list as a PDF (POST /pdf/list, books.py): every book's cover, two in a row and four on a page, A-Z by artist.

An artist's books follow one another by year. The artist's name stands over the first of them, with a line across all of
their books in that row, and again, lighter, wherever they go on in a new row; so a row shared by two artists still shows whose is whose."""
import datetime, io, itertools

from collection import MONTHS, _abc, _fonts


def order(b):
    return (not b["artist"], _abc(b["artist"]), str(b.get("year") or "9999"), _abc(b["title"]))


def build(books, cover):
    """books: [{"artist", "title", "year", "cover"}]; cover(id) -> JPEG bytes or None."""
    from PIL import Image
    from reportlab import rl_config
    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfbase.pdfmetrics import stringWidth
    from reportlab.pdfgen import canvas

    _fonts()
    rl_config.useA85 = 0      # pictures go in as they are, not as text: a quarter smaller and much quicker
    W, H = A4
    M, GAP = 20 * mm, 12 * mm
    CW, RH = (W - 2 * M - GAP) / 2, (H - 2 * M - 8 * mm) / 2      # one book's column and one row
    PIC = RH - 11 * mm - 19 * mm                                   # what the name above and the lines below leave for the cover
    ink, muted, line = HexColor("#1c1a17"), HexColor("#7a7269"), HexColor("#cdc4b7")
    books = sorted(books, key=order)
    today = datetime.date.today()
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setTitle("Kitaplar")
    c.setAuthor("1622art.com")

    def fit(text, font, size, width):
        if stringWidth(text, font, size) <= width:
            return text
        while text and stringWidth(text + "…", font, size) > width:
            text = text[:-1]
        return text.rstrip() + "…"

    def two(text, font, size, width):
        """At most two lines, the second one cut short if it has to be."""
        words, first = text.split(), ""
        while words and (not first or stringWidth(first + " " + words[0], font, size) <= width):
            first = (first + " " + words.pop(0)).strip()
        return [fit(x, font, size, width) for x in (first, " ".join(words)) if x]

    def text(x, y, s, font, size, colour):
        c.setFont(font, size)
        c.setFillColor(colour)
        c.drawString(x, y, s)

    pages, seen = max(1, -(-len(books) // 4)), None
    for p in range(pages):
        text(M, H - M / 2 - 1.2 * mm, "16/22 art · Kitaplar", "Sans", 7.5, muted)
        c.drawRightString(W - M, H - M / 2 - 1.2 * mm, f"{len(books)} kitap · {MONTHS[today.month - 1]} {today.year}")
        c.drawCentredString(W / 2, M / 2 - 1.2 * mm, f"{p + 1} / {pages}")
        for r in range(2):
            top, col = H - M - r * (RH + 8 * mm), 0
            row = books[p * 4 + r * 2:p * 4 + r * 2 + 2]
            for name, group in itertools.groupby(row, key=lambda b: _abc(b["artist"])):
                group = list(group)
                x, w = M + col * (CW + GAP), len(group) * CW + (len(group) - 1) * GAP
                text(x, top - 5 * mm, fit(group[0]["artist"] or "Sanatçı belirtilmemiş", "Serif", 17, w), "Serif", 17,
                     muted if name == seen else ink)
                c.setStrokeColor(line)
                c.setLineWidth(.5)
                c.line(x, top - 7.5 * mm, x + w, top - 7.5 * mm)
                seen = name
                for b in group:
                    x, y = M + col * (CW + GAP), top - 11 * mm
                    raw = cover(b["cover"])
                    if raw:
                        im = Image.open(io.BytesIO(raw))
                        k = min(CW / im.width, PIC / im.height)
                        w1, h1 = im.width * k, im.height * k
                        c.drawImage(ImageReader(io.BytesIO(raw)), x, y - PIC, w1, h1)
                        c.rect(x, y - PIC, w1, h1, stroke=1, fill=0)
                    else:
                        c.rect(x, y - PIC, PIC * .72, PIC, stroke=1, fill=0)
                    y -= PIC + 6.5 * mm
                    for ln in two(b["title"] or "Adsız", "SerifIt", 13, CW):
                        text(x, y, ln, "SerifIt", 13, ink)
                        y -= 5 * mm
                    if b.get("year"):
                        text(x, y, str(b["year"]), "Sans", 8, muted)
                    col += 1
        c.showPage()
    c.save()
    return buf.getvalue()
