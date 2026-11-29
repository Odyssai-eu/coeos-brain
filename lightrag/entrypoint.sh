#!/bin/sh
# Les reglages choisis dans l administration (fournisseur, cle, modele) arrivent
# par /config/lightrag.env, ecrit par l admin. Ils priment sur l environnement
# du compose, qui ne sert plus que d amorce a la premiere installation.
# Un simple redemarrage du conteneur relit ce fichier.
if [ -f /config/lightrag.env ]; then
  set -a
  . /config/lightrag.env
  set +a
fi
exec "$@"
