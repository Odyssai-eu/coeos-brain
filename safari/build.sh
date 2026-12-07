#!/bin/bash
# Construit l'app macOS « Coeos Memoriser » (et son extension Safari), signee
# Developer ID, et l'installe dans ~/Applications. Safari la voit des que l'app
# a ete lancee une fois.
#   ./build.sh            construit, installe, lance l'app
#   ./build.sh --no-open  construit et installe seulement
set -euo pipefail
cd "$(dirname "$0")"

VERSION=$(tr -d '[:space:]' < VERSION)
BUILD=$(( $(cat .build-number 2>/dev/null || echo 0) + 1 ))
echo "$BUILD" > .build-number

TEAM=U2YXX868N2
IDENTITY="Developer ID Application: Dupont Sophie ($TEAM)"
SIGN=(CODE_SIGN_STYLE=Manual "CODE_SIGN_IDENTITY=$IDENTITY" DEVELOPMENT_TEAM=$TEAM
      "OTHER_CODE_SIGN_FLAGS=--timestamp")
if ! security find-identity -v -p codesigning | grep -q "$IDENTITY"; then
  # Mac sans le certificat : signature ad hoc, Safari exigera alors
  # « Autoriser les extensions non signees » (menu Developpement).
  echo "certificat Developer ID absent : signature ad hoc" >&2
  SIGN=(CODE_SIGN_STYLE=Manual CODE_SIGN_IDENTITY=- DEVELOPMENT_TEAM= "OTHER_CODE_SIGN_FLAGS=")
fi

# Construction dans un dossier local (APFS), jamais sur un partage.
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
xcodebuild -quiet -project "Coeos Memoriser.xcodeproj" -scheme "Coeos Memoriser (macOS)" \
  -configuration Release -destination "generic/platform=macOS" -derivedDataPath "$WORK" \
  MARKETING_VERSION="$VERSION" CURRENT_PROJECT_VERSION="$BUILD" \
  "${SIGN[@]}" build

APP="$WORK/Build/Products/Release/Coeos Memoriser.app"
codesign --verify --deep --strict "$APP"
DEST="$HOME/Applications/Coeos Memoriser.app"
mkdir -p "$HOME/Applications"
rm -rf "$DEST"
ditto "$APP" "$DEST"

if [ "${1:-}" != "--no-open" ]; then
  open "$DEST"
fi
echo "OK -> $DEST v$VERSION (build $BUILD)"
