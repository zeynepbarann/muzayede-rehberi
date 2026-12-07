# 16/22 for iOS and Android

The apps are built with [Capacitor](https://capacitorjs.com). They open https://1622art.com inside a native app shell, so every
change to the site reaches the apps at once, without a store update. `www/offline.html` is shown when there is no connection.

- App name: **1622 art** · App ID (both stores): `com.art1622.app`
- Icons and launch screens: `resources/icon.png` (1024×1024) and `resources/splash.png`; regenerate all sizes with `npm run icons`
- Settings: `capacitor.config.json`

## What is needed before publishing

| | Google Play | App Store |
|---|---|---|
| Account | Google Play Console, 25 USD once | Apple Developer Program, 99 USD a year |
| Build tool | Android Studio (includes the Android SDK and Java 17), on Windows | Xcode, which only runs on a Mac (or a cloud Mac service such as Codemagic) |
| Store page | Short and full description, at least 2 phone screenshots, a 512×512 icon, a 1024×500 feature graphic | Description, keywords, 6.7" and 6.5" iPhone screenshots, support URL |
| Privacy | Privacy policy URL, Data safety form (email address for sign-in, favourites) | Privacy policy URL, App Privacy answers (email address, linked to the user, not used for tracking) |
| Accounts | Account deletion must be possible in the app and on the web (done: Hesabım → Hesabı sil) | Same requirement (done) |

## Building

```
cd app
npm install
npx cap sync
npx cap open android   # Android Studio: Build > Generate Signed App Bundle (.aab) for Google Play
npx cap open ios       # on a Mac, Xcode: Product > Archive, then upload to App Store Connect
```

## Known points before review

- **Google sign-in inside the app**: Google blocks its sign-in window inside app web views. Email and password sign-in works;
  Google sign-in in the apps needs the native plugin `@capacitor-firebase/authentication` and the iOS/Android app IDs added in
  the Firebase project `art1622-web`.
- **Apple review (guideline 4.2)**: apps that only show a website can be rejected. Native features that help: push
  notifications when a favourite artist's work comes up or an auction is about to end, sharing, and Apple sign-in (required by
  Apple when Google sign-in is offered in an iOS app).
