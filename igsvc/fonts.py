"""Build step: fetch the brand's typefaces (Cinzel, Montserrat) and the catalogue cover's other choices (Cormorant Garamond,
Inter, Playfair Display, Bodoni Moda); all SIL Open Font License, for the PDFs and the Instagram pictures."""
import os, re, urllib.request

from fontTools.ttLib import TTFont

CSS = ("https://fonts.googleapis.com/css2?family=Cormorant+Garamond:ital,wght@0,500;1,500&family=Inter:wght@400&family=Cinzel:wght@500;600;700"
       "&family=Playfair+Display:wght@500&family=Bodoni+Moda:wght@500&family=Montserrat:ital,wght@0,400;0,500;0,600;1,400")
WANT = {("Cormorant Garamond", "normal", "500"): "serif", ("Cormorant Garamond", "italic", "500"): "serif-italic",
        ("Inter", "normal", "400"): "sans",
        ("Playfair Display", "normal", "500"): "playfair", ("Bodoni Moda", "normal", "500"): "bodoni",   # cover typefaces
        ("Montserrat", "normal", "500"): "montserrat",
        ("Cinzel", "normal", "500"): "title", ("Cinzel", "normal", "600"): "title-semi", ("Cinzel", "normal", "700"): "title-bold",   # the brand
        ("Montserrat", "normal", "400"): "text", ("Montserrat", "normal", "600"): "text-bold", ("Montserrat", "italic", "400"): "text-italic"}
css = urllib.request.urlopen(CSS).read().decode()
os.makedirs("fonts", exist_ok=True)
got = set()
for block in re.findall(r"@font-face\s*{([^}]*)}", css):
    fam = re.search(r"font-family:\s*'([^']+)'", block).group(1)
    sty = re.search(r"font-style:\s*(\w+)", block).group(1)
    wgt = re.search(r"font-weight:\s*(\d+)", block).group(1)
    url = re.search(r"url\((https://[^)]+\.ttf)\)", block).group(1)
    name = WANT.get((fam, sty, wgt))
    if name:
        open(f"fonts/{name}.ttf", "wb").write(urllib.request.urlopen(url).read())
        got.add(name)
assert got == set(WANT.values()), got
# Cinzel's small letters are small capitals: a Turkish i must keep its dot there. Browsers do that from the page's
# language; the PDFs and pictures can't, so here i is pointed at the font's own dotted form
for name in ("title", "title-semi", "title-bold"):
    f = TTFont(f"fonts/{name}.ttf")
    dotted = next(t.mapping["i"] for k in f["GSUB"].table.LookupList.Lookup for t in k.SubTable
                  if getattr(t, "mapping", {}).get("i", "").startswith("i.loc"))
    for t in f["cmap"].tables:
        if 0x69 in t.cmap:
            t.cmap[0x69] = dotted
    f.save(f"fonts/{name}.ttf")
print("fonts:", sorted(got))
