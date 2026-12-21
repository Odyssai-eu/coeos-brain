#!/usr/bin/env bash
# Installe la box : démarre les services s'ils ne tournent pas, crée le compte
# Forgejo, le dépôt du vault et le vault lui-même. Idempotent.
# Usage (sur l'hôte, une fois le .env rempli) : ./scripts/setup.sh
set -euo pipefail

cd "$(dirname "$0")/.."
[ -f .env ] || { echo "copie .env.example vers .env et renseigne-le d'abord" >&2; exit 1; }
set -a; . ./.env; set +a

: "${BRAIN_USER:?BRAIN_USER manquant dans .env}"
: "${BRAIN_PASSWORD:=$(openssl rand -hex 12)}"
: "${VAULT_REPO:=shared-memory}"
: "${VAULT_DIR:?VAULT_DIR manquant dans .env}"

# Le dossier du vault doit exister avant le premier démarrage : sinon Docker le
# crée lui-même, au nom de root, et la gateway ne peut plus y écrire.
[ -d "$VAULT_DIR" ] || mkdir -p "$VAULT_DIR"

# Box neuve : on démarre les services. Box qui tourne : on n'y touche pas (un
# redémarrage de LightRAG en pleine indexation abîme l'index).
if ! docker ps --format '{{.Names}}' | grep -qx brain-forgejo; then
  echo "démarrage des services..."
  docker compose up -d --build
fi

# token admin de l'UI (lu aussi par le conteneur admin via /brain) — créé
# côté hôte pour rester lisible par l'utilisateur (sinon le conteneur le
# crée root:root 0600 et personne ne peut le lire)
[ -f .admin-token ] || { openssl rand -hex 24 > .admin-token; chmod 600 .admin-token; }

FJ="docker exec --user 1000:1000 brain-forgejo forgejo --config /data/gitea/conf/app.ini"

echo "attente des migrations Forgejo..."
for _ in $(seq 1 60); do
  sleep 10
  title=$(curl -sf "http://localhost:3001/" | grep -o '<title>[^<]*' | head -1) || true
  [ -n "$title" ] && ! printf '%s' "$title" | grep -q Installation && break
done
printf 'page Forgejo : %s\n' "$title"

if $FJ admin user list 2>/dev/null | grep -q "^[0-9].* ${BRAIN_USER} "; then
  echo "compte $BRAIN_USER : déjà là"
else
  $FJ admin user create --username "$BRAIN_USER" --password "$BRAIN_PASSWORD" \
     --email "$BRAIN_USER@coeos.local" --admin --must-change-password=false > /dev/null
  echo "compte $BRAIN_USER créé (mot de passe dans .env : BRAIN_PASSWORD)"
  grep -q '^BRAIN_PASSWORD=' .env \
    && sed -i "s/^BRAIN_PASSWORD=.*/BRAIN_PASSWORD=$BRAIN_PASSWORD/" .env \
    || echo "BRAIN_PASSWORD=$BRAIN_PASSWORD" >> .env
fi
# change-password pose must_change_password=true, ce qui bloque git http :
# on force le flag à false (flags avant le nom, urfave/cli n'analyse pas
# ce qui suit le premier argument positionnel).
$FJ admin user must-change-password --unset "$BRAIN_USER" > /dev/null 2>&1 || true

if curl -sf -u "$BRAIN_USER:$BRAIN_PASSWORD" "http://localhost:3001/api/v1/repos/$BRAIN_USER/$VAULT_REPO" > /dev/null; then
  echo "dépôt $VAULT_REPO : déjà là"
else
  curl -sf -u "$BRAIN_USER:$BRAIN_PASSWORD" -H "Content-Type: application/json" \
    -d "{\"name\":\"$VAULT_REPO\",\"private\":true,\"default_branch\":\"main\"}" \
    http://localhost:3001/api/v1/user/repos > /dev/null
  echo "dépôt $BRAIN_USER/$VAULT_REPO créé"
fi

VAULT_GIT_USER="$BRAIN_USER" VAULT_GIT_PASSWORD="$BRAIN_PASSWORD" \
  scripts/init-vault.sh "$VAULT_DIR" "http://localhost:3001/$BRAIN_USER/$VAULT_REPO.git"

echo
echo "Forgejo      : http://$BRAIN_HOST:3001  (git ssh : $BRAIN_HOST:2222)"
echo "LightRAG     : http://$BRAIN_HOST:8767  (embedder et LLM passent par"
echo "               OpenRouter : rien a telecharger sur l'hote)"
