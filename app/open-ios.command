#!/bin/bash
# Double-click on a Mac: prepares the iOS project (npm packages, CocoaPods) and opens it in Xcode.
set -e
cd "$(dirname "$0")"

if ! command -v node >/dev/null 2>&1; then
  echo "Node.js is not installed. Install it from https://nodejs.org (LTS), then double-click this file again."
  read -r -p "Press Return to close." _; exit 1
fi

if ! command -v pod >/dev/null 2>&1; then
  echo "Installing CocoaPods (once)..."
  if command -v brew >/dev/null 2>&1; then brew install cocoapods
  else echo "Your Mac password may be asked for:"; sudo gem install cocoapods
  fi
fi

npm install
npx cap sync ios
# cap sync runs pod install; run it again in case it was skipped
(cd ios/App && pod install)

# opens App.xcworkspace (not App.xcodeproj, which gives "unable to open base configuration reference")
npx cap open ios
