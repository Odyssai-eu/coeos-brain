#!/usr/bin/env bash
# Cree le vault de la box : un clone du depot de sa forge. Rejouable.
#
#   scripts/init-vault.sh <dossier> <url-du-depot>
#
# Appele par scripts/setup.sh. Les identifiants http sont lus dans VAULT_GIT_USER
# et VAULT_GIT_PASSWORD, jamais sur la ligne de commande.
#
# Une regle : le vault est le clone du depot de la forge.
#   - depot vide (box neuve) : un premier commit est cree puis pousse. Sans lui la
#     gateway ne peut rien envoyer : elle se recale sur la branche de la forge
#     avant chaque envoi, et une forge vide n a pas de branche.
#   - depot deja rempli (volumes gardes, dossier perdu) : le vault en est le clone.
# Un dossier qui contient des fichiers sans etre un depot git n est jamais touche.
set -euo pipefail

DIR="${1:-}"
URL="${2:-}"
if [ -z "$DIR" ] || [ -z "$URL" ]; then
  echo "usage : scripts/init-vault.sh <dossier> <url-du-depot>" >&2
  exit 2
fi

if [ -d "$DIR/.git" ]; then
  echo "vault $DIR : déjà là"
  exit 0
fi

mkdir -p "$DIR" 2>/dev/null || true
if [ ! -d "$DIR" ] || [ ! -w "$DIR" ]; then
  echo "vault $DIR : dossier non inscriptible par $(id -un)." >&2
  echo "S'il a été créé par Docker (compose lancé avant setup.sh) :" >&2
  echo "  sudo chown $(id -u):$(id -g) $DIR" >&2
  exit 1
fi
if [ -n "$(ls -A "$DIR")" ]; then
  echo "vault $DIR : le dossier contient déjà des fichiers et n'est pas un dépôt git." >&2
  echo "Rien n'a été touché." >&2
  exit 1
fi

export VAULT_GIT_USER="${VAULT_GIT_USER:-}"
export VAULT_GIT_PASSWORD="${VAULT_GIT_PASSWORD:-}"
export GIT_TERMINAL_PROMPT=0
HELPER='!f() { test "$1" = get || exit 0; printf "username=%s\npassword=%s\n" "$VAULT_GIT_USER" "$VAULT_GIT_PASSWORD"; }; f'

g() {
  git -C "$DIR" -c credential.helper= -c "credential.helper=$HELPER" \
      -c user.name=coeos-brain -c user.email=coeos-brain@localhost "$@"
}

# Le dossier etait vide : en cas d echec on le rend vide, pour pouvoir relancer.
undo() {
  rm -rf "$DIR/.git" "$DIR/README.md"
}
trap undo ERR

git init -q -b main "$DIR"

if ! REFS="$(g ls-remote "$URL" refs/heads/main 2>/dev/null)"; then
  undo
  echo "vault $DIR : le dépôt de la forge ne répond pas ($URL)." >&2
  exit 1
fi

if [ -n "$REFS" ]; then
  g fetch -q "$URL" "+refs/heads/main:refs/remotes/origin/main"
  g reset -q --hard refs/remotes/origin/main
  echo "vault $DIR : clone du dépôt de la forge"
else
  printf '# Vault\n\nContenu écrit par la box : `sources/`, `originals/`, `daily/`, `knowledge/`.\n' \
    > "$DIR/README.md"
  g add README.md
  g commit -q -m "vault: premier commit"
  g push -q "$URL" HEAD:refs/heads/main
  g update-ref refs/remotes/origin/main HEAD
  echo "vault $DIR : créé, premier commit envoyé sur la forge"
fi
trap - ERR
