"""Build step: fetch the site's typefaces (Cormorant Garamond, Inter) and the cover's other choices (Playfair Display,
Bodoni Moda, Montserrat); all SIL Open Font License, for the catalogue PDF."""
import os, re, urllib.request

CSS = ("https://fonts.googleapis.com/css2?family=Cormorant+Garamond:ital,wght@0,500;1,500&family=Inter:wght@400;600"
       "&family=Playfair+Display:wght@500;600&family=Bodoni+Moda:wght@500&family=Montserrat:wght@500;700")
WANT = {("Cormorant Garamond", "normal", "500"): "serif", ("Cormorant Garamond", "italic", "500"): "serif-italic",
        ("Inter", "normal", "400"): "sans", ("Inter", "normal", "600"): "sans-bold",
        ("Playfair Display", "normal", "500"): "playfair", ("Bodoni Moda", "normal", "500"): "bodoni",   # cover typefaces
        ("Montserrat", "normal", "500"): "montserrat",
        ("Playfair Display", "normal", "600"): "playfair-bold", ("Montserrat", "normal", "700"): "montserrat-bold"}   # Instagram pictures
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
print("fonts:", sorted(got))
