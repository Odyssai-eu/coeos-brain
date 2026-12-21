#!/bin/sh
# Les reglages choisis dans l administration (fournisseur, cle, modele) arrivent
# par /config/lightrag.env, ecrit par l admin. Ils priment sur l environnement
# du compose, qui ne sert plus que d amorce a la premiere installation.
# Un simple redemarrage du conteneur relit ce fichier.
CONFIG_ENV="${CONFIG_ENV:-/config/lightrag.env}"
if [ -f "$CONFIG_ENV" ]; then
  set -a
  . "$CONFIG_ENV"
  set +a
fi

# L index porte le nom de son embedder (modele + dimension). Si ce nom a change
# depuis le dernier demarrage, les vecteurs en place sont illisibles et LightRAG
# refuse meme de demarrer quand la dimension differe : l index repart de zero.
# L ancien est garde une fois dans index-precedent ; les documents et leurs
# originaux, eux, restent dans le vault.
DATA="${WORKING_DIR:-/data}"
MARK="$DATA/.embedder"
if [ -d "$DATA" ] && [ -n "$EMBEDDING_MODEL" ]; then
  WANT="$EMBEDDING_MODEL|$EMBEDDING_DIM"
  HAVE=""
  [ -f "$MARK" ] && HAVE="$(cat "$MARK")"
  if [ -n "$HAVE" ] && [ "$HAVE" != "$WANT" ]; then
    rm -rf "$DATA/index-precedent"
    mkdir "$DATA/index-precedent"
    for item in "$DATA"/* "$MARK"; do
      [ -e "$item" ] || continue
      [ "$item" = "$DATA/index-precedent" ] && continue
      mv "$item" "$DATA/index-precedent/"
    done
    echo "index remis a zero : embedder $HAVE -> $WANT (ancien index dans index-precedent)"
  fi
  printf '%s\n' "$WANT" > "$MARK"
fi

exec "$@"
