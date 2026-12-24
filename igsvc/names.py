"""One spelling per artist.

The same painter reaches the site written many ways: "Genç, A.", "AdemGenç", "adem genç", "O. Taylan", "Kadir AKYOL",
"Neş’e Erdok". Each such spelling would be its own name on Sosyal Medya. same() turns a name into the spelling the site
already uses for that person: the account's artist name when one matches, else the spelling most works carry.
"""
import re
import unicodedata
from collections import Counter

_TR = str.maketrans({"ç": "c", "ğ": "g", "ı": "i", "ö": "o", "ş": "s", "ü": "u", "â": "a", "î": "i", "û": "u"})
_PARTICLES = {"de", "du", "da", "di", "van", "von", "der", "den", "la", "le", "el", "al", "bin", "ibn"}


def tokens(name):
    """The words of a name, lower case and without accents or punctuation: "Genç, A." -> ["genc", "a"]."""
    s = (name or "").replace("İ", "i").replace("I", "ı").lower().translate(_TR)
    s = "".join(ch for ch in unicodedata.normalize("NFD", s) if not unicodedata.combining(ch))
    s = re.sub(r"['’`´]", "", s)   # Neş'e = Neşe
    return [t for t in re.split(r"[^a-z]+", s) if t]


def _keys(t):
    """Ways two spellings of one name can still agree: the same words in any order, or the same letters run together."""
    return {" ".join(sorted(t)), "#" + "".join(t), "#" + "".join(reversed(t))}


def _initials_fit(short, full):
    """["o", "taylan"] fits ["orhan", "taylan"]: the same words, a lone letter standing for a word that starts with it."""
    if len(short) != len(full) or short == full:
        return False
    return all(a == b or (len(a) == 1 and b.startswith(a)) or (len(b) == 1 and a.startswith(b)) for a, b in zip(short, full))


def _upper_tr(s):
    return s.replace("i", "İ").replace("ı", "I").upper()


def _lower_tr(s):
    return s.replace("İ", "i").replace("I", "ı").lower()


def tidy(name):
    """Spaces, and the case of words written all small or ALL CAPITALS: "kadir AKYOL" -> "Kadir Akyol"."""
    name = " ".join((name or "").split())
    if not re.search(r"[A-Za-zÇĞİÖŞÜçğıöşü]", name):
        return name
    out = []
    for i, w in enumerate(name.split(" ")):
        letters = re.sub(r"[^A-Za-zÇĞİÖŞÜçğıöşüÂÎÛâîû]", "", w)
        if len(letters) > 1 and (letters == _lower_tr(letters) or letters == _upper_tr(letters)):
            if i and _lower_tr(w) in _PARTICLES:
                w = _lower_tr(w)
            else:
                low = _lower_tr(w)
                j = next((k for k, ch in enumerate(low) if ch.isalpha()), 0)
                w = low[:j] + _upper_tr(low[j]) + low[j + 1:]
        out.append(w)
    return " ".join(out)


class Index:
    """The spellings in use, to look a new name up in."""

    def __init__(self, used, chosen=()):
        """used: every artist name on published works (repeats count). chosen: account artist names, which win."""
        count = Counter(n for n in (" ".join((x or "").split()) for x in used) if n)
        best = {}   # key -> (rank, spelling)
        self.full = {}   # words -> spelling, for names written with an initial
        for n, c in count.items():
            self._add(n, (0, int(n == tidy(n)), c), best)   # well-written first, then the most used
        for n in chosen:
            n = " ".join((n or "").split())
            if n:
                self._add(n, (1, 0, 0), best)
        self.by_key = {k: v[1] for k, v in best.items()}

    def _add(self, n, rank, best):
        t = tokens(n)
        if not t:
            return
        for k in _keys(t):
            if k not in best or rank > best[k][0]:
                best[k] = (rank, n)
        if all(len(w) > 1 for w in t):
            old = self.full.get(tuple(t))
            if not old or rank > old[0]:
                self.full[tuple(t)] = (rank, n)

    def same(self, name):
        """The spelling already in use for this name, or the name tidied when nobody has used it yet."""
        name = " ".join((name or "").split())
        t = tokens(name)
        if not t:
            return name
        for k in sorted(_keys(t)):
            if k in self.by_key:
                return self.by_key[k]
        if any(len(w) == 1 for w in t) and len(t) > 1:   # "O. Taylan", "Genç, A."
            fits = {v[1] for f, v in self.full.items() if _initials_fit(t, list(f)) or _initials_fit(t[::-1], list(f))}
            if len(fits) == 1:
                return fits.pop()
        return tidy(name)
