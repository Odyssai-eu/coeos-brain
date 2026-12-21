#!/usr/bin/env bash
# Déclare le câble réseau facultatif au démarrage (à lancer sur l'hôte, une
# fois, avec sudo). Rejouable.
#
#   sudo scripts/cable-facultatif.sh
#
# Sans cela, une box démarrée sans câble attend le câble deux minutes avant de
# lancer Docker : le hotspot de première connexion paraît après plus de trois
# minutes. Le script n'écrit qu'un fichier, /etc/netplan/60-coeos-cable-facultatif.yaml,
# et ne coupe aucune connexion. Pour revenir en arrière : supprimer ce fichier,
# puis « sudo netplan generate ».
set -euo pipefail

NOM=60-coeos-cable-facultatif
ATTENTE=/run/systemd/system/systemd-networkd-wait-online.service.d/10-netplan.conf

if [ "$(id -u)" != 0 ]; then
  echo "À lancer avec sudo : sudo $0" >&2
  exit 1
fi
if ! command -v netplan >/dev/null; then
  echo "netplan est introuvable : rien à faire sur cette machine." >&2
  exit 1
fi

# Une carte filaire par ligne : les clés de premier niveau de « ethernets ».
CARTES="$(netplan get ethernets | sed -n 's/^\([^ #][^:]*\):.*$/\1/p')"
if [ -z "$CARTES" ]; then
  echo "Aucune carte réseau filaire déclarée dans netplan : rien à faire."
  exit 0
fi

for CARTE in $CARTES; do
  if [ "$(netplan get "ethernets.$CARTE.optional")" = "true" ]; then
    echo "$CARTE : déjà facultatif"
  else
    netplan set --origin-hint "$NOM" "ethernets.$CARTE.optional=true"
    echo "$CARTE : déclaré facultatif"
  fi
done

# Valide la configuration et réécrit la consigne d'attente du démarrage. Aucune
# connexion n'est redémarrée.
netplan generate

if [ -f "$ATTENTE" ] && grep -q '^ExecStart=/' "$ATTENTE"; then
  echo "Le démarrage attend encore une carte réseau :"
  grep '^ExecStart=/' "$ATTENTE"
  exit 1
fi
echo "Au prochain démarrage, la box n'attendra plus le câble."
