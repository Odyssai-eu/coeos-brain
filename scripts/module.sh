#!/usr/bin/env bash
# Allume ou éteint un module de la box (à lancer sur l'hôte, depuis n'importe
# où). Un module est un service du compose rangé dans un profil du même nom,
# éteint tant qu'on ne l'allume pas.
#
#   scripts/module.sh cd on      construit et démarre le lecteur de CD
#   scripts/module.sh cd off     l'arrête et supprime son conteneur
#   scripts/module.sh            liste les modules et leur état
#
# La règle : un module est allumé tant que son conteneur existe. Les mises à
# jour reconstruisent les modules allumés et laissent les autres éteints.
set -euo pipefail
cd "$(dirname "$0")/.."

# Le projet compose de la box : celui du conteneur d'administration s'il tourne.
PROJET="$(docker inspect brain-admin \
  --format '{{index .Config.Labels "com.docker.compose.project"}}' 2>/dev/null || true)"
COMPOSE=(docker compose)
[ -n "$PROJET" ] && COMPOSE+=(-p "$PROJET")

MODULES="$("${COMPOSE[@]}" config --profiles)"
NOM="${1:-}"
ACTION="${2:-}"

if [ -z "$NOM" ]; then
  for M in $MODULES; do
    # Un profil sans service du même nom n'est pas un module.
    "${COMPOSE[@]}" --profile "$M" config --services | grep -qx "$M" || continue
    if [ -n "$("${COMPOSE[@]}" --profile "$M" ps -a -q "$M")" ]; then
      echo "$M : allumé"
    else
      echo "$M : éteint"
    fi
  done
  exit 0
fi

if ! printf '%s\n' "$MODULES" | grep -qx "$NOM" \
   || ! "${COMPOSE[@]}" --profile "$NOM" config --services | grep -qx "$NOM"; then
  echo "module inconnu : $NOM" >&2
  exit 2
fi

case "$ACTION" in
  on)
    "${COMPOSE[@]}" --profile "$NOM" up -d --build "$NOM"
    echo "$NOM : allumé"
    ;;
  off)
    "${COMPOSE[@]}" --profile "$NOM" rm -sf "$NOM"
    echo "$NOM : éteint"
    ;;
  *)
    echo "usage : scripts/module.sh [<module> on|off]" >&2
    exit 2
    ;;
esac
