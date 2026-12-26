# Instagram for chosen members: setup

The service is live at `https://ig-1622-936085250839.europe-west3.run.app` (Google Cloud project `gen-lang-client-0825727455`,
Cloud Run `ig-1622`). Until the steps below are done it answers "being prepared". Never paste a secret into a chat or a
file in this repository; the commands below put each one straight into Google Secret Manager.

## 1. Instagram and Facebook (once)

1. In the Instagram app: **Settings → Account type and tools → Switch to professional account** (Business or Creator).
2. Create a Facebook Page for 16/22 (facebook.com/pages/create) and link the Instagram account to it:
   **Page settings → Linked accounts → Instagram → Connect**.

## 2. Meta developer app (once)

1. Go to https://developers.facebook.com, sign in with the same Facebook account, **My Apps → Create app**.
   Use case: **Other** → app type **Business** → name **16/22**.
2. **Add product → Facebook Login for Business → Settings**. Under **Valid OAuth Redirect URIs** enter
   `https://ig-1622-936085250839.europe-west3.run.app/ig/callback` and save.
3. **App settings → Basic**: App domain `1622art.com`, Privacy Policy URL (a privacy page on 1622art.com is needed),
   User data deletion: "Data deletion instructions URL" (the same privacy page can describe it: Hesabım → Hesabı sil and
   Instagram → Bağlantıyı kaldır). Save.
4. Copy the **App ID** (not secret; tell Claude) and put the **App Secret** into Secret Manager:

   ```powershell
   & "$env:LOCALAPPDATA\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd" secrets versions add ig-meta-app-secret --project gen-lang-client-0825727455 --data-file=-
   ```
   Paste the App Secret, press Enter, then Ctrl+Z and Enter.

5. While the app is in **Development** mode it works right away for people listed under **App roles → Roles**
   (add each chosen member's Facebook account as a Tester). For everyone else Meta must approve it:
   **App Review → Permissions and features** → request Advanced Access for `instagram_basic`, `pages_show_list`,
   `pages_read_engagement` and `business_management`, with a short screen recording of Hesabım → Instagram. Meta also
   asks for **Business Verification** (company documents). Review usually takes 1–4 weeks.

## 3. Claude (artwork recognition)

1. https://console.anthropic.com → **API Keys → Create key** (name it `1622art-instagram`).
2. Put it into Secret Manager the same way:

   ```powershell
   & "$env:LOCALAPPDATA\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd" secrets versions add ig-anthropic-key --project gen-lang-client-0825727455 --data-file=-
   ```

3. Cost: each new post is read once (picture + caption), roughly 1–2 US cents per 10 posts. Already-checked posts are
   never sent again.

## 4. Switch it on

After steps 2 and 3, the service needs the App ID and a restart to read the new secrets:

```powershell
& "$env:LOCALAPPDATA\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd" run services update ig-1622 --region europe-west3 --project gen-lang-client-0825727455 --update-env-vars META_APP_ID=PASTE_APP_ID_HERE
```

## 5. Choosing members

```powershell
python auth/roles.py add someone@example.com
python auth/roles.py remove someone@example.com
python auth/roles.py list
```

They must have signed in on 1622art.com once; the Instagram section appears the next time they open Hesabım.

## 6. Feed posts and stories on the 16/22 account (the button in Satış)

Admins see a round Instagram button on each work in Satış. “Gönderi ve story yükle” calls
`POST /ig/listing/<id>/share`: it publishes a **feed post** (carousel of the work’s photos, or a single image) with a
caption that includes the story type (Müzayedede / Satıldı / Satış), optional price, and the work’s site link, then a
**story** (1080×1920). Both go to @1622art.tr via `ig_conn/_site` / `meta-token`. Pressing again returns the existing
feed permalink and does not re-publish. Meta’s IG User Media docs state that **publishing stickers (link, poll,
location) on stories is not supported**; the only way to get a real link sticker is “Bağlantıyla paylaş” (manual).
`POST /ig/story` remains for older clients (story only).

1. That account must be an Instagram **professional** account linked to a Facebook Page (step 1).
2. Its token needs **`instagram_content_publish`** besides the read permissions. In the Meta app: **App Review →
   Permissions and features** → request it (Meta asks for a screen recording of the button in use; until approved it works
   for people with a role on the app). Then make a new token with that permission ticked and connect it again
   (Yönetim → Instagram → anahtar, or a new `meta-token` version and a restart).
   The same permission lets a new lot go out automatically as a carousel (or single image) plus an opening story on
   **@1622art.tr** when the lot is opened (l/?yonetim, MUZAYEDE.md / `ig_muzayede.py`). Videos are fetched by Instagram
   from the service's own `/market/vid/…` address, so the service must stay public (it is).
3. For automatic comments under the lot’s feed post when the güncel pey changes, the token also needs
   **`instagram_manage_comments`** (App Review → Permissions). Without it, carousel and stories still work; comments
   are skipped and logged.
4. Deploy `ig-1622` as usual (Dockerfile copies `ig_muzayede.py`). `SELF_URL` must be the public Cloud Run URL so the
   service can call itself to finish video processing and coalesced pey stories while Cloud Run allocates CPU.
   Nothing else to set. Pictures are put behind the image door only while Instagram fetches them, then deleted.

What Instagram does not allow: a link sticker (or any sticker) on a story posted by an app, so the lot address
(`1622art.com/l/?…`) is drawn on the story picture, and "Görseli indir" still saves a picture for posting by hand with
a link. Instagram limits posts made by apps (stories and feed posts together) to about **50 a day** per account; a
carousel is at most ten pieces. Pey stories are coalesced (60s window, latest pey only) so a burst of bids does not
burn that budget.

## What is stored, and where

| What | Where | Who can read it |
|---|---|---|
| Instagram access token (read-only, 60 days) | Firestore `art1622-web` → `ig_conn/{member}`, encrypted with the key in `ig-token-key` | only the service |
| Accounts a member follows | same document | only the service, shown to that member |
| Recognised artworks awaiting review | `ig_items`, pictures in the private bucket `16-22` | only the service, shown to that member |
| Approved artworks | `ig_public` | everyone, via `/ig/public`, credited and linked to the Instagram post |

Videos and posts that are not artworks are skipped; their pictures are not kept.
