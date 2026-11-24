# Handoff — projet coeos-brain (second brain) pour l'agent new-coeos

Session du 2026-11-16 → 2026-11-20. Donné par l'agent de la session
`shared-memory` (Sophie). **Capture l'état, pas le récit.**

## État actuel

**Dépôt produit : `coeos-brain`** — `ssh://git@192.168.86.141:2222/sophie/coeos-brain.git`, HEAD `4a199f7` (pushé).
- `docker-compose.yml` : forgejo 10 (SQLite, :3001/:2222, `FORGEJO__security__INSTALL_LOCK=true`), lightrag (build), admin (build), embedder (`profiles: ["local-embedder"]`).
- `lightrag/Dockerfile` : `python:3.11-slim` + **`numpy<2`** + `lightrag-hku[api]==1.4.16` (pin critiques, voir Écarté).
- `admin/` : FastAPI (`app.py`) + UI statique sans build (`static/index.html`). WiFi via NetworkManager de l'hôte (bus D-Bus monté, `apparmor=unconfined` sur ce seul service), `docker.sock` monté (status/restart), dossier compose monté sur `/brain` (lecture/écriture `.env`). Auth : `ADMIN_OPEN=true` dans `.env` = aucun token ; sinon token dans `.admin-token` (créé par `scripts/setup.sh`, jamais par le conteneur).
- `scripts/setup.sh` : idempotent — token admin, attente migrations Forgejo, compte `BRAIN_USER`, dépôt vault `VAULT_REPO`, `--unset must_change_password` (flags avant le nom positionnel, urfave/cli).
- `scripts/rag_sync.py` + `scripts/settings.py` : repris de shared-memory (stdlib).

**Mac mini de Thierry : `memory.local` = 192.168.86.107** (DHCP — l'IP a changé à chaque réinstall : .105 → .106 → .107).
- Macmini4,1 (Core 2 Duo P8600, **sous x86-64-v2**), Ubuntu 24.04 sur **SSD 240 Go** (`/` = 232 Go après `lvextend -l +100%FREE` + resize2fs), **RAM encore 1,7 Gi — les 16 Go DDR3 commandées ne sont pas montées**.
- Accès : `ssh coeos@memory.local` (mdp provisoire connu de Sophie + **clé SSH de Sophie posée** — ne pas la casser). Credentials finaux (`coeos` système, `thierry` Forgejo) dans `/home/coeos/.brain-credentials` (0600, générés par l'agent, jamais affichés).
- Services Docker (tous up, testés) : `brain-forgejo` (:3001/:2222), `brain-lightrag` (:8767), `brain-admin` (:8080). Code syncé par rsync depuis `/tmp/coeos-brain` local — **rsync toujours avec `--exclude .env --exclude .admin-token`** (deux wipe accidentels déjà arrivés).
- Forgejo : user `thierry` (admin, `must_change_password` levé), dépôt `thierry/shared-memory` @ `c17af41`, clone de travail dans `~/shared-memory`.
- NetworkManager installé sur l'hôte ; `/etc/NetworkManager/conf.d/99-brain-ethernet.conf` laisse `enp4s0f0` à networkd (ethernet jamais coupé). WiFi `wlp3s0b1` pilotable depuis l'UI (scan testé : réseaux visibles).
- `~/coeos-brain/.env` : `OPENROUTER_API_KEY` = **clé de Sophie (temporaire, à remplacer par celle de Thierry)**, `LLM_MODEL=qwen/qwen3-30b-a3b-instruct-2507`, `EMBEDDING_MODEL=baai/bge-m3`, `EMBEDDING_DIM=1024`, `ADMIN_OPEN=true`.
- Chaîne LightRAG validée de bout en bout sur la box (insert → extraction → query avec référence).

**Plan panel validé** (2026-11-18, 3 sièges : direct + GLM-5.3-Flash + Qwen4-max — positions complètes dans `/tmp/panel-second-brain/`) : P0 réparer compile/index (cassés) → P1 contrôle capture → P2 test retrieval hybride vs LightRAG → P3 ingestion externe (Docling) → P4 gros corpus → P5 produit.

## Décisions gelées (NE PAS rouvrir)

- **Le vault markdown est la source de vérité ; tout index/RAG est une dérivée jetable.** (panel à 3)
- Pas de réécriture greenfield ; pas de produit externe (Mem0/Letta/Zep perdent le vault Obsidian + la capture maison).
- **Coeos-RAG/odyrag est macOS-only** (AGENTS.md du repo) : sur Linux = LightRAG direct avec sa webui embarquée. Le pattern pour toute UI custom : forker la webui uniquement, jamais le serveur Python ; logique custom en gateway.
- **Embedder par défaut = OpenRouter `baai/bge-m3`** (dim 1024, même espace vectoriel que le bge-m3 local des corpus existants). Le service embedder local (fastembed) n'est qu'un profil pour hôtes modernes.
- LightRAG épinglé 1.4.16 + numpy<2 ; **un compose = un user** ; ADMIN_OPEN=true en LAN privé single-user.
- Pas de Docker sur les machines de travail de Sophie : le code se développe dans le dépôt, se teste sur un serveur LAN.
- LLM LightRAG = `qwen/qwen3-30b-a3b-instruct-2507` (choix de Sophie).

## Écarté (déjà testé, NE PAS re-proposer)

- **HDD d'origine du mini** : journal ext4 aborté → disque mort. Remplacé par SSD.
- **fastembed/bge-m3 local sur le mini** : `RuntimeError: NumPy was built with baseline (X86_V2)` — le Core 2 Duo est sous x86-64-v2 (SSE4.2 absent), numpy 2/onnxruntime/fastembed incompatibles, définitivement.
- `qwen/qwen3-embedding-8b` (OpenRouter) : marche, mais dim 4096 ≠ espace bge-m3 → casse l'identité d'index.
- `nvidia/nemotron-3.5-embed-8b:free` : refusé par guardrail data policy OpenRouter.
- `openai/gpt-4o-mini` comme LLM par défaut : remplacé par le Qwen3-30B de Sophie.
- **systemd pour lightrag/embedder** (première version du bootstrap) : remplacé par tout-Docker dans le compose.
- `deploy/brain/bootstrap.sh` (shared-memory) : **superseded** par le compose coeos-brain ; ne plus l'utiliser.
- Forgejo 100 % env-config sans INSTALL_LOCK : l'install web reste sur le wizard et la CLI ne trouve pas de config → `INSTALL_LOCK=true` posé dans le compose.
- nmcli dans le conteneur sans `apparmor=unconfined` : AppArmor (profil docker-default d'Ubuntu) refuse le bus D-Bus système.
- Token créé par le conteneur : root:root 0600, illisible pour l'utilisateur → création par `setup.sh` côté hôte uniquement.

## Ouvert / next (focus : new-coeos)

1. **Interface LightRAG dédiée du projet coeos-brain** — Sophie fournira le handoff « au moment voulu » ; la webui embarquée LightRAG est le placeholder. Contraintes : fork webui only, gateway FastAPI, pas de build lourd, mêmes conventions visuelles que l'admin UI existante.
2. **P0 plan panel (sur la machine de Sophie, repo shared-memory)** : compile.py à l'arrêt depuis le 12/11 (échec contrôle fidélité, 23 jours non compilés, `auto_compile` off) ; index 59 Ko tronqué à 20 000 caractères par le hook (vrai plafond ~80-100 articles, pas 2 000). Critère : une question sur une session récente trouve sa réponse via `memory_search`.
3. Monter la RAM 16 Go sur le mini (capot bottom, torx) — action physique de Sophie.
4. Remplacer `OPENROUTER_API_KEY` par la clé de Thierry dans `~/coeos-brain/.env` du mini (puis `docker compose restart lightrag`).
5. Chez Thierry : connexion WiFi via l'admin UI (:8080, mode ouvert), puis installation client (hooks Coeos Memory + extension) selon §5 de `docs/memoire-partagee-obsidian-claude.md`.
6. Si le dépôt .141 évolue : resync vers le mini avec rsync (exclusions `.env`/`.admin-token`) puis `docker compose up -d --build`.

## Invariants (ne jamais enfreindre)

- LightRAG : jamais de redémarrage pendant une extraction (`pipeline_status.busy` — store non atomique) ; un index ne se lit qu'avec l'embedder qui l'a construit ; **une requête d'embedding par texte** (drift batch mesuré : cosine 0.756) ; sauvegarde avant toute mutation de `rag_storage/` ; pas d'adresse en dur (env ou registre).
- Règles de Sophie : jamais de Docker sur ses machines de travail ; jamais de colima ; pas de `Co-Authored-By` ; commits Conventional + HEREDOC ; estimation en points Fibonacci, jamais en temps ; push direct sur `main` ; ne jamais décharger un pool OdyssAI-X qui sert sans son accord ; ne pas afficher de secrets dans les outputs (fuite déjà arrivée avec un `ssh var=value` mal formé).
- bash 3.2 de macOS : pas d'apostrophe dans un message `:${VAR:?msg}` ni de heredoc dans `$( )` — parser bug, syntax error.
- Les mots de passe finaux vivent dans `~/.brain-credentials` sur la box ; l'accès SSH par clé de Sophie ne doit pas être cassé (ops à distance).
- Le mini change d'IP au gré du DHCP : toujours vérifier `memory.local` / arp avant de diagnostiquer une « panne ».

## Suggested skills

- `think-simple` avant toute épique/issue.
- `panel` (3 sièges) pour toute décision d'architecture conséquente.
- `odyssai-review` / `emit` pour premier jet de code via les modèles locaux.
- `deploy` ne couvre PAS coeos-brain : déploiement = rsync + `docker compose up -d --build` sur la box (voir Ouvert/6).

## À promouvoir (post-session)

- → **LLM wiki** : structure du produit coeos-brain (compose, services, règles) et pattern admin UI (NetworkManager via D-Bus + apparmor=unconfined + ADMIN_OPEN) — stable, réutilisable pour chaque nouvelle box user pro.
- → **LLM wiki** : piège matériel x86-64-v2 / numpy 2 (déjà capturé le 19/11 dans la mémoire quotidienne — à faire passer en article `knowledge/concepts/` si pas fait).
- → **LLM wiki** : endpoint embeddings OpenRouter (`baai/bge-m3` dim 1024, non listé dans /models public) et modèles refusés par guardrail.
- Le plan panel et ses phases : à référencer depuis l'issue/epic du second brain (Sophie tranchera l'emplacement).
