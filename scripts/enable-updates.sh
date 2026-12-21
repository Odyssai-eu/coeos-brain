#!/usr/bin/env bash
# Active les mises a jour de la box depuis son depot git (a lancer sur l hote,
# une fois, depuis le dossier du compose). Rejouable.
#
#   scripts/enable-updates.sh https://github.com/Odyssai-eu/coeos-brain.git [vX.Y.Z]
#
# Adresse https (depot public) : un seul passage, sans cle.
# Adresse ssh (depot prive), 1er passage : cree la cle de deploiement et affiche sa partie publique, a
#   declarer en LECTURE SEULE sur le depot (GitHub : Settings, Deploy keys).
# 2e passage : le depot repond ; un dossier copie sans .git est rattache a la
#   version donnee (ou a la plus recente) sans toucher a ses fichiers.
set -euo pipefail
cd "$(dirname "$0")/.."

URL="${1:-}"
TAG="${2:-}"
if [ -z "$URL" ]; then
  echo "usage : scripts/enable-updates.sh <url-git> [vX.Y.Z]" >&2
  exit 2
fi

case "$URL" in https://*) SSH=false ;; *) SSH=true ;; esac

if $SSH; then
  KEY=.deploy-key
  HOSTS=.update-known-hosts
  HOST="$(printf '%s' "$URL" | sed -E 's#^(ssh://)?([^@]+@)?([^:/]+).*#\3#')"

  if [ ! -f "$KEY" ]; then
    ssh-keygen -q -t ed25519 -N "" -C "coeos-brain box $(hostname)" -f "$KEY"
    echo "Cle de deploiement creee : $KEY"
  fi
  chmod 600 "$KEY"

  if [ ! -s "$HOSTS" ]; then
    ssh-keyscan -t ed25519 "$HOST" > "$HOSTS" 2>/dev/null
    chmod 644 "$HOSTS"
    echo "Empreinte de $HOST enregistree (a comparer a celle que publie l hebergeur) :"
    ssh-keygen -lf "$HOSTS"
  fi

  export GIT_SSH_COMMAND="ssh -i $PWD/$KEY -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=$PWD/$HOSTS"
fi

[ -d .git ] || git init -q -b main
git remote remove origin 2>/dev/null || true
git remote add origin "$URL"

if ! git fetch -q --tags --force origin 2>/dev/null; then
  if ! $SSH; then
    echo "Le depot ne repond pas : $URL" >&2
    exit 1
  fi
  echo
  echo "Le depot ne repond pas encore a cette cle. Declarer cette cle publique en"
  echo "lecture seule sur le depot, puis relancer ce script :"
  echo
  cat "$KEY.pub"
  exit 0
fi

if ! git rev-parse -q --verify HEAD >/dev/null 2>&1; then
  if [ -z "$TAG" ]; then
    TAG="$(git tag -l 'v[0-9]*.[0-9]*.[0-9]*' --sort=-v:refname | head -n 1)"
  fi
  if [ -z "$TAG" ]; then
    echo "Aucune version etiquetee (vX.Y.Z) dans le depot." >&2
    exit 1
  fi
  # Le dossier est une copie sans historique : on le rattache a la version,
  # ses fichiers restent tels quels. Les ecarts eventuels s affichent ensuite.
  git reset -q "$TAG"
  git checkout -q --detach "$TAG" 2>/dev/null || true
  echo "Dossier rattache a la version $TAG."
fi

echo "Version installee : $(git describe --tags --always)"
ECARTS="$(git status --short)"
if [ -n "$ECARTS" ]; then
  echo "Fichiers qui different de cette version :"
  echo "$ECARTS"
fi
echo "Mises a jour actives."
