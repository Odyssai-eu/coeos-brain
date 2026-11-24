# Handoff complet — Mac mini « memory » (second brain de Thierry)

État vérifié le 2026-11-24. Rédigé par l'agent de la session `shared-memory`.
Ce document est l'**ops manual** de la box ; l'état produit/décisions est dans
`docs/HANDOFF-new-coeos.md` (même dépôt).

## 1. La machine

| | |
|---|---|
| Matériel | Mac mini mi-2010 (`Macmini4,1`), Core 2 Duo P8600 2,4 GHz (x86_64, **sous x86-64-v2**) |
| RAM | **1,7 Gi actuellement** — 16 Go DDR3 commandées, non montées (capot bottom, torx) |
| Disque | SSD 240 Go. `/` = 232 Go (`lvextend -l +100%FREE` + `resize2fs` déjà appliqués), ~12 Go utilisés |
| OS | Ubuntu Server 24.04.3 LTS, kernel 7.0.0, ext4 + LVM (`ubuntu-vg/ubuntu-lv`) |
| Réseau | Ethernet `enp4s0f0` (networkd, **unmanaged par NetworkManager**), WiFi `wlp3s0b1` (NM, brcmsmac, disconnectée par défaut). Hostname `memory`, mDNS `memory.lan` |
| IP | **DHCP** : `.105` → `.106` → `.107` à ce jour. Avant tout diagnostic, retrouver la box : `arp -a | grep c8:bc:c8` (MAC `c8:bc:c8:a3:45:73`) ou `dns-sd -B _ssh._tcp local.` |
| Uptime | 4 j 17 h au 24/11, load ~0.0, stable |

Swap : `/swap.img` 2 Go (installateur) + `/swapfile` 4 Go (ajouté, fstab) — indispensable avec 1,7 Gi.

## 2. Les accès

| Quoi | Où | Qui |
|---|---|---|
| SSH admin | `ssh coeos@memory.lan` — **clé ED25519 de Sophie posée** dans `~/.ssh/authorized_keys` | Sophie/ops |
| Mots de passe | `/home/coeos/.brain-credentials` (0600) : mot de passe système `coeos` (aléatoire final, ≠ `ulysse` qui était provisoire) et mot de passe Forgejo `thierry` | sur la box uniquement |
| Forgejo web | http://memory.lan:3001 — user `thierry` (admin) ; git SSH port 2222, git HTTP basic auth | Thierry |
| LightRAG webui/API | http://memory.lan:8767 (pas d'auth configurée — LAN) | Thierry |
| Admin UI | http://memory.lan:8080 — **mode ouvert** (`ADMIN_OPEN=true`, pas de token) | Thierry |
| Clé OpenRouter | `~/coeos-brain/.env` → actuellement **la clé de Sophie** (temporaire) — à remplacer par celle de Thierry | ops |
| Token admin UI | `~/coeos-brain/.admin-token` (0600, créé par `setup.sh`) — inutile en mode ouvert | ops |

Règle : ne jamais afficher un secret dans un output (une clé a déjà fuité via un
`ssh var=value` mal formé — écrire les fichiers localement et `scp`).

## 3. Ce qui est installé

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

**Config LightRAG** (env du compose) : LLM `qwen/qwen3-30b-a3b-instruct-2507` via
`https://openrouter.ai/api/v1` ; embeddings `baai/bge-m3` (dim 1024) via OpenRouter
(même espace vectoriel que le bge-m3 local des corpus de Sophie) ; `MAX_GLEANING=0`.

**Admin UI** (onglets) : État (services/RAM/disque), WiFi (scan/connect/saved via NM),
Clés & modèles (écrit `.env`, restart auto de LightRAG, listes de modèles tirées de
OpenRouter), Services (restart via docker.sock), Liens (Forgejo, LightRAG).

**Vault** : clone de travail `~/shared-memory` (repo `thierry/shared-memory` sur la
forge du mini, HEAD `c17af41`). `daily/` et `knowledge/` sont gitignored : la forge
porte l'outillage, pas la mémoire. Ingestion : `scripts/rag_sync.py` avec
`MEMORY_LIGHTRAG_URL=http://localhost:8767`.

## 4. Opérations courantes

```bash
# Déployer une nouvelle version (depuis le repo local sur la machine de Sophie)
rsync -a --delete --exclude .git --exclude .env --exclude .admin-token \
  /tmp/coeos-brain/ coeos@memory.lan:coeos-brain/
ssh coeos@memory.lan 'cd ~/coeos-brain && docker compose up -d --build'

# Status / logs / restart
ssh coeos@memory.lan 'docker ps'
ssh coeos@memory.lan 'docker logs brain-lightrag --tail 50'
ssh coeos@memory.lan 'cd ~/coeos-brain && docker compose restart lightrag'

# Lire un secret (depuis la machine de Sophie)
ssh coeos@memory.lan 'cat ~/.brain-credentials'
```

**Backup** = les volumes nommés `forgejo-data`, `lightrag-data`, `embedder-models`
(dans `/var/lib/docker/volumes/`) + `~/coeos-brain/.env`. `docker compose stop`
attend toujours la fin d'un ingest avant tout arrêt de LightRAG.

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
- **DHCP** : l'IP a changé à chaque réinstall ; le mDNS `memory.lan` est la référence.

## 7. Reste à faire

1. **RAM 16 Go** : monter les 2×8 DDR3 (Sophie, physique).
2. **Clé OpenRouter de Thierry** : remplacer celle de Sophie dans `~/coeos-brain/.env`,
   puis `docker compose restart lightrag`.
3. **Chez Thierry** : brancher le mini, s'y connecter en Ethernet ou se poser à côté,
   ouvrir http://memory.lan:8080 → WiFi → scan → son réseau + mot de passe. Puis
   installer le client (hooks Coeos Memory + extension) selon §5 de
   `docs/memoire-partagee-obsidian-claude.md`.
4. **Interface LightRAG dédiée** : handoff produit à venir de Sophie (placeholder =
   webui embarquée LightRAG).
5. Le `.env` du mini contient la clé de Sophie : **à ne pas oublier** quand la box
   partira chez Thierry (facturation OpenRouter).
