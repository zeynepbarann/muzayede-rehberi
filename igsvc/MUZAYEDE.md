# Müzayede (pey from Instagram): what it is and how to switch it on

A pilot. People tap a link on Instagram (story link sticker, or the link in the bio), land on a light page for one
lot, and give a pey there. Closing Instagram's built-in browser puts them back where they were on Instagram.

| Piece | File |
|---|---|
| The page (one lot, the list of open lots, the admins' screen) | `l/index.html` → `1622art.com/l/?<lot id>`, `1622art.com/l/`, `1622art.com/l/?yonetim` |
| The service: lots, peys, who sees what | `igsvc/auction.py` |
| The bidding rules, alone | `igsvc/auction_rules.py` |
| Instagram auto publish (carousel, stories, pey comments) | `igsvc/ig_muzayede.py` |
| E-mails (auction, seller approval, password verify, Google/Apple confirm) | `igsvc/mailer.py`, `igsvc/auth_mail.py` |
| Tests, and a stand-in service for this computer | `igsvc/test_auction.py`, `igsvc/test_ig_muzayede.py`, `igsvc/auction_local.py` |

## The rules as built

- Every pey is binding. The smallest raise depends on the price: under 10.000 TL → 500, under 50.000 → 1.000,
  under 100.000 → 2.500, under 250.000 → 5.000, under 500.000 → 10.000, above → 25.000 (`STEPS` in `auction_rules.py`;
  the same table is in `l/index.html` for the amounts it offers, change both).
- "Üst sınır": only what is needed is shown; the rest answers other peys automatically. Equal limits: the earlier one leads.
- A pey in the last 3 minutes moves the closing 3 minutes on (`EXTEND`).
- Bidders are shown as "Katılımcı 1, 2, …". Their name, phone and e-mail are seen only by admins.
- The first pey asks for name, mobile number and acceptance of the rules. The phone number is **not** checked by SMS.
- No payment on the site. At closing the admin sees the winner's details and marks the lot sold or unsold.
- Amounts are without KDV. 20% KDV is added to the winning pey and paid by the buyer (`KDV`); the page shows pey, KDV and
  total before a pey is given. 10% of the sale is taken from the seller (`SELLER_FEE`, only text so far: nothing is
  charged by the site). Both are also in `template.html`, `index.html` and `l/index.html`: change them together.
- `RULES` in `auction.py` is the version of the rules a bidder accepted. It is 2 since KDV was added, so everyone accepts
  once more with their next pey.
- Until the first pey the seller can correct a work in auction, take it off sale (it becomes a draft) or delete it, and an
  admin can take any work off sale. After the first pey it stays until the lot closes; an admin can still correct its
  details, photos and videos. The open lot follows.
- A work sent from Koleksiyonum remembers it (`col`, seen by its seller alone): Koleksiyonum says "Açık artırmada", and once
  the lot is marked sold the work moves to Satılanlar with its price the next time its owner opens Koleksiyonum.

## Before going live

1. **Deploy `ig-1622`** the way it is normally deployed. The Dockerfile already copies the three new files.
2. **Push the site** (`l/index.html`, `sw.js`, `index.html`, `template.html`).
3. **Who can bid.** The site and the lot page both offer "Hesap oluştur" and share the same accounts. Sign-up itself is
   switched in Firebase: `python auth/signup.py on` (or Authentication → Settings → User actions); while it is off,
   people see "Yeni üyelik şu an kapalı". New members are not admins, so the site shows them Satış and their account
   only; `python auth/roles.py add <email> admin` opens the rest for someone.
4. **E-mails.** Without a mail account nobody is e-mailed (the page still shows "Peyiniz geçildi", and seller approval
   still succeeds; signup verification returns an error instead of claiming success). Set on the service: `SMTP_HOST`,
   `SMTP_USER`, `SMTP_PASS`, `MAIL_FROM` (any provider with SMTP on port 465; `SMTP_PORT` to change it), and `ADMIN_MAIL`
   for the "lot kapandı" note. Keep the password in Secret Manager. The same SMTP sends seller-approval mail and the
   branded signup verification mail (`POST /auth/verify-email` → Identity Toolkit oob link + `mailer.verify_email`).
   New Google/Apple memberships are held the same way: `POST /auth/oauth-verify` (Firebase `isNewUser`) sets
   `market_seen.oauth_pending` and sends the same branded verification look with a service-signed
   `mode=confirmMember` link; `POST /auth/confirm` clears the hold. Hold checks always read Firestore
   (no per-instance memory cache). Existing social members stay open: older `market_seen` markers
   (`first`/`unconfirmed:false` beyond a short grace window), `welcome_sent`, or `oauth_confirmed`.
   A concurrent `/market/hello` during signup does not skip the hold. Resend only works when
   `oauth_pending` is already true. `/auth/welcome` still routes to oauth-verify for older clients.
   The Cloud Run service account needs Identity Toolkit / Firebase Auth Admin on `art1622-web` to
   mint password verify links. Do not fall back to Firebase `sendEmailVerification`. Password reset
   still uses Firebase's client mail. Followers of a work (the heart) also get one e-mail in the last
   hour via Cloud Scheduler `POST /auction/remind` (not required for signup).
5. **Legal.** The rules text on the page, the commission line, distance-selling/withdrawal rights, permits for running
   an auction online and the KVKK notice for name and phone have not been checked by a lawyer.

## Running a lot

1. A member applies to sell and an admin approves them under **Hesabım → Satış → Satıcılar**. Every work then waits for
   approval too, an admin's own included: in **Koleksiyonum** choose **Bu eseri sat**, check the details and
   press **Onaya gönder**. Then in **Hesabım → Satış → Onay bekleyenler** press **Onayla** and choose the opening
   price and the closing day and hour (or **Geri gönder** with a note). No Instagram post or story is created here; if
   the listing already has an Instagram permalink, it is copied onto the lot so pey comments can still find it. Share
   links use `1622art.com/l/?<lot id>`.
2. Optional fine-tuning: open `1622art.com/l/?yonetim` to open a waiting work's lot with a commission, books or a later start. "Lot açılınca Instagram’da otomatik paylaş" (manual Lotu aç only) posts on **@1622art.tr**
   from the server as soon as the lot opens — no need to keep the admin page open: (1) a carousel feed post (every
   photo on white, 4:5, and videos, ten pieces at most; one photo alone becomes a single image post) with details and
   `1622art.com/l/?<id>` in the caption. Status text on the lot updates as it runs. Manual "Instagram’da paylaş"
   remains as a fallback. Module: `igsvc/ig_muzayede.py`; needs `instagram_content_publish` (SETUP.md, step 6).
3. When someone places a pey that changes the visible amount, the service comments under that lot’s Instagram post
   (`Güncel pey: … · Katılımcı N` — never a name, phone or e-mail) and deletes its own previous comment, so there is one
   live comment. An app cannot change a published caption, so the caption's first line points to the comments and the
   lot page instead. Replies people wrote under a replaced comment go with it.
   No story is posted automatically. Comments need
   `instagram_manage_comments`. Stories and feed posts share Instagram’s ~50/day app publish limit.
4. "Story görseli" / "Gönderi görseli" still download a picture for posting by hand if you want a link sticker.
5. "Peyler ve kişiler" shows every pey and the bidders' contact details. After closing, answer "Satış tamamlandı mı?" under **Hesabım → Satış**.
   The public lot page polls every few seconds so "Güncel pey" stays current without a reload.

## Trying it on this computer

```
pip install flask google-cloud-firestore google-cloud-storage pillow
python igsvc/test_auction.py
python igsvc/test_ig_muzayede.py       # Instagram paths with mocks (no real Meta calls)
python igsvc/auction_local.py          # a stand-in service: memory only, made-up sign-in
python -m http.server 8765             # in the repository folder
```

Then open `http://localhost:8765/l/?dev` and pick who you are in the yellow bar at the top.

## Not built yet

- SMS: phone sign-in and "peyiniz geçildi" by text (needs Firebase phone sign-in or an SMS provider, both paid).
- "PEY" comment on a post → automatic DM with the link (needs Meta messaging permission and app review).
- A link preview with the work's own picture (the page is one static file, so every lot shares one preview).
- Collecting T.C. kimlik no and address from the winner on the site; for now the admin contacts them.
