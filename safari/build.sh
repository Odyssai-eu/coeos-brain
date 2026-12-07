#!/bin/bash
# Construit l'app macOS « Coeos Memoriser » (et son extension Safari), la signe
# Developer ID, la notarise et l'installe dans /Applications. Safari n'accepte une
# extension hors App Store que signee Developer ID ET notariee (Safari 18.4 et
# suivants) ; sinon seulement avec « Autoriser les extensions non signees ».
#   ./build.sh                 construit, notarise, installe, lance l'app
#   ./build.sh --no-open       idem sans lancer l'app
#   ./build.sh --no-notarize   sans notarisation (Safari exigera les extensions non signees)
# Notariee, l'app est aussi rangee dans dist/Coeos-Memoriser.zip, que la box sert.
set -euo pipefail
cd "$(dirname "$0")"

OPEN=1
NOTARIZE=1
for arg in "$@"; do
  case "$arg" in
    --no-open) OPEN=0 ;;
    --no-notarize) NOTARIZE=0 ;;
    *) echo "option inconnue : $arg" >&2; exit 2 ;;
  esac
done

VERSION=$(tr -d '[:space:]' < VERSION)
BUILD=$(( $(cat .build-number 2>/dev/null || echo 0) + 1 ))
echo "$BUILD" > .build-number

TEAM=U2YXX868N2
IDENTITY="Developer ID Application: Dupont Sophie ($TEAM)"
KEY_DIR="${AC_API_KEY_DIR:-$HOME/.appstoreconnect}"
if ! security find-identity -v -p codesigning | grep -q "$IDENTITY"; then
  # Mac sans le certificat : signature ad hoc, pas de notarisation possible.
  echo "certificat Developer ID absent : signature ad hoc, sans notarisation" >&2
  IDENTITY=-
  NOTARIZE=0
fi

# Construction dans un dossier local (APFS), jamais sur un partage.
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
xcodebuild -quiet -project "Coeos Memoriser.xcodeproj" -scheme "Coeos Memoriser (macOS)" \
  -configuration Release -destination "generic/platform=macOS" -derivedDataPath "$WORK" \
  MARKETING_VERSION="$VERSION" CURRENT_PROJECT_VERSION="$BUILD" CODE_SIGNING_ALLOWED=NO build \
  2> >(grep -E "error|warning: .*(swift|plist)" >&2 || true)

APP="$WORK/Build/Products/Release/Coeos Memoriser.app"
APPEX="$APP/Contents/PlugIns/Coeos Memoriser Extension.appex"

# Signature ici plutot que par Xcode : droits ecrits a la main (sans get-task-allow,
# que la notarisation refuse), runtime durci, horodatage. L'extension d'abord.
sign() {
  local target=$1 entitlements=$2
  if [ "$IDENTITY" = "-" ]; then
    codesign --force --sign - --entitlements "$entitlements" "$target"
  else
    codesign --force --sign "$IDENTITY" --options runtime --timestamp \
      --entitlements "$entitlements" "$target"
  fi
}
ENT="$WORK/sandbox-network.entitlements"
cat > "$ENT" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>com.apple.security.app-sandbox</key>
	<true/>
	<key>com.apple.security.network.client</key>
	<true/>
</dict>
</plist>
PLIST
sign "$APPEX" "$ENT"
sign "$APP" "$ENT"
codesign --verify --deep --strict "$APP"

if [ "$NOTARIZE" -eq 1 ]; then
  KEY_FILE="$(ls "$KEY_DIR"/AuthKey_*.p8 2>/dev/null | head -1 || true)"
  ISSUER="$(grep -oE '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}' "$KEY_DIR/ids" 2>/dev/null | head -1 || true)"
  if [ -n "$KEY_FILE" ] && [ -n "$ISSUER" ]; then
    KEY_ID="$(basename "$KEY_FILE" .p8)"; KEY_ID="${KEY_ID#AuthKey_}"
    NOTARY=(--key "$KEY_FILE" --key-id "$KEY_ID" --issuer "$ISSUER")
  elif [ -n "${AC_NOTARY_PROFILE:-}" ]; then
    NOTARY=(--keychain-profile "$AC_NOTARY_PROFILE")
  else
    echo "aucun identifiant de notarisation (cle dans $KEY_DIR ou AC_NOTARY_PROFILE) ;" \
         "relancer avec --no-notarize pour s'en passer" >&2
    exit 1
  fi
  ZIP="$WORK/notarize.zip"
  ditto -c -k --keepParent "$APP" "$ZIP"
  echo "notarisation en cours (quelques minutes)..."
  xcrun notarytool submit "$ZIP" "${NOTARY[@]}" --wait --timeout 30m | tee "$WORK/notary.log"
  grep -q "status: Accepted" "$WORK/notary.log" || { echo "notarisation refusee" >&2; exit 1; }
  xcrun stapler staple "$APP"
  # Copie servie par la box (onglet Raccourcis, /extension/safari.zip) : a
  # committer pour que la prochaine version de la box la distribue.
  mkdir -p dist
  rm -f dist/Coeos-Memoriser.zip
  ditto -c -k --keepParent "$APP" dist/Coeos-Memoriser.zip
fi

DEST="/Applications/Coeos Memoriser.app"
OLD="$HOME/Applications/Coeos Memoriser.app"   # emplacement des premiers builds
if [ -d "$OLD" ]; then
  pluginkit -r "$OLD/Contents/PlugIns/Coeos Memoriser Extension.appex" 2>/dev/null || true
  rm -rf "$OLD"
fi
rm -rf "$DEST"
ditto "$APP" "$DEST"

if [ "$OPEN" -eq 1 ]; then
  open "$DEST"
fi
echo "OK -> $DEST v$VERSION (build $BUILD)$([ "$NOTARIZE" -eq 1 ] && echo ', notariee')"
