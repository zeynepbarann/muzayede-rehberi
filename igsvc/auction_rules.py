"""The bidding rules of Müzayede (auction.py), as plain functions with no database, so they can be tested alone.

A lot is a dict: start_price, cur (the visible pey, None before the first), n (how many peys are shown), leader (uid),
leader_max (the leader's upper limit, never shown to anyone else), starts, ends (seconds), status ("live" while open).

Every pey is an upper limit. "single" shows the whole amount at once; "max" shows only what is needed to lead and
keeps the rest for later: when someone else bids, the leader's limit answers by itself, one step at a time.
Two equal limits: the earlier one leads. A pey in the last EXTEND seconds moves the closing time, so nobody wins by
waiting for the last second.
"""

# the smallest raise at each price level (TL): below 10.000 → 500, below 50.000 → 1.000 …
STEPS = ((10_000, 500), (50_000, 1_000), (100_000, 2_500), (250_000, 5_000), (500_000, 10_000), (None, 25_000))
EXTEND = 180
KDV = 20        # %: added to the winning pey, paid by the buyer. Every amount in the service is without it
SELLER_FEE = 10 # %: 16/22's share of the sale, taken from the seller
TOO_MUCH = 10   # a pey this many times the lowest possible one is taken for a typing mistake


class Refused(Exception):
    pass


def tl(n):
    return f"{n:,} TL".replace(",", ".")


def with_kdv(n):
    """What the buyer pays for a pey of n, to the nearest lira."""
    return (n * (100 + KDV) + 50) // 100


def step(price):
    for limit, s in STEPS:
        if limit is None or price < limit:
            return s


def floor(lot):
    """The lowest pey that can be given now."""
    cur = lot.get("cur")
    return lot["start_price"] if not cur else cur + step(cur)


def place(lot, uid, amount, kind, now):
    """(changes to the lot, rows to show [(uid, amount, automatic)], oldest first, outcome, uid who lost the lead).
    outcome: "lead" (this person leads now), "raised" (the leader raised their own limit), "outbid" (another limit is
    higher, the price went up and they still lead). Raises Refused with the sentence to show."""
    if lot.get("status") != "live" or now >= lot["ends"]:
        raise Refused("Bu müzayede kapandı.")
    if now < lot["starts"]:
        raise Refused("Bu müzayede henüz başlamadı.")
    if kind not in ("single", "max"):
        raise Refused("Pey türü anlaşılamadı.")
    low, leader, top, cur = floor(lot), lot.get("leader"), lot.get("leader_max") or 0, lot.get("cur") or 0
    if uid == leader:
        if amount <= top:
            raise Refused(f"En yüksek pey zaten sizde. Üst sınırınız {tl(top)}; yükseltmek için daha yüksek bir tutar seçin.")
        if amount > max(low, top) * TOO_MUCH:
            raise Refused("Bu tutar güncel peyin çok üzerinde. Lütfen kontrol edin.")
        return {"leader_max": amount}, [], "raised", None
    if amount < low:
        raise Refused(f"En düşük pey {tl(low)}.")
    if amount > low * TOO_MUCH:
        raise Refused("Bu tutar güncel peyin çok üzerinde. Lütfen kontrol edin.")
    want = amount if kind == "single" else low
    if not leader:
        ch, rows, outcome, lost = {"cur": want, "leader": uid, "leader_max": amount}, [(uid, want, False)], "lead", None
    elif amount > top:
        price = max(want, min(amount, top + step(top)))
        rows = ([(leader, top, True)] if top > cur else []) + [(uid, price, False)]
        ch, outcome, lost = {"cur": price, "leader": uid, "leader_max": amount}, "lead", leader
    else:
        price = top if amount == top else min(top, amount + step(amount))
        ch, rows, outcome, lost = {"cur": price}, [(uid, amount, False), (leader, price, True)], "outbid", None
    ch["n"] = (lot.get("n") or 0) + len(rows)
    if lot["ends"] - now <= EXTEND:
        ch["ends"], ch["ext"] = now + EXTEND, (lot.get("ext") or 0) + 1
    return ch, rows, outcome, lost
