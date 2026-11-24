# Coeos Brain — second brain d'un user pro

Un second brain self-hosted par `docker compose` : la forge de la personne
(Forgejo), sa mémoire sémantique (LightRAG + interface web embarquée) et son
embedder local (bge-m3). Un compose = un user.

## Démarrage

Prérequis : une machine Linux avec Docker Engine + plugin compose, et une clé
API OpenRouter (LLM d'extraction et de requête LightRAG).

```bash
git clone ssh://git@<forge>/sophie/coeos-brain.git
cd coeos-brain
cp .env.example .env        # renseigner OPENROUTER_API_KEY et BRAIN_HOST
docker compose up -d --build
./scripts/setup.sh          # compte Forgejo + dépôt vault (idempotent)
```

Ensuite : ouvrir `http://<BRAIN_HOST>:8080` (admin de la box — token dans
`.admin-token`), `http://<BRAIN_HOST>:8767` (LightRAG) et
`http://<BRAIN_HOST>:3001` (Forgejo).

L'admin UI permet : scan et connexion WiFi (NetworkManager de l'hôte via
D-Bus), saisie de la clé OpenRouter, choix des modèles LLM/embedder (liste
tirée de OpenRouter), redémarrage des services, et liens vers Forgejo et
LightRAG. Toute modification de clé/modèle redémarre LightRAG.

## Services

| Service | Image | Port | Rôle |
|---|---|---|---|
| forgejo | `code.forgejo.org/forgejo/forgejo:10` | 3001 http, 2222 git-ssh | forge de l'utilisateur |
| lightrag | build `lightrag/` (lightrag-hku 1.4.16, numpy<2) | 8767 | mémoire sémantique + webui + API |
| embedder | build `embedder/` (fastembed) | 8600 (interne) | option `--profile local-embedder`, hôtes modernes uniquement |
| admin | build `admin/` (FastAPI + UI statique) | **8080** | administration de la box : WiFi, clés, modèles, services |

Par défaut, l'embedder est **OpenRouter** (`baai/bge-m3`, dim 1024 — même
espace vectoriel que le bge-m3 local des corpus existants). Le Mac mini 2010
(Core 2 Duo, sous x86-64-v2) ne peut pas servir fastembed/numpy 2 : sur ce
matériel tout le calcul lourd (embeddings + extraction) passe par OpenRouter.

## Règles qui ne se négocient pas

- **L'embedder est l'identité de l'index.** bge-m3, dim 1024, partout. Changer
  de modèle d'embedding exige une ré-ingestion complète — jamais un changement
  à chaud.
- **Un texte par requête d'embedding** (drift de batch documenté : cosine 0.756
  en lot de 8 sur ce stack). Le shim embedder accepte les listes mais le
  client d'ingestion (`rag_sync.py`) envoie un document à la fois.
- **LightRAG épinglé** (`lightrag-hku[api]==1.4.16`). Monter de version = test
  de non-régression sur un corpus jetable, puis épinglage explicite.
- **Jamais de redémarrage LightRAG pendant une extraction** (`pipeline_status
  .busy`) : le store est réécrit sans atomicité. Compose n'attend rien :
  vérifier soi-même que `busy` vaut `false` avant tout arrêt.
- Données = les volumes `forgejo-data`, `lightrag-data`, `embedder-models`
  (préfixés du nom du projet compose, ex. `coeos-brain_forgejo-data`).
  **Backup = copie de ces volumes**, rien d'autre.
- `daily/` et `knowledge/` du vault sont dans `.gitignore` : la forge porte
  l'outillage, pas la mémoire.

## Alimenter la mémoire

Le vault (clone de l'outillage shared-memory, rempli par les hooks Coeos
Memory côté machine de l'utilisateur) est ingéré par `scripts/rag_sync.py`
de ce dépôt — un document nouveau ou modifié, jamais deux fois.

```bash
MEMORY_LIGHTRAG_URL=http://localhost:8767 python3 scripts/rag_sync.py sync
MEMORY_LIGHTRAG_URL=http://localhost:8767 python3 scripts/rag_sync.py status
```

## Mise à jour

```bash
git pull
docker compose up -d --build
```

## Variables (.env)

| Variable | Défaut | Rôle |
|---|---|---|
| `BRAIN_HOST` | (obligatoire) | nom mDNS de la box, `<hostname>.local` (URLs de Forgejo). Pas d'IP : elle change avec le DHCP |
| `OPENROUTER_API_KEY` | (obligatoire) | clé LLM OpenRouter |
| `LLM_MODEL` | `openai/gpt-4o-mini` | LLM extraction + requête LightRAG |
| `BRAIN_USER` / `BRAIN_PASSWORD` | `thierry` / aléatoire | compte admin Forgejo créé par `setup.sh` |
| `VAULT_REPO` | `shared-memory` | nom du dépôt vault sur la forge |
