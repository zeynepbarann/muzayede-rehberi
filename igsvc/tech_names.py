"""Turkish auction shorthand for techniques written out: TÜYB → tuval üzerine yağlıboya.

The same table as tkFull in template.html. The first letter is what the work is on, the rest what it is made with."""
import re

ON = {"T": "tuval", "D": "duralit", "K": "kağıt", "A": "ahşap", "M": "mukavva"}
WITH = {"YB": "yağlıboya", "AB": "akrilik", "SB": "suluboya", "KT": "karışık teknik", "KK": "karakalem",
        "GB": "guaj boya", "PB": "pastel boya", "ÇM": "çini mürekkebi"}
_D = r"\.?\s?"
RX = re.compile(r"(?<![\w.])([TDKAM])" + _D + r"Ü" + _D + r"(Y" + _D + "B|A" + _D + "B|S" + _D + "B|K" + _D + "T|K" + _D
                + "K|G" + _D + "B|P" + _D + "B|Ç" + _D + r"M)\.?(?!\w)")
HALF = re.compile(r"(?<![\w.])([TDKAM])\.\s?Ü\.\s?(?=[A-Za-zÇĞİÖŞÜçğıöşü]{4})")


def _cap(s, m, text):
    before = s[:m.start()].rstrip()
    return text[0].upper() + text[1:] if not before or before[-1] in ".,;:|-–—·/(\n" else text


def full(s):
    """The text with technique shorthand written out; anything else is left exactly as it was."""
    if not s:
        return s
    s = RX.sub(lambda m: _cap(m.string, m, ON[m[1]] + " üzerine " + WITH[re.sub(r"[.\s]", "", m[2])]), s)
    return HALF.sub(lambda m: _cap(m.string, m, ON[m[1]] + " üzerine "), s)
