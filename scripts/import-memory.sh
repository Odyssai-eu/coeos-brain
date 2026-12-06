#!/usr/bin/env bash
# Reprend une memoire existante (journal et wiki) dans le vault de la box.
#
#   scripts/import-memory.sh <dossier>
#
# <dossier> est sur la box et a la forme du vault : daily/AAAA-MM-JJ.md et
# knowledge/**/*.md (par exemple une copie du depot shared-memory). Rejouable :
# rien de ce qui est deja dans le vault n est remplace, et le wiki de nuit ne
# recompile pas ce qui est repris (gateway/importer.py).
set -euo pipefail

SRC="${1:-}"
if [ -z "$SRC" ] || [ ! -d "$SRC" ]; then
  echo "usage : scripts/import-memory.sh <dossier contenant daily/ et knowledge/>" >&2
  exit 2
fi
if [ ! -d "$SRC/daily" ] && [ ! -d "$SRC/knowledge" ]; then
  echo "$SRC ne contient ni daily/ ni knowledge/ : rien à reprendre." >&2
  exit 2
fi

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
NAME="$(date +%Y%m%d-%H%M%S)"
STAGE="$ROOT/import/$NAME"
mkdir -p "$STAGE"
trap 'rm -rf "$STAGE"' EXIT
for d in daily knowledge; do
  if [ -d "$SRC/$d" ]; then cp -R "$SRC/$d" "$STAGE/"; fi
done

# La passerelle voit le dossier de la box en lecture seule sous /brain.
docker exec -w /app brain-gateway python importer.py "/brain/import/$NAME"
echo "Repris. Le vault part sur la forge dans la minute ; la recherche le voit déjà."
