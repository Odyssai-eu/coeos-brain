# Handoff complet — Mac mini « memory » (second brain de Thierry)

État vérifié le 2026-11-24 ; RAM, kernel, horloge et services revérifiés le 2026-11-27. Rédigé par l'agent de la session `shared-memory`.
Ce document est l'**ops manual** de la box ; l'état produit/décisions est dans
`docs/HANDOFF-new-coeos.md` (même dépôt).

## 1. La machine

| | |
|---|---|
| Matériel | Mac mini mi-2010 (`Macmini4,1`), Core 2 Duo P8600 2,4 GHz (x86_64, **sous x86-64-v2**) |
| RAM | **16 Go DDR3**, montées le 27/11 (15 Gi vus par l'OS, aucune erreur mémoire au boot). Détail des barrettes non lu : `dmidecode` demande sudo |
| Disque | SSD 240 Go. `/` = 232 Go (`lvextend -l +100%FREE` + `resize2fs` déjà appliqués), ~12 Go utilisés |
| OS | Ubuntu Server 24.04.3 LTS, kernel 6.8.0-151-generic au 27/11 (suit `unattended-upgrades`), ext4 + LVM (`ubuntu-vg/ubuntu-lv`) |
| Réseau | Ethernet `enp4s0f0` (networkd, **unmanaged par NetworkManager**), WiFi `wlp3s0b1` (NM, brcmsmac, disconnectée par défaut), plus un dongle USB `wlx8c882b00022b` (RT5370, pilote `rt2800usb`, 2,4 GHz) pour le hotspot de première connexion (§7.3) ; il remplace depuis le 06/12 le dongle du 05/12 (`wlx38a28cc23407`, cassé). Le nom d'un dongle porte son adresse matérielle : à chaque remplacement le profil `coeos-hotspot` suit seul la nouvelle carte (`hotspot.rebind`). Hostname `memory`, mDNS `memory.local` (publié par avahi sur la box : marche sur tout réseau). `memory.lan` n'existe que chez Sophie, c'est le DNS de son routeur |
| IP | **DHCP** : `.105` → `.106` → `.107` à ce jour. Avant tout diagnostic, retrouver la box : `arp -a | grep c8:bc:c8` (MAC `c8:bc:c8:a3:45:73`) ou `dns-sd -B _ssh._tcp local.` |
| Uptime | redémarrée le 27/11 pour la RAM ; avant cela 4 j 17 h sans incident au 24/11 |

Swap : `/swap.img` 2 Go (installateur) + `/swapfile` 4 Go (ajouté, fstab) — posé quand la box n'avait que 1,7 Gi, conservé.

## 2. Les accès

| Quoi | Où | Qui |
|---|---|---|
| SSH admin | `ssh coeos@memory.local` — **clé ED25519 de Sophie posée** dans `~/.ssh/authorized_keys` | Sophie/ops |
| Mots de passe | `/home/coeos/.brain-credentials` (0600) : mot de passe système `coeos` (aléatoire final, ≠ `ulysse` qui était provisoire) et mot de passe Forgejo `thierry`. Le mot de passe Forgejo est aussi dans `~/coeos-brain/.env` (`BRAIN_PASSWORD`, 0600) ; le clone `~/shared-memory` le lit là par un credential helper git (aucun mot de passe dans son `.git/config`) | sur la box uniquement |
| Forgejo web | http://memory.local:3001 — user `thierry` (admin) ; git SSH port 2222, git HTTP basic auth | Thierry |
| LightRAG webui/API | http://memory.local:8767 (pas d'auth configurée — LAN) | Thierry |
| Admin UI | http://memory.local:8080 — **mode ouvert** (`ADMIN_OPEN=true`, pas de token) | Thierry |
| Clé OpenRouter | `~/coeos-brain/.env` → actuellement **la clé de Sophie** (temporaire) — à remplacer par celle de Thierry | ops |
| Token admin UI | `~/coeos-brain/.admin-token` (0600, créé par `setup.sh`) — inutile en mode ouvert | ops |

Règle : ne jamais afficher un secret dans un output (une clé a déjà fuité via un
`ssh var=value` mal formé — écrire les fichiers localement et `scp`).

## 3. Ce qui est installé

**Dépôt source** : `Odyssai-eu/coeos-brain` sur GitHub (privé), d'où la box tire ses
mises à jour. `~/coeos-brain` sur la box en est un clone arrêté sur une étiquette
`vX.Y.Z` (voir README, « Mises à jour »).

**Hôte** : Docker Engine 29.10 + compose v5.8 (dépôt apt officiel), `network-manager`
(WiFi ; ethernet laissé à networkd via `/etc/NetworkManager/conf.d/99-brain-ethernet.conf`),
`avahi-daemon` (mDNS), `unattended-upgrades`, `dbus`, timezone Europe/Brussels,
`uv` + Python 3.11 dans le home (utilisés pour les tests ; les services sont en Docker).

**Conteneurs** (`~/coeos-brain`, compose, `restart: unless-stopped`) :

| Service | Image | Ports | Rôle |
|---|---|---|---|
| `brain-forgejo` | `code.forgejo.org/forgejo/forgejo:10` | 3001, 2222 | forge de Thierry (SQLite, volume `forgejo-data`) |
| `brain-lightrag` | build `lightrag/` (py3.11-slim + `numpy<2` + `lightrag-hku[api]==1.4.16`) | 8767 | mémoire sémantique + webui embarquée (volume `lightrag-data` → `/data`) |
| `brain-admin` | build `admin/` (FastAPI + statique) | 8080 | UI d'administration (monte `/brain`, docker.sock, D-Bus, NM ; `apparmor=unconfined`) |
| `brain-embedder` | build `embedder/` (fastembed) | 8600 interne | **inactif** : profil `--profile local-embedder`, réservé aux hôtes modernes |
| `brain-cd` | build `cd/` (FastAPI + cdparanoia) | 8090 | **module, éteint par défaut** : lecteur de CD audio en page web, lit `/dev/sr0`, joue dans le navigateur ou sur la carte son (`/dev/snd`, volume général coupé au démarrage : le service le rouvre à la lecture). `scripts/module.sh cd on` / `off` ; la règle : allumé tant que son conteneur existe |

**Config LightRAG** (env du compose) : LLM `qwen/qwen3-30b-a3b-instruct-2507` via
`https://openrouter.ai/api/v1` ; embeddings `baai/bge-m3` (dim 1024) via OpenRouter
(même espace vectoriel que le bge-m3 local des corpus de Sophie) ; `MAX_GLEANING=0`.

**Admin UI** (onglets) : État (services/RAM/disque), WiFi (scan/connect/saved via NM),
Clés & modèles (écrit `.env`, restart auto de LightRAG, listes de modèles tirées de
OpenRouter), Services (restart via docker.sock), Liens (Forgejo, LightRAG).

**Vault** : clone de travail `~/shared-memory` (repo `thierry/shared-memory` sur la
forge du mini). Depuis la v0.6.0, la gateway commite et pousse seule vers la forge
tout ce qu'elle écrit dans `sources/`, `originals/`, `daily/` et `knowledge/`
(`gateway/vaultsync.py`, état dans `GET /health`, champ `vault`) : la forge porte la
mémoire, et Thierry la lit dans Obsidian depuis un clone. Le clone de travail de
l'hôte et celui de la gateway sont le même dossier : un `git commit` à la main sur
l'hôte reste possible, la gateway ne touche qu'à ces quatre dossiers.

## 4. Opérations courantes

Depuis le 29/11, `~/coeos-brain` sur la box est un **clone git** du dépôt privé
`Odyssai-eu/coeos-brain` (GitHub), arrêté sur une version étiquetée, avec une clé
de déploiement en lecture seule (`.deploy-key`). **On ne déploie plus par rsync** :
une copie par-dessus le clone le ferait diverger de sa version.

```bash
# Publier une version (depuis un clone de travail, remote « github »)
git tag v0.3.0 && git push github main v0.3.0
# Puis sur la box : page d'administration http://memory.local:8080, bouton
# « Mettre à jour » (annoncé sous six heures, ou tout de suite par « Vérifier »).

# Status / logs / restart
ssh coeos@memory.local 'docker ps'
ssh coeos@memory.local 'docker logs brain-lightrag --tail 50'
ssh coeos@memory.local 'cd ~/coeos-brain && docker compose restart lightrag'

# Lire un secret (depuis la machine de Sophie)
ssh coeos@memory.local 'cat ~/.brain-credentials'
```

**Backup** = les volumes `coeos-brain_forgejo-data` et `coeos-brain_lightrag-data`
(dans `/var/lib/docker/volumes/`) + `~/coeos-brain/.env`. Le volume
`coeos-brain_embedder-models` n'existe que si le profil `local-embedder` a été lancé
(jamais sur cette box).

Avant tout arrêt de LightRAG, **attendre soi-même** la fin de l'ingest : compose
n'attend rien. Vérifier que `busy` vaut `false` :

```bash
curl -s http://memory.local:8767/documents/pipeline_status
```

## 5. Règles non négociables (rappel)

- Jamais de redémarrage LightRAG pendant une extraction (`pipeline_status.busy`).
- Un index ne se lit qu'avec l'embedder qui l'a construit (bge-m3 = 1024 dim partout).
- **Une requête d'embedding par texte** (drift batch mesuré : cosine 0.756 en lot de 8).
- Pas de `docker restart` Forgejo avec des données importantes non commitées ; les
  données sont dans le volume, pas dans le conteneur.
- `INSTALL_LOCK=true` déjà posé dans le compose (sinon l'install web redevient un wizard).
- Après un `change-password` Forgejo : `admin user must-change-password --unset <user>`
  (flags AVANT le nom, urfave/cli) sinon git HTTP est bloqué (l'API refuse même de le lever).

## 6. Pièges déjà rencontrés (ne pas réapprendre)

- **x86-64-v2 absent** : numpy 2 / onnxruntime / fastembed → `RuntimeError` sur ce CPU.
  Le pin `numpy<2` dans `lightrag/Dockerfile` est vital. Aucun embedder local possible ici.
- **AppArmor** : le profil docker-default d'Ubuntu bloque le bus D-Bus système →
  `apparmor=unconfined` sur `brain-admin` seulement (sinon nmcli échoue avec
  `AccessDenied ... AppArmor policy`).
- **bash 3.2 (macOS)** : apostrophe dans un message `:${VAR:?msg}` ou heredoc dans
  `$( )` = syntax error — les scripts se vérifient avec `bash -n` mais bash 3.2 signale
  des faux positifs sur ces formes.
- **rsync `--delete`** a effacé deux fois `.env` / `.admin-token` — les deux exclusions
  sont dans la commande ci-dessus, ne pas les oublier.
- **DHCP** : l'IP a changé à chaque réinstall ; le mDNS `memory.local` est la référence,
  y compris dans `BRAIN_HOST` (`.env`), d'où Forgejo tire `ROOT_URL`, `DOMAIN` et
  `SSH_DOMAIN`. Les liens de l'admin UI suivent l'adresse tapée dans le navigateur.
- **`memory.lan` n'est pas du mDNS** : c'est le routeur de Sophie qui le sert. Ne jamais
  l'écrire dans une config ou une doc destinée à Thierry.
- **Mot de passe Forgejo copié dans une URL de remote** : `deploy/brain/bootstrap.sh`
  (shared-memory, superseded) clonait le vault avec le mot de passe dans l'URL ; il est
  devenu faux au changement de mot de passe et `git fetch` répondait 401. Réparé le
  24/11 : remote `http://thierry@localhost:3001/...` + helper
  `credential.http://localhost:3001.helper` dans `~/shared-memory/.git/config`, qui lit
  `BRAIN_PASSWORD` dans `~/coeos-brain/.env`. Si le mot de passe Forgejo change, mettre
  `.env` à jour : c'est la seule copie lue par git.
- **L'horloge matérielle ne tient pas hors tension** : après la coupure du 27/11, la box
  a démarré avec un RTC au 12 octobre, puis avec 1 j 47 min de retard (dernière heure
  connue de `systemd-timesyncd`) tant qu'elle n'avait pas de réseau. Elle se remet à
  l'heure seule dès qu'un serveur NTP est joignable. Sans réseau au démarrage, l'heure
  est fausse : dates des commits Forgejo et des logs décalées, TLS vers OpenRouter à
  risque. Cause probable, non vérifiée : pile du RTC morte.
- **Câble Ethernet oublié = box invisible**, pas en panne : le 27/11 elle tournait
  depuis 3 h sans réseau. Vérifier le câble avant tout diagnostic.
- **Premier `ssh coeos@memory.local`** depuis une machine qui ne connaît que
  `memory.lan` : la clé d'hôte est redemandée (même box, nouveau nom).

## 7. Reste à faire

1. **Pile de l'horloge** : vérifier ou remplacer la pile du RTC (Sophie, physique), sinon
   l'heure repart de travers à chaque coupure de courant chez Thierry (voir §6).
2. **Clé OpenRouter de Thierry** : page d'administration, onglet « Clés & modèles »,
   carte Fournisseurs, coller sa clé à la place de celle de Sophie puis « Enregistrer et
   appliquer » (LightRAG redémarre avec la nouvelle clé). Depuis le 29/11 les clés
   vivent dans `~/coeos-brain/runtime/settings.json` ; celle du `.env` n'est plus lue.
   L'ancien geste (`.env` puis `docker compose restart lightrag`) n'appliquait rien :
   un redémarrage ne relit pas le `.env`.
3. **Chez Thierry** : brancher le mini par câble Ethernet sur sa box internet (DHCP,
   rien à régler), puis depuis son ordinateur ouvrir http://memory.local:8080 → WiFi →
   scan → son réseau + mot de passe. Si `memory.local` ne répond pas (mDNS bloqué par
   sa box) : lire l'IP de l'appareil `memory` dans l'interface de sa box et ouvrir
   `http://<IP>:8080`. Une fois le WiFi connecté, le câble peut être retiré.
   **Ce passage Ethernet → WiFi n'a jamais été testé de bout en bout** (aucun profil
   WiFi enregistré sur la box au 24/11) : le rejouer chez Sophie avant le départ,
   reboot compris, et vérifier que la box répond toujours à `memory.local` (avahi peut
   se renommer `memory-2.local` avec deux interfaces sur le même réseau ; carte
   BCM43224 802.11n, WPA3 seul non vérifié). Puis
   **Sans câble (depuis v0.17.0)** : si le hotspot est activé (onglet WiFi, carte
   « Hotspot de première connexion », mot de passe de 8 à 63 caractères), la box sans
   câble ni wifi ouvre au bout d'une minute le réseau `coeos-hotspot` sur le dongle ;
   on s'y connecte, on ouvre `http://memory.local:8080` (ou `http://10.42.0.1:8080`),
   onglet WiFi, et on choisit le wifi de la maison sur la carte interne. Le hotspot
   s'éteint dès que la box a un câble ou un wifi. Le profil NetworkManager
   `coeos-hotspot` est le réglage (pas de profil = module éteint). Règle de l'image
   d'administration : son `nmcli` ne doit jamais être plus récent que le
   NetworkManager de l'hôte (base Debian 12 fixée dans `admin/Dockerfile`). Au
   démarrage à froid sans câble, la box attend le câble deux minutes avant de
   lancer Docker (1 min 56 mesurée le 05/12), donc le hotspot paraît après plus
   de trois minutes : `sudo scripts/cable-facultatif.sh`, une fois, déclare le
   câble facultatif dans netplan et supprime cette attente. Puis
   installer le client (hooks Coeos Memory + extension) selon §5 de
   `docs/memoire-partagee-obsidian-claude.md` — ce fichier est dans le dépôt
   `shared-memory` (sur la box : `~/shared-memory/docs/`), pas dans `coeos-brain`.
4. **Interface LightRAG dédiée** : handoff produit à venir de Sophie (placeholder =
   webui embarquée LightRAG).
5. Le `.env` du mini contient la clé de Sophie : **à ne pas oublier** quand la box
   partira chez Thierry (facturation OpenRouter).
6. **Le vault de la box est en retard** : `thierry/shared-memory` est à `c17af41`, le
   dépôt de Sophie a avancé (migration des hooks vers Kimi Code). Décider si l'outillage
   de Thierry (Claude Cowork) suit ce `main` ou reste figé avant de pousser quoi que ce
   soit vers la forge de la box.
