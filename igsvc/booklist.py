"""The book list as a PDF (POST /pdf/list, books.py): every book's cover, three in a row, A-Z by artist.

A row holds one artist's books only: the next artist begins a new row, even after a single book. Their books follow one another by
year under the artist's name, which is repeated, lighter, over every further row."""
import datetime, io, itertools

from collection import MONTHS, _abc, _fonts

ACROSS, DOWN = 3, 3


def order(b):
    return (not b["artist"], _abc(b["artist"]), str(b.get("year") or "9999"), _abc(b["title"]))


def rows_of(books):
    """[(books of one artist, at most three; whether it goes on from the row before)]"""
    out = []
    for _, group in itertools.groupby(sorted(books, key=order), key=lambda b: _abc(b["artist"])):
        group = list(group)
        out += [(group[i:i + ACROSS], i > 0) for i in range(0, len(group), ACROSS)]
    return out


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
    M, TOP, GAP = 18 * mm, 18 * mm, 9 * mm
    CW, RH = (W - 2 * M - (ACROSS - 1) * GAP) / ACROSS, (H - TOP - 15 * mm) / DOWN      # one book's column and one row
    PIC = RH - 10.5 * mm - 15 * mm                                  # what the name above and the lines below leave for the cover
    ink, muted, line = HexColor("#1c1a17"), HexColor("#7a7269"), HexColor("#cdc4b7")
    rows = rows_of(books)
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

    pages = max(1, -(-len(rows) // DOWN))
    for p in range(pages):
        text(M, H - 9 * mm, "16/22 Studio & Gallery · Kitaplar", "Text", 7.5, muted)
        c.drawRightString(W - M, H - 9 * mm, f"{len(books)} kitap · {MONTHS[today.month - 1]} {today.year}")
        c.drawCentredString(W / 2, 7 * mm, f"{p + 1} / {pages}")
        for r, (row, more) in enumerate(rows[p * DOWN:p * DOWN + DOWN]):
            top = H - TOP - r * RH
            text(M, top - 4.5 * mm, fit(row[0]["artist"] or "Sanatçı belirtilmemiş", "Title", 13, W - 2 * M), "Title", 13, muted if more else ink)
            c.setStrokeColor(line)
            c.setLineWidth(.5)
            c.line(M, top - 7 * mm, W - M, top - 7 * mm)
            for col, b in enumerate(row):
                x, y = M + col * (CW + GAP), top - 10.5 * mm - PIC
                raw = cover(b["cover"])
                if raw:
                    im = Image.open(io.BytesIO(raw))
                    k = min(CW / im.width, PIC / im.height)
                    w1, h1 = im.width * k, im.height * k
                    c.drawImage(ImageReader(io.BytesIO(raw)), x, y, w1, h1)      # covers of one row stand on one line
                    c.rect(x, y, w1, h1, stroke=1, fill=0)
                else:
                    c.rect(x, y, PIC * .72, PIC, stroke=1, fill=0)
                y -= 4.5 * mm
                for ln in two(b["title"] or "Adsız", "TextIt", 8.5, CW):
                    text(x, y, ln, "TextIt", 8.5, ink)
                    y -= 4 * mm
                if b.get("year"):
                    text(x, y, str(b["year"]), "Text", 7, muted)
        c.showPage()
    c.save()
    return buf.getvalue()
