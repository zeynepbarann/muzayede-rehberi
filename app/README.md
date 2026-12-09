# 16/22 art for iOS and Android

The apps are built with [Capacitor](https://capacitorjs.com) 6. They open https://1622art.com/?app=1 inside a native app shell,
so every change to the site reaches the apps at once, without a store update. `www/offline.html` is shown when there is no connection.

- App name: **16/22 art** · App ID (both stores): `com.art1622.app`
- Settings: `capacitor.config.json`
- Icons and launch screens: `resources/` (`icon-only.png`, `icon-foreground.png` + `icon-background.png` for Android adaptive
  icons, `splash.png`, `splash-dark.png`). They are drawn by `../brand/app-icons.html` (same drawing as `brand/logos.html`);
  after changing them run `npm run icons`, then `npx cap sync`.

## Sign-in inside the apps

Google blocks its sign-in page inside app web views, so the page uses the native plugin
`@capacitor-firebase/authentication` when it runs inside the app (`Capacitor.isNativePlatform()`):

- **Google** (iOS and Android): the plugin shows the native Google sheet and returns a credential (`skipNativeAuth: true`);
  the page signs in to Firebase (`art1622-web`) with it, so favourites and the account work exactly as on the web.
- **Apple** (iOS only, required by Apple when Google sign-in is offered): button "Apple ile devam et", shown only in the iOS app.
- Email and password sign-in works everywhere without any setup.
- On the website itself nothing changes (Google pop-up as before). The Apple button is not shown on the web; an Apple account
  can only sign in on the web after "Apple" is set up for the web too (Firebase → Authentication → Apple, with a Services ID).

The code is in `template.html` / `index.html` (search for `acctSocial`). Plugin settings are in `capacitor.config.json`
(`FirebaseAuthentication`), `android/variables.gradle` (`rgcfaIncludeGoogle`), `ios/App/Podfile`
(`CapacitorFirebaseAuthentication/Google`) and `ios/App/App/App.entitlements` (Sign in with Apple).

## Checklist: what only you can do

Everything in the code is ready; the steps below need your accounts, a Mac (or a cloud Mac) and the store consoles.

### 1. Developer accounts
- [ ] **Google Play Console**: https://play.google.com/console (25 USD once). New personal accounts must run a closed test with
      at least 12 testers for 14 days before the app can go to production; an organisation account (needs a D-U-N-S number) skips this.
- [ ] **Apple Developer Program**: https://developer.apple.com/programs (99 USD a year). Note your **Team ID**.

### 2. Android Studio on this PC
- [ ] Install Android Studio (it brings the Android SDK and Java 17; the Java 8 on this PC is too old).
- [ ] `cd app` → `npx cap open android`, let Gradle finish once.
- [ ] Create an upload key: Build → Generate Signed App Bundle → Create new… Keep the `.jks` file and its passwords safe and
      outside the repo; losing it means you cannot update the app (unless Play App Signing is on, which it is by default).

### 3. Firebase app registrations (project `art1622-web`)
Firebase console → Project settings → Your apps:
- [ ] **Android app** with package `com.art1622.app`. Add SHA-1 and SHA-256 fingerprints of
      (a) the debug key: in `app/android` run `gradlew signingReport`,
      (b) your upload key (`keytool -list -v -keystore upload.jks`), and
      (c) the **app signing key** from Play Console → Test and release → App integrity (after the first upload).
      Without (c) Google sign-in fails in the version downloaded from Google Play.
- [ ] Download `google-services.json` → put it in `app/android/app/`.
- [ ] **iOS app** with bundle ID `com.art1622.app` → download `GoogleService-Info.plist` → in Xcode drag it into `App/App`
      (tick "Copy items if needed" and the App target).
- [ ] In Xcode → App target → Info → URL Types: add one with URL Schemes = the `REVERSED_CLIENT_ID` value from
      `GoogleService-Info.plist` (needed for Google sign-in on iOS).
- [ ] Authentication → Sign-in method: Google is on already; turn on **Apple** (for the iOS app nothing else is needed there).
- [ ] Authentication → Settings → Authorized domains: `1622art.com` must be listed (it is, if web sign-in works).

These two files are not secret in the usual sense, but keep them out of public repos if you prefer; they are not committed now.

### 4. iOS build (needs a Mac, or a cloud Mac)
- [ ] **On a Mac**: install Xcode and CocoaPods, then `cd app && npm install && npx cap sync ios` (this runs `pod install`),
      `npx cap open ios`.
- [ ] **Without a Mac**: Codemagic (codemagic.io, free minutes each month) or Ionic Appflow can build and upload to
      App Store Connect from the GitHub repo. Codemagic needs an App Store Connect API key (App Store Connect → Users and Access →
      Integrations) and the `GoogleService-Info.plist` added as a file in its build settings.
- [ ] Xcode → App target → Signing & Capabilities: choose your **Team**; check that "Sign in with Apple" is listed
      (it comes from `App.entitlements`). In the Apple Developer site the App ID `com.art1622.app` needs the
      "Sign in with Apple" capability (Xcode does this automatically with automatic signing).
- [ ] Product → Archive → Distribute App → App Store Connect. Test it with TestFlight first.

### 5. Android build
- [ ] Android Studio → Build → Generate Signed App Bundle → `.aab` → upload to Play Console (internal testing track first).

### 6. Store listings
| | Google Play | App Store |
|---|---|---|
| Texts | App name, short description (80 chars), full description | Name, subtitle, description, keywords, support URL |
| Images | 512×512 icon (`resources/icon.png` scaled), 1024×500 feature graphic, at least 2 phone screenshots | iPhone 6.9" (or 6.7") screenshots; iPad screenshots only if iPad stays enabled |
| Privacy | **Privacy policy URL**, Data safety form: email address and name (sign-in), user IDs, saved favourites; not sold, not used for ads | **Privacy policy URL**, App Privacy: email address, name, user ID, linked to the user, not used for tracking |
| Rating | Content rating questionnaire | Age rating questionnaire |
| Account deletion | Must be possible in the app and via a web link (done: Hesabım → Hesabı sil) | Same (done) |

- [ ] Publish a privacy policy page on the site (for example `https://1622art.com/gizlilik`) that names the data above, Firebase
      (Google) as processor, and how to delete the account.
- [ ] Reviewer notes for Apple: a test e-mail account and password, and a sentence on what the app adds beyond the website.

## Building

**On a Mac, the easy way:** double-click `app/open-ios.command` (or run `npm run mac` in `app/`). It installs CocoaPods if
missing, runs `npm install`, `npx cap sync ios` and `pod install`, then opens `App.xcworkspace` in Xcode. Always open the
`.xcworkspace`, never `App.xcodeproj`: without the pods, Xcode says "unable to open base configuration reference".
If macOS blocks the double-click, right-click it → Open.

```
cd app
npm install
npx cap sync
npx cap open android   # Android Studio: Build > Generate Signed App Bundle (.aab) for Google Play
npx cap open ios       # on a Mac, Xcode: Product > Archive, then upload to App Store Connect
```

## Known points before review

- **Apple review (guideline 4.2)**: apps that only show a website can be rejected. Native features that help: push
  notifications when a favourite artist's work comes up or an auction is about to end, sharing, and native sign-in (done).
- The app loads the live site, so a site change that breaks sign-in breaks it in the apps too; test the app after such changes.
