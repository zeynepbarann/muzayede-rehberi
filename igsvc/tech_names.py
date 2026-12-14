"""Turkish auction shorthand for techniques written out: TÜYB → tuval üzerine yağlıboya.

The same table as tkFull in template.html. The first letter is what the work is on, the rest what it is made with."""
import re

ON = {"T": "tuval", "D": "duralit", "K": "kağıt", "A": "ahşap", "M": "mukavva"}
WITH = {"YB": "yağlıboya", "AB": "akrilik", "SB": "suluboya", "KT": "karışık teknik", "KK": "karakalem",
        "GB": "guaj boya", "PB": "pastel boya", "ÇM": "çini mürekkebi"}
_D = r"\.?\s?"
# in any case and with or without dots, Ü also typed as U: TÜYB, t.ü.y.b., tüyb, T.U.Y.B
RX = re.compile(r"(?<![\w.])([TDKAM])" + _D + r"[ÜU]" + _D + r"(Y" + _D + "B|A" + _D + "B|S" + _D + "B|K" + _D + "T|K" + _D
                + "K|G" + _D + "B|P" + _D + "B|Ç" + _D + r"M)\.?(?!\w)", re.I)
# only the first half shortened: T.Ü. yağlıboya, tü akrilik, tuval üz. yağlıboya
_W = r"(?=yağ|akr|kar[ıa]|sul|gua|pas|füz|mür|çini|desen)"
HALF = re.compile(r"(?<![\w.])([TDKAM])(?:\.\s?Ü\.\s?(?=[A-Za-zÇĞİÖŞÜçğıöşü]{4})|(?i:\.?\s?Ü\.?\s?" + _W + "))|"
                  r"(?<![\w.])(?i:([tdkam])\.?\s?ü\.?\s?" + _W + ")")
UZ = re.compile(r"(?i)\b(tuval|duralit|kağıt|ahşap|mukavva|karton|bez|panel|mdf) üz\.\s?(?=\w)")


def _cap(s, m, text):
    before = s[:m.start()].rstrip()
    return text[0].upper() + text[1:] if not before or before[-1] in ".,;:|-–—·/(\n" else text


def full(s):
    """The text with technique shorthand written out; anything else is left exactly as it was."""
    if not s:
        return s
    s = RX.sub(lambda m: _cap(m.string, m, ON[m[1].upper()] + " üzerine " + WITH[re.sub(r"[.\s]", "", m[2]).upper()]), s)
    s = HALF.sub(lambda m: _cap(m.string, m, ON[(m[1] or m[2]).upper()] + " üzerine "), s)
    return UZ.sub(r"\1 üzerine ", s)
